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
const { MessageMarkdown } = await server.ssrLoadModule(
  "/src/components/MessageMarkdown.tsx"
);
const { MessageItem, setHumanHandle } = await server.ssrLoadModule(
  "/src/components/MessageItem.tsx"
);
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
await server.close();

function renderMd(
  text,
  { resolved = [], human = "human", fileRefs = [], lang = "en" } = {}
) {
  return renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang },
      React.createElement(MessageMarkdown, {
        text,
        resolvedMentions: new Set(resolved.map((h) => h.toLowerCase())),
        humanHandleLower: human.toLowerCase(),
        fileRefs,
      })
    )
  );
}

test("renders headings, emphasis, strikethrough, blockquotes, hr, tables, and task lists", () => {
  const html = renderMd(
    [
      "# Summary",
      "## Details",
      "",
      "**Bold** *italic* ~~old~~ `CLAUDE_CODE_HOST_SESSION_ID` and keep_underscores_intact.",
      "",
      "> Quoted note with **@Opus**",
      "",
      "---",
      "",
      "| Col A | Col B |",
      "| :--- | ---: |",
      "| `val` | 42 |",
      "",
      "- [x] Shipped feature",
      "- [ ] Follow-up item",
    ].join("\n"),
    { resolved: ["Opus"] }
  );

  assert.match(html, /<h1 class="msg-heading msg-h1">Summary<\/h1>/);
  assert.match(html, /<h2 class="msg-heading msg-h2">Details<\/h2>/);
  assert.match(html, /<strong>Bold<\/strong>/);
  assert.match(html, /<em>italic<\/em>/);
  assert.match(html, /<s>old<\/s>/);
  assert.match(html, /keep_underscores_intact/);
  assert.doesNotMatch(html, /<em>underscores<\/em>/);
  assert.match(html, /<blockquote class="msg-blockquote">.*mention-pill">@Opus<\/span>/);
  assert.match(html, /<hr class="msg-hr"\/>/);
  assert.match(html, /<div class="msg-table-wrap"><table class="msg-table">/);
  assert.match(html, /text-align:right/);
  assert.match(html, /msg-task-item is-done/);
  assert.match(html, /type="checkbox"[^>]*checked=""/);
  assert.match(html, /Shipped feature/);
  assert.match(html, /Follow-up item/);
});

test("preserves outline sub-alpha lists (1.a.), numbered values, Unicode bullets, and soft line breaks", () => {
  const html = renderMd(
    [
      "Line one",
      "Line two",
      "",
      "1. Top **item**",
      "  1.a. Sub **bold** with `@Opus`",
      "  1.b. Second sub",
      "2. Next numbered item",
      "",
      "• Unicode bullet one",
      "• Unicode bullet two",
    ].join("\n")
  );

  assert.match(html, /Line one<br\/>Line two/);
  assert.match(html, /class="msg-list msg-ol has-sub"/);
  assert.match(html, /<li value="1">Top <strong>item<\/strong><\/li>/);
  assert.match(html, /<li class="msg-ol-sub"><span class="msg-ol-sub-marker">1\.a\.<\/span> <span>Sub <strong>bold<\/strong>/);
  assert.match(html, /<li class="msg-ol-sub"><span class="msg-ol-sub-marker">1\.b\.<\/span> <span>Second sub<\/span><\/li>/);
  assert.match(html, /<li value="2">Next numbered item<\/li>/);
  assert.match(html, /<ul class="msg-list msg-ul"><li>Unicode bullet one<\/li><li>Unicode bullet two<\/li><\/ul>/);
});

test("renders all 4 LaTeX math delimiters while protecting shell vars, currency, and code spans", () => {
  const html = renderMd(
    [
      "Inline $x_i + y_i$ and \\(a^2 + b^2\\) with `$x_i$`.",
      "Prices $5-$10 or $100 and $200 or \\$50 and shell $HOME and $PATH.",
      "",
      "$$",
      "\\sum_{i=1}^n x_i = 0",
      "$$",
      "",
      "\\[E = mc^2\\]",
      "",
      "```bash",
      "echo $HOME && echo '$$not_math$$'",
      "```",
    ].join("\n")
  );

  assert.match(html, /class="math-inline" title="x_i \+ y_i"/);
  assert.match(html, /class="math-inline" title="a\^2 \+ b\^2"/);
  assert.match(html, /<code class="inline-code">\$x_i\$<\/code>/);
  assert.ok(html.includes("$5-$10"));
  assert.ok(html.includes("$100 and $200"));
  assert.ok(html.includes("$50"));
  assert.ok(html.includes("$HOME and $PATH"));
  assert.match(html, /class="math-display" title="\\sum_\{i=1\}\^n x_i = 0"/);
  assert.match(html, /class="math-display" title="E = mc\^2"/);
  assert.match(html, /<span class="code-lang">bash<\/span>/);
  assert.match(html, /code-copy-btn/);
  assert.ok(html.includes("echo $HOME &amp;&amp; echo &#x27;$$not_math$$&#x27;"));
});

test("handles bare URLs next to CJK, @mentions, verified file_refs, and blocks XSS/remote images", () => {
  const html = renderMd(
    [
      "看下 https://example.com/a，@User 和 @Opus 顺便看下 server/app.py 与 user@example.com。",
      "[报告](/safe/report.md) [中文报告](/safe/报告%201.md) [直连](/safe/中文笔记.md) [秘密](/secret/key.txt) [xss](javascript:alert(1))",
      "![tracker](https://evil.example/px.png)",
      "<script>alert(1)</script>",
      "Inline code `@User` should not be a pill.",
    ].join("\n"),
    {
      resolved: ["Opus"],
      human: "User",
      fileRefs: [
        {
          path: "/safe/report.md",
          name: "report.md",
          exists: true,
          is_dir: false,
          size: 120,
          ext: ".md",
          protected: false,
        },
        {
          path: "/safe/报告 1.md",
          name: "报告 1.md",
          exists: true,
          is_dir: false,
          size: 140,
          ext: ".md",
          protected: false,
        },
        {
          path: "/safe/中文笔记.md",
          name: "中文笔记.md",
          exists: true,
          is_dir: false,
          size: 90,
          ext: ".md",
          protected: false,
        },
        {
          path: "/secret/key.txt",
          name: "key.txt",
          exists: true,
          is_dir: false,
          size: 10,
          ext: ".txt",
          protected: true,
        },
      ],
    }
  );

  assert.match(html, /href="https:\/\/example\.com\/a"[^>]*>https:\/\/example\.com\/a<\/a>，/);
  assert.match(html, /mention-pill mention-human">@User<\/span>/);
  assert.match(html, /mention-pill">@Opus<\/span>/);
  assert.doesNotMatch(html, /href="http:\/\/server\/app\.py"/);
  assert.doesNotMatch(html, /mailto:user@example\.com/);
  assert.ok(html.includes('href="/markdown?path=' + encodeURIComponent("/safe/report.md") + '"'));
  assert.ok(html.includes('href="/markdown?path=' + encodeURIComponent("/safe/报告 1.md") + '"'));
  assert.ok(html.includes('href="/markdown?path=' + encodeURIComponent("/safe/中文笔记.md") + '"'));
  assert.doesNotMatch(html, /\/secret\/key\.txt/);
  assert.doesNotMatch(html, /href="javascript:/i);
  assert.doesNotMatch(html, /<img\b/i);
  assert.doesNotMatch(html, /<script\b/i);
  assert.match(html, /<code class="inline-code">@User<\/code>/);
});

test("MessageItem keeps alarm messages plain while rendering regular messages as Markdown", () => {
  setHumanHandle("User");
  const alarmHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(MessageItem, {
        msg: {
          id: 9,
          room_id: 1,
          seq: 9,
          kind: "text",
          sender_role: "agent",
          verified_human: false,
          sender_conv_id: null,
          sender_handle: "Alarm",
          text_body: "**raw alarm**",
          file_refs: [],
          media_items: [],
          mentions: { alarm_id: 42 },
          acks: [],
          created_at: "2026-12-24T08:00:00Z",
        },
      })
    )
  );
  assert.match(alarmHtml, /<div class="msg-text">\*\*raw alarm\*\*<\/div>/);
  assert.doesNotMatch(alarmHtml, /<strong>raw alarm<\/strong>/);
});
