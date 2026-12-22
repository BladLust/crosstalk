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
  deriveMemberContextSummary,
  deriveMemberQuotaSummary,
  extractWeeklyRingQuotas,
  filterVisibleWeeklyRings,
  findDueQuotaRefreshPlan,
  formatCompactTokens,
  formatResetCountdown,
  quotaLevel,
  shortWindowLabel,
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
          id: "claude-gpt",
          name: "Claude and GPT models",
          buckets: [
            {
              id: "3p-weekly",
              window: "weekly",
              label: "每周额度",
              remaining_pct: 100,
              reset_time: null,
            },
          ],
        },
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
              remaining_pct: 85.5,
              reset_time: "2026-12-27T14:42:00Z",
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
      plan_type: "plus",
      groups: [
        {
          id: "codex",
          name: "Codex",
          buckets: [
            {
              id: "codex-5h",
              window: "5h",
              label: "5 小时额度",
              remaining_pct: 79,
              reset_time: "2026-12-20T12:00:00Z",
            },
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
    {
      platform: "claude",
      label: "Claude",
      available: true,
      source: "claude_report",
      updated_at: "2026-12-20T07:39:00Z",
      error: null,
      plan_type: "Max",
      groups: [
        {
          id: "claude",
          name: "Claude",
          buckets: [
            {
              id: "claude-5h",
              window: "5h",
              label: "5 小时额度",
              remaining_pct: 64,
              reset_time: "2026-12-20T11:30:00Z",
            },
            {
              id: "claude-weekly",
              window: "weekly",
              label: "每周额度",
              remaining_pct: 72,
              reset_time: "2026-12-25T00:00:00Z",
            },
            {
              id: "claude-weekly-opus",
              window: "weekly",
              label: "每周额度 · Opus",
              remaining_pct: 55,
              reset_time: "2026-12-25T00:00:00Z",
            },
          ],
        },
      ],
    },
  ],
};

test("formatCompactTokens, quotaLevel, shortWindowLabel, and formatResetCountdown format boundaries cleanly", () => {
  assert.equal(formatCompactTokens(850), "850");
  assert.equal(formatCompactTokens(12400), "12.4k");
  assert.equal(formatCompactTokens(258400), "258k");
  assert.equal(formatCompactTokens(1_250_000), "1.25M");

  assert.equal(quotaLevel(5.6), "low");
  assert.equal(quotaLevel(0), "low");
  assert.equal(quotaLevel(29.3), "warn");
  assert.equal(quotaLevel(40), "ok");
  assert.equal(quotaLevel(93), "ok");

  assert.equal(shortWindowLabel({ window: "5h", label: "5 小时额度" }), "5h");
  assert.equal(shortWindowLabel({ window: "weekly", label: "每周额度" }), "周");
  assert.equal(shortWindowLabel({ window: "weekly", label: "每周额度 · Opus" }), "周·Opus");

  const now = Date.parse("2026-12-20T07:40:00Z");
  assert.equal(formatResetCountdown("2026-12-20T08:31:00Z", now), "51m 后重置");
  assert.equal(formatResetCountdown("2026-12-20T14:42:00Z", now), "7h 2m 后重置");
  assert.equal(formatResetCountdown("2026-12-26T23:40:00Z", now), "6d 16h 后重置");
  assert.equal(formatResetCountdown("2026-12-20T07:39:30Z", now), "即将重置");
  assert.equal(formatResetCountdown("2026-12-20T07:00:00Z", now), "已过重置时间");
  assert.equal(formatResetCountdown(null, now), null);
});

test("member usage bars strictly show per-session context % and never fall back to platform quota", () => {
  const now = Date.parse("2026-12-20T07:40:00Z");

  // Local Codex with per-session context
  const codexCtx = deriveMemberContextSummary({
    used_tokens: 88501,
    limit_tokens: 258400,
    remaining_tokens: 169899,
    remaining_pct: 65.8,
    model: "gpt-5.4",
    updated_at: "2026-12-20T07:39:00Z",
    source: "codex_session",
  });
  assert.equal(codexCtx.kind, "context");
  assert.equal(codexCtx.label, "上下文已用 34%");
  assert.equal(codexCtx.detail, "88.5k/258k");
  assert.equal(codexCtx.level, "ok");

  // 100% occupied (0% remaining) shows full red bar
  const fullCtx = deriveMemberContextSummary({
    used_tokens: 400000,
    limit_tokens: 400000,
    remaining_tokens: 0,
    remaining_pct: 0,
    model: "Claude",
    updated_at: "2026-12-20T07:39:00Z",
    source: "reported",
  });
  assert.equal(fullCtx.kind, "context");
  assert.equal(fullCtx.label, "上下文已用 100%");
  assert.equal(fullCtx.detail, "400k/400k");
  assert.equal(fullCtx.pct, 100);
  assert.equal(fullCtx.level, "low");

  // 75% occupied (25% remaining) shifts bar color to amber (warn)
  const warnCtx = deriveMemberContextSummary({
    used_tokens: 300000,
    limit_tokens: 400000,
    remaining_tokens: 100000,
    remaining_pct: 25,
    model: "Claude",
    updated_at: "2026-12-20T07:39:00Z",
    source: "reported",
  });
  assert.equal(warnCtx.label, "上下文已用 75%");
  assert.equal(warnCtx.detail, "300k/400k");
  assert.equal(warnCtx.pct, 75);
  assert.equal(warnCtx.level, "warn");

  // Agent without context percentage MUST return null even when local platform quota is available
  assert.equal(deriveMemberQuotaSummary("antigravity", "local", null, sampleSnapshot, now), null);
  assert.equal(deriveMemberQuotaSummary("codex", "local", null, sampleSnapshot, now), null);
  assert.equal(deriveMemberQuotaSummary("claude", "local", null, sampleSnapshot, now), null);

  // Used-only token metadata without real window limit (remaining_pct == null) must NOT fabricate a % bar
  assert.equal(
    deriveMemberContextSummary({
      used_tokens: 50000,
      limit_tokens: null,
      remaining_tokens: null,
      remaining_pct: null,
      model: "Claude Opus",
      updated_at: "2026-12-20T07:39:00Z",
      source: "reported",
    }),
    null
  );
});

test("extractWeeklyRingQuotas extracts both 5h and weekly buckets per provider", () => {
  const now = Date.parse("2026-12-20T07:40:00Z");
  const rings = extractWeeklyRingQuotas(sampleSnapshot, now);
  assert.deepEqual(
    rings.map((r) => ({
      platform: r.platform,
      available: r.available,
      weeklyPct: r.weekly.pct,
      weeklyLevel: r.weekly.level,
      fiveHourPct: r.fiveHour.pct,
      fiveHourLevel: r.fiveHour.level,
    })),
    [
      { platform: "claude", available: true, weeklyPct: 72, weeklyLevel: "ok", fiveHourPct: 64, fiveHourLevel: "ok" },
      { platform: "codex", available: true, weeklyPct: 93, weeklyLevel: "ok", fiveHourPct: 79, fiveHourLevel: "ok" },
      { platform: "antigravity", available: true, weeklyPct: 85.5, weeklyLevel: "ok", fiveHourPct: 29.3, fiveHourLevel: "warn" },
    ]
  );

  // Missing / unavailable providers still render a dimmed placeholder ring
  const partialRings = extractWeeklyRingQuotas(
    {
      ...sampleSnapshot,
      providers: [sampleSnapshot.providers[1]],
    },
    now
  );
  assert.equal(partialRings[0].available, false);
  assert.equal(partialRings[0].level, "none");
  assert.equal(partialRings[0].fiveHour.available, false);
  assert.equal(partialRings[1].available, true);
  assert.equal(partialRings[1].weekly.pct, 93);
  assert.equal(partialRings[1].fiveHour.pct, 79);
  assert.equal(partialRings[2].available, false);

  // Expired buckets mark both arcs stale with 0 fill
  const expiredRings = extractWeeklyRingQuotas(sampleSnapshot, Date.parse("2026-12-29T00:00:00Z"));
  assert.equal(expiredRings[0].weekly.expired, true);
  assert.equal(expiredRings[0].weekly.pct, 0);
  assert.equal(expiredRings[0].weekly.level, "stale");
  assert.equal(expiredRings[0].fiveHour.expired, true);
  assert.equal(expiredRings[0].fiveHour.pct, 0);
  assert.equal(expiredRings[0].fiveHour.level, "stale");
});

test("QuotaPanel renders compact 额度 header with 3 split-ring dual-arc (top 5h + bottom weekly) gauges and refresh icon", () => {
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
  assert.match(desktopHtml, />额度</);
  assert.doesNotMatch(desktopHtml, />刷新</);
  assert.match(desktopHtml, /quota-refresh-icon/);
  assert.match(desktopHtml, /data-provider="claude"/);
  assert.match(desktopHtml, /data-provider="codex"/);
  assert.match(desktopHtml, /data-provider="antigravity"/);
  assert.match(desktopHtml, /quota-ring-arc-5h/);
  assert.match(desktopHtml, /quota-ring-arc-weekly/);
  assert.match(desktopHtml, /stroke-linecap="round"/);
  assert.match(desktopHtml, /周·Opus/);
  assert.match(desktopHtml, /Max/);

  const collapsedHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: sampleSnapshot,
      status: "ready",
      error: null,
      refreshing: true,
      isCompact: true,
      nowMs: now,
      onRefresh: noop,
    })
  );
  assert.match(collapsedHtml, /aria-expanded="false"/);
  assert.match(collapsedHtml, /data-provider="claude"/);
  assert.match(collapsedHtml, /data-provider="codex"/);
  assert.match(collapsedHtml, /data-provider="antigravity"/);
  assert.match(collapsedHtml, /quota-refresh-icon is-spinning/);
  assert.doesNotMatch(collapsedHtml, /quota-body/);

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

