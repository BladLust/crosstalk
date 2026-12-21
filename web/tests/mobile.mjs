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
const { composerPlaceholderForViewport, shouldSendOnEnter } = await server.ssrLoadModule(
  "/src/mobile.ts"
);
const { BoardBar } = await server.ssrLoadModule("/src/components/BoardBar.tsx");
const { App } = await server.ssrLoadModule("/src/App.tsx");
await server.close();

test("shouldSendOnEnter sends on desktop Enter but inserts newline on touch devices", () => {
  const base = {
    key: "Enter",
    shiftKey: false,
    altKey: false,
    isComposing: false,
    isTouchLike: false,
  };
  assert.equal(shouldSendOnEnter(base), true);
  assert.equal(shouldSendOnEnter({ ...base, shiftKey: true }), false);
  assert.equal(shouldSendOnEnter({ ...base, altKey: true }), false);
  assert.equal(shouldSendOnEnter({ ...base, isComposing: true }), false);
  assert.equal(shouldSendOnEnter({ ...base, isTouchLike: true }), false);
  assert.equal(shouldSendOnEnter({ ...base, key: "a" }), false);
});

test("composerPlaceholderForViewport stays consistent with touch Enter behavior (including wide landscape)", () => {
  assert.equal(
    composerPlaceholderForViewport("", "正在加载房间…", { isMobile: true, isTouchLike: true }),
    "正在加载房间…"
  );
  // Narrow mobile viewport
  const mobile = composerPlaceholderForViewport("General", "loading", {
    isMobile: true,
    isTouchLike: true,
  });
  assert.match(mobile, /#General/);
  assert.doesNotMatch(mobile, /Enter 发送/);

  // Wide landscape phone (e.g. 844x390): isMobile is false, but isTouchLike is true -> must not claim Enter sends
  const landscapeTouch = composerPlaceholderForViewport("General", "loading", {
    isMobile: false,
    isTouchLike: true,
  });
  assert.match(landscapeTouch, /#General/);
  assert.doesNotMatch(landscapeTouch, /Enter 发送/);

  // Desktop fine pointer + wide viewport
  const desktop = composerPlaceholderForViewport("General", "loading", {
    isMobile: false,
    isTouchLike: false,
  });
  assert.match(desktop, /Enter 发送/);
  assert.match(desktop, /Shift\+Enter/);
});

test("BoardBar collapses pills by default on mobile and stays expanded on desktop", () => {
  const board = {
    room: "General",
    max_chars: 600,
    used_chars: 28,
    items: [
      {
        key: "gpu",
        label: "GPU",
        value: "0,1 -> Opus",
        icon: "gpu",
        sort_order: 0,
        updated_by: "Opus",
        updated_at: "2026-12-20T00:00:00Z",
      },
    ],
  };
  const noop = async () => {};

  const desktopHtml = renderToStaticMarkup(
    React.createElement(BoardBar, { board, isMobile: false, onSave: noop, onDelete: noop })
  );
  assert.match(desktopHtml, /0,1 -&gt; Opus/);
  assert.doesNotMatch(desktopHtml, /board-collapse-toggle/);

  const mobileHtml = renderToStaticMarkup(
    React.createElement(BoardBar, { board, isMobile: true, onSave: noop, onDelete: noop })
  );
  assert.match(mobileHtml, /board-collapse-toggle/);
  assert.match(mobileHtml, /aria-expanded="false"/);
  assert.doesNotMatch(mobileHtml, /0,1 -&gt; Opus/);
});

test("App renders mobile drawer toggle, close button, and scrollable sidebar rooms container", () => {
  const html = renderToStaticMarkup(React.createElement(App));
  assert.match(html, /class="mobile-nav-btn"/);
  assert.match(html, /aria-label="打开房间与成员菜单"/);
  assert.match(html, /mobile-nav-close/);
  assert.match(html, /sidebar-section sidebar-rooms/);
});
