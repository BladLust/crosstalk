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
const { I18nProvider, normalizeLanguage } = await server.ssrLoadModule("/src/i18n.ts");
const { QuotaPanel } = await server.ssrLoadModule("/src/components/QuotaPanel.tsx");
const { SettingsModal } = await server.ssrLoadModule("/src/components/SettingsModal.tsx");
const { BoardBar } = await server.ssrLoadModule("/src/components/BoardBar.tsx");
const { MessageItem } = await server.ssrLoadModule("/src/components/MessageItem.tsx");
const { composerPlaceholderForViewport } = await server.ssrLoadModule("/src/mobile.ts");
const { formatNewMessagesBadge } = await server.ssrLoadModule("/src/roomState.ts");
const { deriveMemberContextSummary, formatResetCountdown } = await server.ssrLoadModule("/src/quotaFormat.ts");
await server.close();

test("normalizeLanguage defaults to zh and recognizes en variants", () => {
  assert.equal(normalizeLanguage("en"), "en");
  assert.equal(normalizeLanguage("en-US"), "en");
  assert.equal(normalizeLanguage("zh"), "zh");
  assert.equal(normalizeLanguage("zh-CN"), "zh");
  assert.equal(normalizeLanguage(null), "zh");
});

test("English mode renders QUOTA, Settings language switcher, BoardBar, and composer/badge strings", () => {
  const noop = () => {};
  const asyncNoop = async () => {};
  const now = Date.parse("2026-12-20T07:40:00Z");

  const quotaEn = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(QuotaPanel, {
        snapshot: {
          fetched_at: "2026-12-20T07:40:00Z",
          cache_ttl_seconds: 60,
          providers: [
            {
              platform: "codex",
              label: "Codex",
              available: true,
              source: "codex_sessions",
              updated_at: "2026-12-20T07:40:00Z",
              error: null,
              plan_type: "plus",
              groups: [
                {
                  id: "codex",
                  name: "Codex",
                  buckets: [
                    {
                      id: "codex-wk",
                      window: "weekly",
                      label: "每周额度",
                      remaining_pct: 88,
                      reset_time: "2026-12-23T07:40:00Z",
                    },
                  ],
                },
              ],
            },
          ],
        },
        status: "ready",
        error: null,
        refreshing: false,
        isCompact: false,
        nowMs: now,
        onRefresh: noop,
      })
    )
  );
  assert.match(quotaEn, />QUOTA</);
  assert.match(quotaEn, /Resets in 3d/);
  assert.match(quotaEn, />7d</);

  const settingsEn = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(SettingsModal, {
        open: true,
        settings: { human_name: "Human", human_mention_alerts_enabled: false, language: "en" },
        authStatus: {
          password_configured: true,
          credentials: [],
          zero_cookie: true,
          human_handle: "Human",
        },
        touchIdHwAvailable: true,
        openAlertCount: 0,
        onClose: noop,
        onToggleHumanAlerts: asyncNoop,
        onChangeLanguage: asyncNoop,
        onDismissAllAlerts: asyncNoop,
        onOpenSecurity: noop,
      })
    )
  );
  assert.match(settingsEn, />Settings</);
  assert.match(settingsEn, />Language</);
  assert.match(settingsEn, />English</);
  assert.match(settingsEn, />中文</);

  const boardEn = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(BoardBar, {
        board: { room: "General", max_chars: 600, used_chars: 0, items: [] },
        isMobile: false,
        onSave: asyncNoop,
        onDelete: asyncNoop,
      })
    )
  );
  assert.match(boardEn, />Pinned</);
  assert.match(boardEn, /\+ Item/);

  const msgEn = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(MessageItem, {
        msg: {
          id: 1,
          room_id: 1,
          seq: 1,
          kind: "text",
          sender_role: "human",
          verified_human: true,
          sender_conv_id: null,
          sender_handle: "Human",
          text_body: "1. top item\n  1.a. sub item\n2. second item",
          file_refs: [],
          media_items: [],
          mentions: {},
          acks: [],
          created_at: "2026-12-20T07:40:00Z",
        },
      })
    )
  );
  assert.match(msgEn, />Verified</);
  assert.match(msgEn, /msg-ol-sub/);
  assert.match(msgEn, />1\.a\.</);

  assert.match(
    composerPlaceholderForViewport("General", "Loading…", {
      isMobile: false,
      isTouchLike: false,
      lang: "en",
    }),
    /Message #General/
  );
  assert.equal(formatNewMessagesBadge(3, "en"), "3 new messages below");
  assert.equal(formatResetCountdown("2026-12-20T08:30:00Z", now, "en"), "Resets in 50m");
  const ctxEn = deriveMemberContextSummary(
    {
      used_tokens: 100000,
      limit_tokens: 400000,
      remaining_tokens: 300000,
      remaining_pct: 75,
      model: "Claude",
      updated_at: "2026-12-20T07:40:00Z",
      source: "reported",
    },
    "en"
  );
  assert.equal(ctxEn.label, "Context 25%");
  assert.equal(ctxEn.detail, "100k/400k");
  assert.equal(ctxEn.level, "ok");
});
