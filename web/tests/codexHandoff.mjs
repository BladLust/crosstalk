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
  CodexHandoffModal,
  CodexModeInfoTip,
  canInterruptCodexTurn,
  codexDesktopThreadUrl,
  deriveCodexStatusLine,
  formatCodexInterruptError,
  isLocalCodexMember,
} = await server.ssrLoadModule("/src/components/CodexHandoffModal.tsx");
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
await server.close();

const baseCodexMember = {
  conv_id: "01234567-abcd-7abc-8def-1234567890ab",
  handle: "Astra",
  platform: "codex",
  platform_session_ref: null,
  host_id: "local",
  status: "idle",
  status_updated_at: "2026-12-30T00:00:00Z",
  status_stale: false,
  heartbeat_at: null,
  watch_online: false,
  last_read_seq: 10,
  joined_at: "2026-12-28T00:00:00Z",
  codex_control: {
    mode: "background",
    runtime_state: "idle",
    holds_lock: false,
    turn_id: null,
    started_at: null,
  },
};

test("codex handoff helpers handle local Codex detection, URL validation, and independent lock states", () => {
  assert.equal(isLocalCodexMember(baseCodexMember), true);
  assert.equal(isLocalCodexMember({ ...baseCodexMember, host_id: "remote-1" }), false);
  assert.equal(isLocalCodexMember({ ...baseCodexMember, platform: "claude" }), false);

  assert.equal(
    codexDesktopThreadUrl("01234567-abcd-7abc-8def-1234567890ab"),
    "codex://threads/01234567-abcd-7abc-8def-1234567890ab"
  );
  assert.equal(codexDesktopThreadUrl("not-a-uuid"), null);
  assert.equal(codexDesktopThreadUrl("javascript:alert(1)"), null);

  // Running turn holds lock even when codex_wake is absent (post-ack)
  const runningLine = deriveCodexStatusLine(
    {
      codex_wake: undefined,
      codex_control: {
        mode: "background",
        runtime_state: "running",
        holds_lock: true,
        turn_id: "turn-1",
        started_at: "2026-12-30T06:00:00Z",
      },
    },
    "zh"
  );
  assert.deepEqual(runningLine, { text: "后台执行中（占写锁）", tone: "active" });

  // Desktop mode while turn is still finishing
  const windingDown = deriveCodexStatusLine(
    {
      codex_wake: undefined,
      codex_control: {
        mode: "desktop",
        runtime_state: "running",
        holds_lock: true,
        turn_id: "turn-1",
        started_at: "2026-12-30T06:00:00Z",
      },
    },
    "en"
  );
  assert.equal(windingDown?.tone, "warn");
  assert.match(windingDown?.text || "", /waiting for turn to release lock/);

  // Desktop mode idle with queued reminder
  const desktopQueued = deriveCodexStatusLine(
    {
      codex_wake: "queued",
      codex_control: {
        mode: "desktop",
        runtime_state: "idle",
        holds_lock: false,
        turn_id: null,
        started_at: null,
      },
    },
    "zh"
  );
  assert.equal(desktopQueued?.tone, "desktop");
  assert.match(desktopQueued?.text || "", /Desktop/);

  // Interrupt eligibility strictly requires holds_lock + running + non-empty turn_id
  assert.equal(
    canInterruptCodexTurn({
      mode: "desktop",
      runtime_state: "running",
      holds_lock: true,
      turn_id: "turn-9",
      started_at: "2026-12-30T06:00:00Z",
    }),
    true
  );
  assert.equal(
    canInterruptCodexTurn({
      mode: "desktop",
      runtime_state: "starting",
      holds_lock: true,
      turn_id: null,
      started_at: "2026-12-30T06:00:00Z",
    }),
    false
  );
  assert.match(formatCodexInterruptError("timeout", "zh"), /写锁未确认释放/);
  assert.match(formatCodexInterruptError("turn_mismatch", "en"), /nothing was interrupted/);
});

test("CodexHandoffModal and CodexModeInfoTip render busy and released states in ZH and EN", () => {
  const noop = () => {};
  assert.equal(
    renderToStaticMarkup(
      React.createElement(CodexHandoffModal, {
        member: null,
        interrupting: false,
        error: null,
        onInterrupt: noop,
        onClose: noop,
      })
    ),
    ""
  );

  const busyZh = renderToStaticMarkup(
    React.createElement(CodexHandoffModal, {
      member: {
        ...baseCodexMember,
        codex_control: {
          mode: "desktop",
          runtime_state: "running",
          holds_lock: true,
          turn_id: "turn-42",
          started_at: "2026-12-30T06:00:00Z",
        },
      },
      interrupting: false,
      error: "超时未退出",
      onInterrupt: noop,
      onClose: noop,
    })
  );
  assert.match(busyZh, /role="dialog"/);
  assert.match(busyZh, /等待本轮完成/);
  assert.match(busyZh, /中断本轮…/);
  assert.match(busyZh, /超时未退出/);
  assert.doesNotMatch(busyZh, /codex:\/\/threads\//);

  const releasedEn = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(CodexHandoffModal, {
        member: {
          ...baseCodexMember,
          codex_control: {
            mode: "desktop",
            runtime_state: "idle",
            holds_lock: false,
            turn_id: null,
            started_at: null,
          },
        },
        interrupting: false,
        error: "stale interrupt error should not show once lock is released",
        onInterrupt: noop,
        onClose: noop,
      })
    )
  );
  assert.match(releasedEn, /lock released/);
  assert.match(releasedEn, /Open in Codex Desktop/);
  assert.match(releasedEn, /href="codex:\/\/threads\/01234567-abcd-7abc-8def-1234567890ab"/);
  assert.doesNotMatch(releasedEn, /stale interrupt error/);

  const tipHtml = renderToStaticMarkup(
    React.createElement(CodexModeInfoTip, { mode: "background" })
  );
  assert.match(tipHtml, /codex-info-btn/);
  assert.match(tipHtml, /title=""/);
  assert.match(tipHtml, />i<\/button>/);
});
