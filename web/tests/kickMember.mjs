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
const { KickMemberModal, pruneRemovedMemberPendingAcks } = await server.ssrLoadModule(
  "/src/components/KickMemberModal.tsx"
);
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
await server.close();

const sampleMember = {
  conv_id: "conv-old-bot-1234",
  handle: "OldBot",
  platform: "antigravity",
  platform_session_ref: null,
  host_id: "local",
  status: "idle",
  status_updated_at: "2026-12-29T00:00:00Z",
  status_stale: false,
  heartbeat_at: null,
  watch_online: false,
  last_read_seq: 12,
  joined_at: "2026-12-28T00:00:00Z",
};

test("KickMemberModal renders nothing when closed and shows localized confirmation when open", () => {
  const noop = () => {};
  assert.equal(
    renderToStaticMarkup(
      React.createElement(KickMemberModal, {
        room: "General",
        member: null,
        busy: false,
        error: null,
        onConfirm: noop,
        onClose: noop,
      })
    ),
    ""
  );

  const zhHtml = renderToStaticMarkup(
    React.createElement(KickMemberModal, {
      room: "General",
      member: sampleMember,
      busy: false,
      error: "请求失败",
      onConfirm: noop,
      onClose: noop,
    })
  );
  assert.match(zhHtml, /role="dialog"/);
  assert.match(zhHtml, /将 @OldBot 移出 #General/);
  assert.match(zhHtml, />agy</);
  assert.match(zhHtml, /conv-old-bot-1234/);
  assert.match(zhHtml, /alert-err">请求失败/);
  assert.match(zhHtml, />确认移出</);

  const enHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(KickMemberModal, {
        room: "General",
        member: { ...sampleMember, platform: "codex" },
        busy: true,
        error: null,
        onConfirm: noop,
        onClose: noop,
      })
    )
  );
  assert.match(enHtml, /Remove @OldBot from #General/);
  assert.match(enHtml, />codex</);
  assert.match(enHtml, />Removing…</);
});

test("pruneRemovedMemberPendingAcks removes only pending acks of kicked members", () => {
  const m1 = {
    seq: 1,
    acks: [
      { target_conv_id: "conv-old", target_handle: "OldBot", status: "pending", delivered_at: null, acked_at: null },
      { target_conv_id: "conv-keep", target_handle: "KeepBot", status: "pending", delivered_at: null, acked_at: null },
    ],
  };
  const m2 = {
    seq: 2,
    acks: [
      { target_conv_id: "conv-old", target_handle: "OldBot", status: "acked", delivered_at: "t1", acked_at: "t2" },
    ],
  };
  const input = [m1, m2];
  const out = pruneRemovedMemberPendingAcks(input, new Set(["conv-old"]));
  assert.equal(out[0].acks.length, 1);
  assert.equal(out[0].acks[0].target_conv_id, "conv-keep");
  assert.equal(out[1], m2);
  assert.equal(pruneRemovedMemberPendingAcks(input, new Set(["conv-other"])), input);
});
