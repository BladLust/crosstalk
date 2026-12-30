import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
const { MessageItem } = await server.ssrLoadModule("/src/components/MessageItem.tsx");
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
await server.close();

const sampleMsg = {
  id: 1,
  room_id: 1,
  seq: 42,
  kind: "text",
  sender_role: "agent",
  verified_human: false,
  sender_conv_id: "conv-sample-1",
  sender_handle: "Opus",
  text_body: "Pin me to the top bar",
  file_refs: [],
  media_items: [],
  mentions: {},
  acks: [],
  created_at: "2026-12-30T08:00:00Z",
};

test("MessageItem renders unpinned and pinned toggle button in ZH and EN", () => {
  const noop = () => {};

  const unpinnedZh = renderToStaticMarkup(
    React.createElement(MessageItem, {
      msg: sampleMsg,
      pinned: false,
      onTogglePin: noop,
    })
  );
  assert.match(unpinnedZh, /class="msg-pin-btn"/);
  assert.match(unpinnedZh, /aria-pressed="false"/);
  assert.match(unpinnedZh, /置顶到顶部提示栏/);

  const pinnedEn = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(MessageItem, {
        msg: sampleMsg,
        pinned: true,
        onTogglePin: noop,
      })
    )
  );
  assert.match(pinnedEn, /class="msg-pin-btn is-pinned"/);
  assert.match(pinnedEn, /aria-pressed="true"/);
  assert.match(pinnedEn, /Unpin message/);
});
