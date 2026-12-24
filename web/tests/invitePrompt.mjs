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
  deriveCrosstalkDocPaths,
  buildAgentInvitePrompt,
  validateInviteHandle,
} = await server.ssrLoadModule("/src/invitePrompt.ts");
const { InviteAgentModal } = await server.ssrLoadModule(
  "/src/components/InviteAgentModal.tsx"
);
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
await server.close();

test("deriveCrosstalkDocPaths resolves global RULE.md, room RULE.md, and INTEGRATION.md", () => {
  assert.deepEqual(deriveCrosstalkDocPaths("/opt/crosstalk/rooms/MyProject/"), {
    roomRulePath: "/opt/crosstalk/rooms/MyProject/RULE.md",
    globalRulePath: "/opt/crosstalk/rooms/RULE.md",
    integrationPath: "/opt/crosstalk/INTEGRATION.md",
  });

  // Custom directory not nested under /rooms omits integrationPath instead of guessing wrong
  assert.deepEqual(deriveCrosstalkDocPaths("/tmp/custom-dir/MyProject"), {
    roomRulePath: "/tmp/custom-dir/MyProject/RULE.md",
    globalRulePath: "/tmp/custom-dir/RULE.md",
    integrationPath: null,
  });

  assert.deepEqual(deriveCrosstalkDocPaths(null), {
    roomRulePath: null,
    globalRulePath: null,
    integrationPath: null,
  });
});

test("validateInviteHandle strips @, enforces server regex/reserved names, and warns on duplicates", () => {
  assert.deepEqual(validateInviteHandle("  @Opus  ", ["Neon"], "Human", "en"), {
    normalized: "Opus",
    error: null,
    warning: null,
  });

  assert.ok(validateInviteHandle("bad name", [], "Human", "en").error);
  assert.ok(validateInviteHandle("all", [], "Human", "en").error);
  assert.ok(validateInviteHandle("human", [], "Human", "zh").error);

  const dup = validateInviteHandle("neon", ["Neon"], "Human", "en");
  assert.equal(dup.error, null);
  assert.match(dup.warning || "", /@Neon/);
});

test("buildAgentInvitePrompt tailors commands per harness (codex, antigravity, claude, other)", () => {
  const codex = buildAgentInvitePrompt({
    room: "Research",
    collabDir: "/srv/crosstalk/rooms/Research",
    handle: "@Astra",
    harness: "codex",
    lang: "en",
  });
  assert.match(codex, /as `@Astra`/);
  assert.match(codex, /--id "\$CODEX_THREAD_ID" --name Astra --platform codex/);
  assert.match(codex, /codex queue/);
  assert.doesNotMatch(codex, /CLAUDE_CODE_HOST_SESSION_ID/);

  const agy = buildAgentInvitePrompt({
    room: "Research",
    collabDir: "/srv/crosstalk/rooms/Research",
    handle: "Neon",
    harness: "antigravity",
    lang: "zh",
  });
  assert.match(agy, /以 `@Neon` 的身份/);
  assert.match(agy, /--platform antigravity/);
  assert.match(agy, /chatroom watch --id <你的会话ID> --once --timeout 0/);

  const claude = buildAgentInvitePrompt({
    room: "Research",
    collabDir: "/srv/crosstalk/rooms/Research",
    handle: "Opus",
    harness: "claude",
    lang: "en",
  });
  assert.match(claude, /--platform claude --platform-ref "\$CLAUDE_CODE_HOST_SESSION_ID"/);
  assert.match(claude, /chatroom watch --id "\$CLAUDE_CODE_HOST_SESSION_ID" --once --include-busy/);

  const other = buildAgentInvitePrompt({
    room: "Research",
    collabDir: null,
    handle: "Helper",
    harness: "other",
    lang: "en",
  });
  assert.match(other, /--name Helper --platform other/);
  assert.match(other, /Global rules: `rooms\/RULE\.md`/);
});

test("InviteAgentModal renders accessible dialog with handle input, 4 harness options, and preview", () => {
  const noop = () => {};
  const closed = renderToStaticMarkup(
    React.createElement(InviteAgentModal, {
      open: false,
      room: "Research",
      collabDir: "/srv/crosstalk/rooms/Research",
      existingHandles: ["Opus"],
      humanName: "User",
      onClose: noop,
    })
  );
  assert.equal(closed, "");

  const enHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(InviteAgentModal, {
        open: true,
        room: "Research",
        collabDir: "/srv/crosstalk/rooms/Research",
        existingHandles: ["Opus"],
        humanName: "User",
        onClose: noop,
      })
    )
  );
  assert.match(enHtml, /role="dialog"/);
  assert.match(enHtml, /Invite Agent to #Research/);
  assert.match(enHtml, />Codex</);
  assert.match(enHtml, />Antigravity \(agy\)</);
  assert.match(enHtml, />Claude</);
  assert.match(enHtml, />Other</);
  assert.match(enHtml, /Copy Invite Prompt/);
  assert.match(enHtml, /chatroom join --room Research/);
});
