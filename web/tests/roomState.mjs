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
const { deriveNoRoomView, pickActiveRoomSlug, shouldSyncRoomsOnSseOpen } =
  await server.ssrLoadModule("/src/roomState.ts");
const { App } = await server.ssrLoadModule("/src/App.tsx");
await server.close();

function makeSummary(slug) {
  return {
    id: 1,
    slug,
    title: slug,
    description: "",
    collab_dir: `/tmp/rooms/${slug}`,
    board_max_chars: 600,
    member_count: 0,
    latest_seq: 0,
    open_alerts: 0,
    created_at: "2026-12-20T00:00:00Z",
  };
}

test("pickActiveRoomSlug handles empty lists, prototype-named rooms, and active retention", () => {
  assert.equal(pickActiveRoomSlug([], ""), "");
  assert.equal(pickActiveRoomSlug([], "General"), "");
  assert.equal(pickActiveRoomSlug([makeSummary("constructor")], ""), "constructor");
  assert.equal(
    pickActiveRoomSlug([makeSummary("toString"), makeSummary("General")], "General"),
    "General"
  );
  assert.equal(
    pickActiveRoomSlug([makeSummary("toString"), makeSummary("General")], "RemovedRoom"),
    "toString"
  );
});

test("deriveNoRoomView distinguishes loading, 503 error with retry, and empty room list", () => {
  const loading = deriveNoRoomView("loading", null);
  assert.equal(loading.action, null);
  assert.match(loading.title, /加载/);

  const error = deriveNoRoomView("error", "HTTP 503 Service Unavailable");
  assert.equal(error.action, "retry");
  assert.equal(error.detail, "HTTP 503 Service Unavailable");
  assert.match(error.title, /失败/);

  const empty = deriveNoRoomView("ready", null);
  assert.equal(empty.action, "create");
  assert.match(empty.title, /暂无/);
});

test("shouldSyncRoomsOnSseOpen recovers error or empty list without reloading active room", () => {
  assert.equal(shouldSyncRoomsOnSseOpen("error", ""), true);
  assert.equal(shouldSyncRoomsOnSseOpen("ready", ""), true);
  // Active room must not trigger a concurrent history refetch that can overwrite live SSE messages.
  assert.equal(shouldSyncRoomsOnSseOpen("ready", "General"), false);
  assert.equal(shouldSyncRoomsOnSseOpen("loading", ""), false);
});

test("App initial render shows loading state without bare # prefix", () => {
  const html = renderToStaticMarkup(React.createElement(App));
  assert.match(html, /正在加载房间…/);
  assert.doesNotMatch(html, /<h1>#<\/h1>/);
  assert.doesNotMatch(html, /# 还没有消息/);
});
