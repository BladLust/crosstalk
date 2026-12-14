import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";

const server = await createServer({
  configFile: false, server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
const { renderMarkdown } = await server.ssrLoadModule("/src/markdown.ts");
await server.close();

const render = text => renderMarkdown(text, "/tmp/报告 A/任务.md");

test("relative Markdown, images, fragments and external links", () => {
  const html = render("[笔记](../笔记.md#foo) ![图](图%201.png) [段落](#foo) https://example.org");
  assert.ok(html.includes('/markdown?path=' + encodeURIComponent('/tmp/笔记.md') + '#foo'));
  assert.ok(html.includes('/api/files/raw?path=' + encodeURIComponent('/tmp/报告 A/图 1.png')));
  assert.ok(html.includes('href="#foo"'));
  assert.match(html, /href="https:\/\/example.org" target="_blank" rel="noopener noreferrer"/);
});

test("tables, math, fenced code, repeated headings and unsafe HTML", () => {
  const html = render([
    "# 段落", "# 段落", "", "| A | B |", "|--|--|", "| 1 | 2 |", "",
    "$x_i$ and `$x_i$`", "", "```txt", "$x_i$", "```", "",
    "<script>alert(1)</script>", "[bad](javascript:alert(1))",
  ].join("\n"));
  assert.match(html, /<table>/);
  assert.match(html, /id="段落-1"/);
  assert.match(html, /class="katex"/);
  assert.match(html, /<code>\$x_i\$<\/code>/);
  assert.match(html, /<pre><code class="language-txt">\$x_i\$/);
  assert.doesNotMatch(html, /<script|href="javascript:/i);
});
