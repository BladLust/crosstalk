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
const {
  deriveMemberQuotaSummary,
  formatCompactTokens,
  formatQuotaCollapsedSummary,
  formatResetCountdown,
  quotaLevel,
} = await server.ssrLoadModule("/src/quotaFormat.ts");
const { QuotaPanel } = await server.ssrLoadModule("/src/components/QuotaPanel.tsx");
await server.close();

const sampleSnapshot = {
  fetched_at: "2026-12-20T07:40:00Z",
  cache_ttl_seconds: 60,
  providers: [
    {
      platform: "antigravity",
      label: "Antigravity",
      available: true,
      source: "agy_cli",
      updated_at: "2026-12-20T07:40:00Z",
      error: null,
      groups: [
        {
          id: "gemini-models",
          name: "Gemini Models",
          buckets: [
            {
              id: "gemini-5h",
              window: "5h",
              label: "5 小时额度",
              remaining_pct: 29.3,
              reset_time: "2026-12-20T08:31:00Z",
            },
            {
              id: "gemini-weekly",
              window: "weekly",
              label: "每周额度",
              remaining_pct: 5.6,
              reset_time: "2026-12-20T14:42:00Z",
            },
          ],
        },
        {
          id: "claude-gpt",
          name: "Claude and GPT models",
          buckets: [
            {
              id: "3p-5h",
              window: "5h",
              label: "5 小时额度",
              remaining_pct: 100,
              reset_time: null,
            },
          ],
        },
      ],
    },
    {
      platform: "codex",
      label: "Codex",
      available: true,
      source: "codex_sessions",
      updated_at: "2026-12-20T07:38:00Z",
      error: null,
      plan_type: "prolite",
      groups: [
        {
          id: "codex",
          name: "Codex",
          buckets: [
            {
              id: "codex-weekly",
              window: "weekly",
              label: "每周额度",
              remaining_pct: 93,
              reset_time: "2026-12-26T23:40:00Z",
            },
          ],
        },
      ],
    },
  ],
};

test("formatCompactTokens, quotaLevel, and formatResetCountdown format boundaries cleanly", () => {
  assert.equal(formatCompactTokens(850), "850");
  assert.equal(formatCompactTokens(12400), "12.4k");
  assert.equal(formatCompactTokens(258400), "258k");
  assert.equal(formatCompactTokens(1_250_000), "1.25M");

  assert.equal(quotaLevel(5.6), "low");
  assert.equal(quotaLevel(0), "low");
  assert.equal(quotaLevel(29.3), "warn");
  assert.equal(quotaLevel(40), "ok");
  assert.equal(quotaLevel(93), "ok");

  const now = Date.parse("2026-12-20T07:40:00Z");
  assert.equal(formatResetCountdown("2026-12-20T08:31:00Z", now), "51m 后重置");
  assert.equal(formatResetCountdown("2026-12-20T14:42:00Z", now), "7h 2m 后重置");
  assert.equal(formatResetCountdown("2026-12-26T23:40:00Z", now), "6d 16h 后重置");
  assert.equal(formatResetCountdown("2026-12-20T07:39:30Z", now), "即将重置");
  assert.equal(formatResetCountdown("2026-12-20T07:00:00Z", now), "已过重置时间");
  assert.equal(formatResetCountdown(null, now), null);
});

