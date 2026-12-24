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
const { UpdatesModal } = await server.ssrLoadModule("/src/components/UpdatesModal.tsx");
const { getLocalDayKey, shouldRunDailyUpdateCheck } = await server.ssrLoadModule(
  "/src/updatesHelpers.ts"
);
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
await server.close();

const sampleLocal = {
  available: true,
  current_sha: "c35d1ec",
  branch: "main",
  remote_ref: "origin/main",
  error: null,
  installed: [
    {
      sha: "c35d1ec",
      date: "2026-12-21T12:51:00Z",
      tag: "feature",
      note_en: "Upgraded quota indicators to Codex-style split rings.",
      note_zh: "侧边栏额度指示升级为 Codex 风格同半径双弧。",
      subject: "feat(web): display Codex-style split-ring 5h and weekly quota gauges",
      installed: true,
    },
  ],
};

const sampleRemoteAhead = {
  checked_at: "2026-12-21T13:45:00Z",
  remote_ref: "origin/main",
  remote_sha: "abc1234",
  ahead_count: 2,
  up_to_date: false,
  error: null,
  uninstalled: [
    {
      sha: "abc1234",
      date: "2026-12-21T13:44:00Z",
      tag: "feature",
      note_en: "Added dynamic room search with calendar view.",
      note_zh: "新增房间动态搜索与日历视图。",
      subject: "feat(search): add dynamic search",
      installed: false,
    },
    {
      sha: "def5678",
      date: "2026-12-21T13:40:00Z",
      tag: "fix",
      note_en: "Fixed Claude context cap estimation.",
      note_zh: "修复 Claude 上下文窗口上限读取。",
      subject: "fix(claude): real window cap",
      installed: false,
    },
  ],
};

test("UpdatesModal renders nothing when closed and distinguishes uninstalled vs installed commits", () => {
  const noop = () => {};
  const closed = renderToStaticMarkup(
    React.createElement(UpdatesModal, { open: false, onClose: noop })
  );
  assert.equal(closed, "");

  const zhHtml = renderToStaticMarkup(
    React.createElement(UpdatesModal, {
      open: true,
      initialLocal: sampleLocal,
      initialRemote: sampleRemoteAhead,
      onClose: noop,
    })
  );
  assert.match(zhHtml, /role="dialog"/);
  assert.match(zhHtml, /发现 2 个新提交领先当前版本/);
  assert.match(zhHtml, /update-card is-uninstalled/);
  assert.match(zhHtml, /update-card is-installed/);
  assert.match(zhHtml, /未安装/);
  assert.match(zhHtml, /当前版本/);
  assert.match(zhHtml, /新增房间动态搜索与日历视图/);
  assert.match(zhHtml, /侧边栏额度指示升级为 Codex 风格同半径双弧/);

  const enHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(UpdatesModal, {
        open: true,
        initialLocal: sampleLocal,
        initialRemote: sampleRemoteAhead,
        onClose: noop,
      })
    )
  );
  assert.match(enHtml, /2 new commits ahead on origin\/main/);
  assert.match(enHtml, /Available Updates \(2\)/);
  assert.match(enHtml, /Added dynamic room search with calendar view\./);
  assert.match(enHtml, /Upgraded quota indicators to Codex-style split rings\./);
});

test("daily update check runs once per local calendar day", () => {
  const today = getLocalDayKey(new Date(2026, 11, 24, 9, 30));
  assert.equal(today, "2026-12-24");
  assert.equal(shouldRunDailyUpdateCheck(null, today), true);
  assert.equal(
    shouldRunDailyUpdateCheck({ dayKey: "2026-12-23", aheadCount: 0, checkedAt: "" }, today),
    true
  );
  assert.equal(
    shouldRunDailyUpdateCheck({ dayKey: "2026-12-24", aheadCount: 2, checkedAt: "" }, today),
    false
  );
});

test("UpdatesModal shows verified one-click update button when eligible and block reason when not", () => {
  const noop = () => {};
  const eligibleHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(UpdatesModal, {
        open: true,
        initialLocal: sampleLocal,
        initialRemote: { ...sampleRemoteAhead, can_apply: true },
        authConfigured: true,
        canUseTouchId: true,
        onApplyUpdateWithTouchId: async () => null,
        onApplyUpdateWithPassword: async () => {
          throw new Error("unused");
        },
        onClose: noop,
      })
    )
  );
  assert.match(eligibleHtml, /Touch ID Update/);
  assert.match(eligibleHtml, /Copy agent prompt/);

  const blockedHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "zh" },
      React.createElement(UpdatesModal, {
        open: true,
        initialLocal: sampleLocal,
        initialRemote: {
          ...sampleRemoteAhead,
          can_apply: false,
          apply_block_reason_zh: "当前在 develop 分支（一键安全更新仅允许在 main 分支执行）。",
        },
        authConfigured: true,
        canUseTouchId: true,
        onApplyUpdateWithTouchId: async () => null,
        onClose: noop,
      })
    )
  );
  assert.doesNotMatch(blockedHtml, /Touch ID 一键更新/);
  assert.match(blockedHtml, /当前在 develop 分支/);
  assert.match(blockedHtml, /复制更新指令给 Agent/);
});
