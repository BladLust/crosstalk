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
const { PasswordPromptModal, isEscapeDismissKey } = await server.ssrLoadModule(
  "/src/components/PasswordPromptModal.tsx"
);
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
await server.close();

test("isEscapeDismissKey recognizes Escape variants and ignores IME composition", () => {
  assert.equal(isEscapeDismissKey({ key: "Escape" }), true);
  assert.equal(isEscapeDismissKey({ key: "Esc" }), true);
  assert.equal(isEscapeDismissKey({ code: "Escape" }), true);
  assert.equal(isEscapeDismissKey({ key: "Enter" }), false);
  assert.equal(isEscapeDismissKey({ key: "Escape", isComposing: true }), false);
  assert.equal(isEscapeDismissKey({ key: "Escape", keyCode: 229 }), false);
});

test("PasswordPromptModal renders accessible dialog with password field and inline error in ZH/EN", () => {
  const noop = () => {};
  const closed = renderToStaticMarkup(
    React.createElement(PasswordPromptModal, {
      open: false,
      humanName: "User",
      note: null,
      password: "",
      sending: false,
      onPasswordChange: noop,
      onSubmit: noop,
      onClose: noop,
    })
  );
  assert.equal(closed, "");

  const zhHtml = renderToStaticMarkup(
    React.createElement(PasswordPromptModal, {
      open: true,
      humanName: "User",
      note: null,
      password: "",
      sending: false,
      error: "密码错误",
      onPasswordChange: noop,
      onSubmit: noop,
      onClose: noop,
    })
  );
  assert.match(zhHtml, /role="dialog"/);
  assert.match(zhHtml, /aria-modal="true"/);
  assert.match(zhHtml, /验证 User 密码发送/);
  assert.match(zhHtml, /type="password"/);
  assert.match(zhHtml, /alert-err">密码错误/);

  const enHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(PasswordPromptModal, {
        open: true,
        humanName: "User",
        note: "Touch ID unavailable",
        password: "secret",
        sending: false,
        onPasswordChange: noop,
        onSubmit: noop,
        onClose: noop,
      })
    )
  );
  assert.match(enHtml, /Verify User Password/);
  assert.match(enHtml, /Touch ID unavailable/);
  assert.match(enHtml, />Cancel</);
  assert.match(enHtml, />Send</);
});