test("deriveMemberQuotaSummary prefers per-session context, falls back to local platform quota, and isolates remote hosts", () => {
  const now = Date.parse("2026-12-20T07:40:00Z");

  // Local Codex with per-session context
  const codexCtx = deriveMemberQuotaSummary(
    "codex",
    "local",
    {
      used_tokens: 88501,
      limit_tokens: 258400,
      remaining_tokens: 169899,
      remaining_pct: 65.8,
      model: "gpt-5.4",
      updated_at: "2026-12-20T07:39:00Z",
      source: "codex_session",
    },
    sampleSnapshot,
    now
  );
  assert.equal(codexCtx.kind, "context");
  assert.equal(codexCtx.label, "上下文剩 66%");
  assert.equal(codexCtx.detail, "170k/258k");
  assert.equal(codexCtx.level, "ok");

  // 0% remaining context is still shown (not treated as falsy)
  const emptyCtx = deriveMemberQuotaSummary(
    "claude",
    "gpu-1",
    {
      used_tokens: 200000,
      limit_tokens: 200000,
      remaining_tokens: 0,
      remaining_pct: 0,
      model: "Claude",
      updated_at: "2026-12-20T07:39:00Z",
      source: "reported",
    },
    sampleSnapshot,
    now
  );
  assert.equal(emptyCtx.kind, "context");
  assert.equal(emptyCtx.label, "上下文剩 0%");
  assert.equal(emptyCtx.level, "low");

  // Local Antigravity with unknown model explicitly labels every group in deterministic order
  const agyUnknown = deriveMemberQuotaSummary("antigravity", "local", null, sampleSnapshot, now);
  assert.equal(agyUnknown.kind, "platform");
  assert.equal(agyUnknown.label, "账号额度");
  assert.equal(agyUnknown.detail, "Claude/GPT 100% · Gemini 6%");
  assert.equal(agyUnknown.level, "low");

  // Local Antigravity with model metadata matches exact group regardless of provider.groups order
  const swappedSnapshot = {
    ...sampleSnapshot,
    providers: [
      {
        ...sampleSnapshot.providers[0],
        groups: [...sampleSnapshot.providers[0].groups].reverse(),
      },
      sampleSnapshot.providers[1],
    ],
  };
  const claudeUsageMeta = {
    used_tokens: null,
    limit_tokens: null,
    remaining_tokens: null,
    remaining_pct: null,
    model: "Claude Opus 5.5",
    updated_at: null,
    source: "reported",
  };
  const geminiUsageMeta = {
    ...claudeUsageMeta,
    model: "Gemini Neon",
  };

  const claudeOrig = deriveMemberQuotaSummary("antigravity", "local", claudeUsageMeta, sampleSnapshot, now);
  const claudeSwapped = deriveMemberQuotaSummary("antigravity", "local", claudeUsageMeta, swappedSnapshot, now);
  assert.equal(claudeOrig.label, "账号额度 · Claude/GPT");
  assert.equal(claudeOrig.detail, "5h 100%");
  assert.equal(claudeOrig.level, "ok");
  assert.deepEqual(claudeSwapped, claudeOrig);

  const geminiOrig = deriveMemberQuotaSummary("antigravity", "local", geminiUsageMeta, sampleSnapshot, now);
  const geminiSwapped = deriveMemberQuotaSummary("antigravity", "local", geminiUsageMeta, swappedSnapshot, now);
  assert.equal(geminiOrig.label, "账号额度 · Gemini");
  assert.equal(geminiOrig.detail, "5h 29% · 周 6%");
  assert.equal(geminiOrig.level, "low");
  assert.deepEqual(geminiSwapped, geminiOrig);

  const unknownSwapped = deriveMemberQuotaSummary("antigravity", "local", null, swappedSnapshot, now);
  assert.deepEqual(unknownSwapped, agyUnknown);

  // Remote agent without per-session context MUST NOT show local host quota
  const remoteAgent = deriveMemberQuotaSummary("antigravity", "gpu-1", null, sampleSnapshot, now);
  assert.equal(remoteAgent, null);

  // Collapsed summary explicitly labels bottleneck group and is independent of group order
  assert.equal(formatQuotaCollapsedSummary(sampleSnapshot, now), "agy(Gemini) 6% · codex 93%");
  assert.equal(formatQuotaCollapsedSummary(swappedSnapshot, now), "agy(Gemini) 6% · codex 93%");

  // Expired 0% buckets (reset_time in the past) must NOT show misleading red 0% in member row or collapsed summary
  const expiredSnapshot = {
    fetched_at: "2026-12-20T07:40:00Z",
    cache_ttl_seconds: 60,
    providers: [
      {
        platform: "codex",
        label: "Codex",
        available: true,
        source: "codex_sessions",
        updated_at: "2026-12-19T00:00:00Z",
        error: null,
        plan_type: "prolite",
        groups: [
          {
            id: "codex",
            name: "Codex",
            buckets: [
              {
                id: "codex-wk",
                window: "weekly",
                label: "每周额度",
                remaining_pct: 0,
                reset_time: "2026-12-20T06:00:00Z",
              },
            ],
          },
        ],
      },
    ],
  };
  const expiredMember = deriveMemberQuotaSummary("codex", "local", null, expiredSnapshot, now);
  assert.equal(expiredMember.level, "stale");
  assert.equal(expiredMember.detail, "已过期（待刷新）");
  assert.equal(formatQuotaCollapsedSummary(expiredSnapshot, now), "codex 已过期");
});

test("QuotaPanel renders expanded on desktop, collapsed with summary on compact viewports, and error retry state", () => {
  const noop = () => {};
  const now = Date.parse("2026-12-20T07:40:00Z");

  const desktopHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: sampleSnapshot,
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
    })
  );
  assert.match(desktopHtml, /aria-expanded="true"/);
  assert.match(desktopHtml, /Antigravity/);
  assert.match(desktopHtml, /Gemini Models/);
  assert.match(desktopHtml, /Codex/);
  assert.match(desktopHtml, /prolite/);

  const mobileHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: sampleSnapshot,
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: true,
      nowMs: now,
      onRefresh: noop,
    })
  );
  assert.match(mobileHtml, /aria-expanded="false"/);
  assert.match(mobileHtml, /agy\(Gemini\) 6% · codex 93%/);
  assert.doesNotMatch(mobileHtml, /quota-body/);

  const expiredHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: sampleSnapshot,
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: Date.parse("2026-12-28T00:00:00Z"),
      onRefresh: noop,
    })
  );
  assert.match(expiredHtml, /已过期/);
  assert.match(expiredHtml, /lvl-stale/);

  const errorHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: null,
      status: "error",
      error: "HTTP 503",
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
    })
  );
  assert.match(errorHtml, /HTTP 503/);
  assert.match(errorHtml, /重试/);
});
