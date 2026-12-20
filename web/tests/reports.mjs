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
const { computeJumpWindow, mergeMessagesBySeq } = await server.ssrLoadModule("/src/roomState.ts");
const { ReportsDrawer } = await server.ssrLoadModule("/src/components/ReportsDrawer.tsx");
await server.close();

function makeMsg(seq, text) {
  return {
    id: seq,
    room_id: 1,
    seq,
    kind: "text",
    sender_role: "agent",
    verified_human: false,
    sender_conv_id: "conv-1",
    sender_handle: "Opus",
    text_body: text,
    file_refs: [],
    media_items: [],
    mentions: {},
    acks: [],
    created_at: "2026-12-20T00:00:00Z",
  };
}

test("mergeMessagesBySeq prepends older history without overwriting live SSE messages", () => {
  const existing = [makeMsg(201, "live 201"), makeMsg(202, "live 202 updated")];
  const incoming = [makeMsg(1, "old 1"), makeMsg(200, "old 200"), makeMsg(202, "stale 202")];
  const merged = mergeMessagesBySeq(existing, incoming);
  assert.deepEqual(
    merged.map((m) => m.seq),
    [1, 200, 201, 202]
  );
  // Existing live message wins over stale incoming duplicate
  assert.equal(merged[3].text_body, "live 202 updated");
});

test("computeJumpWindow centers around arbitrary historical seq in a single request", () => {
  assert.deepEqual(computeJumpWindow(1), { since: 0, before: 32, limit: 32 });
  assert.deepEqual(computeJumpWindow(500), { since: 469, before: 531, limit: 62 });
  assert.deepEqual(computeJumpWindow(2201, 20), { since: 2180, before: 2222, limit: 42 });
});

test("ReportsDrawer renders nothing when closed and renders dialog controls when open", () => {
  const noop = () => {};
  const closedHtml = renderToStaticMarkup(
    React.createElement(ReportsDrawer, {
      open: false,
      room: "General",
      humanName: "Alice",
      refreshSignal: 0,
      onClose: noop,
      onJumpToMessage: noop,
    })
  );
  assert.equal(closedHtml, "");

  const openHtml = renderToStaticMarkup(
    React.createElement(ReportsDrawer, {
      open: true,
      room: "General",
      humanName: "Alice",
      refreshSignal: 0,
      onClose: noop,
      onJumpToMessage: noop,
    })
  );
  assert.match(openHtml, /role="dialog"/);
  assert.match(openHtml, /#General 报告汇总/);
  assert.match(openHtml, /仅看 @Alice/);
  assert.match(openHtml, /全部文件/);
  assert.match(openHtml, /全部 Agent/);
});