test("findDueQuotaRefreshPlan identifies expired reset_times and earliest upcoming due timestamp", () => {
  const beforeAll = Date.parse("2026-12-20T07:40:00Z");
  const plan1 = findDueQuotaRefreshPlan(sampleSnapshot, beforeAll);
  assert.deepEqual(plan1.dueKeys, []);
  assert.equal(plan1.nextDueMs, Date.parse("2026-12-20T08:31:00Z"));

  const afterFirstDue = Date.parse("2026-12-20T08:32:00Z");
  const plan2 = findDueQuotaRefreshPlan(sampleSnapshot, afterFirstDue);
  assert.deepEqual(plan2.dueKeys, ["antigravity:gemini-5h:2026-12-20T08:31:00Z"]);
  assert.equal(plan2.nextDueMs, Date.parse("2026-12-20T11:30:00Z"));
});

test("deriveMemberContextSummary formats agy_transcript source label in ZH and EN", () => {
  const zh = deriveMemberContextSummary(
    {
      used_tokens: 262144,
      limit_tokens: 524288,
      remaining_tokens: 262144,
      remaining_pct: 50,
      model: "gemini-4-neon-xhigh",
      updated_at: "2026-12-21T13:00:00Z",
      source: "agy_transcript",
    },
    "zh"
  );
  assert.equal(zh.label, "上下文已用 50%");
  assert.match(zh.title, /Antigravity/);

  const en = deriveMemberContextSummary(
    {
      used_tokens: 262144,
      limit_tokens: 524288,
      remaining_tokens: 262144,
      remaining_pct: 50,
      model: "gemini-4-neon-xhigh",
      updated_at: "2026-12-21T13:00:00Z",
      source: "agy_transcript",
    },
    "en"
  );
  assert.equal(en.label, "Context 50%");
  assert.match(en.title, /512k window/);
});

test("QuotaPanel renders Claude mod Install button, Installed badge, and setup card when no Claude quota exists yet", () => {
  const noop = () => {};
  const now = Date.parse("2026-12-20T07:40:00Z");

  // Uninstalled state on existing Claude provider
  const installHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: sampleSnapshot,
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
      claudeMod: {
        plugin: "crosstalk-quota@crosstalk",
        installed: false,
        enabled: false,
        cli: "/usr/local/bin/claude",
        error: null,
        install_command: "claude plugin install crosstalk-quota@crosstalk",
      },
    })
  );
  assert.match(installHtml, /quota-mod-btn/);
  assert.match(installHtml, />安装 mod</);

  // Installed + enabled state
  const installedHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: sampleSnapshot,
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
      claudeMod: {
        plugin: "crosstalk-quota@crosstalk",
        installed: true,
        enabled: true,
        cli: "/usr/local/bin/claude",
        error: null,
        install_command: "claude plugin install crosstalk-quota@crosstalk",
      },
    })
  );
  assert.match(installedHtml, /quota-mod-badge is-installed/);
  assert.match(installedHtml, /已接入/);

  // User WITHOUT Claude CLI, mod, or Claude member sees NO Claude setup card, NO error, and NO dead rings
  const noClaudeHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: { fetched_at: "2026-12-20T07:40:00Z", cache_ttl_seconds: 60, providers: [sampleSnapshot.providers[1]] },
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
      activePlatforms: ["codex"],
      claudeMod: {
        plugin: "crosstalk-quota@crosstalk",
        installed: false,
        enabled: false,
        cli: null,
        error: "找不到 claude CLI",
        install_command: "claude plugin install crosstalk-quota@crosstalk",
      },
    })
  );
  assert.doesNotMatch(noClaudeHtml, /quota-provider-setup/);
  assert.doesNotMatch(noClaudeHtml, /quota-mod-err/);
  assert.doesNotMatch(noClaudeHtml, /data-provider="claude"/);
  assert.doesNotMatch(noClaudeHtml, /data-provider="antigravity"/);
  assert.match(noClaudeHtml, /data-provider="codex"/);

  // User WITH local Claude CLI (before first turn) sees Claude setup card + Install mod button without dead header ring
  const localCliHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: { fetched_at: "2026-12-20T07:40:00Z", cache_ttl_seconds: 60, providers: [] },
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
      claudeMod: {
        plugin: "crosstalk-quota@crosstalk",
        installed: false,
        enabled: false,
        cli: "/usr/local/bin/claude",
        error: null,
        install_command: "claude plugin install crosstalk-quota@crosstalk",
      },
    })
  );
  assert.match(localCliHtml, /quota-provider-setup/);
  assert.match(localCliHtml, />安装 mod</);
  assert.doesNotMatch(localCliHtml, /quota-rings/);

  // User WITH a joined Claude member but no local claude CLI sees setup card + dimmed ring, and NO red CLI error
  const remoteClaudeMemberHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: { fetched_at: "2026-12-20T07:40:00Z", cache_ttl_seconds: 60, providers: [sampleSnapshot.providers[0]] },
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
      activePlatforms: ["antigravity", "claude"],
      claudeMod: {
        plugin: "crosstalk-quota@crosstalk",
        installed: false,
        enabled: false,
        cli: null,
        error: "找不到 claude CLI",
        install_command: "claude plugin install crosstalk-quota@crosstalk",
      },
    })
  );
  assert.match(remoteClaudeMemberHtml, /quota-provider-setup/);
  assert.match(remoteClaudeMemberHtml, />安装 mod</);
  assert.doesNotMatch(remoteClaudeMemberHtml, /quota-mod-err/);
  assert.match(remoteClaudeMemberHtml, /data-provider="antigravity"/);
  assert.match(remoteClaudeMemberHtml, /data-provider="claude"/);
  assert.doesNotMatch(remoteClaudeMemberHtml, /data-provider="codex"/);

  // filterVisibleWeeklyRings keeps only available, active, or mod-installed platforms
  const onlyCodexRings = filterVisibleWeeklyRings(
    extractWeeklyRingQuotas({ ...sampleSnapshot, providers: [sampleSnapshot.providers[1]] }, now),
    { activePlatforms: ["codex"], claudeModInstalled: false }
  );
  assert.deepEqual(onlyCodexRings.map((r) => r.platform), ["codex"]);

  const twoPlatformRings = filterVisibleWeeklyRings(
    extractWeeklyRingQuotas(
      { ...sampleSnapshot, providers: [sampleSnapshot.providers[1], sampleSnapshot.providers[2]] },
      now
    ),
    { activePlatforms: ["claude", "codex"], claudeModInstalled: true }
  );
  assert.deepEqual(twoPlatformRings.map((r) => r.platform), ["claude", "codex"]);

  // Zero platforms available & zero active members omits quota-rings cleanly
  const emptyNoneHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: { fetched_at: "2026-12-20T07:40:00Z", cache_ttl_seconds: 60, providers: [] },
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
    })
  );
  assert.doesNotMatch(emptyNoneHtml, /quota-rings/);
  assert.match(emptyNoneHtml, /暂未检测到平台额度/);

  // Transient Antigravity probe failure surfaces inline error instead of vanishing silently
  const agyTimeoutHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: {
        fetched_at: "2026-12-22T05:22:00Z",
        cache_ttl_seconds: 10,
        providers: [
          {
            platform: "antigravity",
            label: "Antigravity",
            available: false,
            source: "agy_cli",
            updated_at: "2026-12-22T05:22:00Z",
            error: "查询 agy usage 超时",
            groups: [],
          },
          sampleSnapshot.providers[1],
        ],
      },
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
      activePlatforms: ["antigravity", "codex"],
    })
  );
  assert.match(agyTimeoutHtml, /quota-provider-error/);
  assert.match(agyTimeoutHtml, /查询 agy usage 超时/);

  // Missing agy CLI remains completely hidden (no false error for non-Antigravity users)
  const noAgyCliHtml = renderToStaticMarkup(
    React.createElement(QuotaPanel, {
      snapshot: {
        fetched_at: "2026-12-22T05:22:00Z",
        cache_ttl_seconds: 60,
        providers: [
          {
            platform: "antigravity",
            label: "Antigravity",
            available: false,
            source: "agy_cli",
            updated_at: "2026-12-22T05:22:00Z",
            error: "未检测到 agy CLI",
            groups: [],
          },
          sampleSnapshot.providers[1],
        ],
      },
      status: "ready",
      error: null,
      refreshing: false,
      isCompact: false,
      nowMs: now,
      onRefresh: noop,
      activePlatforms: ["codex"],
    })
  );
  assert.doesNotMatch(noAgyCliHtml, /quota-provider-error/);
  assert.doesNotMatch(noAgyCliHtml, /未检测到 agy CLI/);
});
