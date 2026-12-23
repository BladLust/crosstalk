import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";

const server = await createServer({
  configFile: false, server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
const {
  renderMarkdown,
  countMarkdownStats,
  formatWordCountLabel,
  formatWordCountTitle,
} = await server.ssrLoadModule("/src/markdown.ts");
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

test("countMarkdownStats counts bilingual CJK + Latin words and excludes syntax noise", () => {
  const doc = [
    "---",
    "title: Ignore Front Matter",
    "tags:",
    "  - draft",
    "---",
    "# 标题 Summary",
    "",
    "你好，世界！don't skip **well-known** v2.1 [文档](../notes/long-path.md) ![图](img.png).",
    "",
    "<!-- hidden comment -->",
    "",
    "| 列1 | Col2 |",
    "|---|---|",
    "| 甲 | beta |",
    "",
    "Let $x_i + y_i$ equal `result_ok`.",
  ].join("\n");

  const stats = countMarkdownStats(doc);
  // CJK: 标题(2) + 你好世界(4) + 文档(2) + 列(1) + 甲(1) = 10
  assert.equal(stats.cjkChars, 10);
  // Latin/num: Summary, don't, skip, well-known, v2.1, 1, Col2, beta, Let, equal, result_ok = 11
  assert.equal(stats.latinWords, 11);
  // Math: $x_i + y_i$ = 1
  assert.equal(stats.mathTokens, 1);
  assert.equal(stats.words, 22);
  assert.equal(stats.lines, 16);
  assert.equal(stats.readingMinutes, 1);
  assert.ok(stats.chars > 0);
});

test("countMarkdownStats handles empty docs, horizontal rules, and fenced code blocks", () => {
  assert.deepEqual(countMarkdownStats("   \n\n "), {
    words: 0,
    cjkChars: 0,
    latinWords: 0,
    mathTokens: 0,
    chars: 0,
    lines: 0,
    readingMinutes: 0,
  });

  // Leading horizontal rule without YAML key-value pairs is NOT stripped
  const hrDoc = "---\n\n# Hello world\n\n---\n";
  const hrStats = countMarkdownStats(hrDoc);
  assert.equal(hrStats.words, 2);
  assert.equal(hrStats.latinWords, 2);

  // Fenced code counts code tokens without counting fence markers/language name
  const codeDoc = "```python\ndef add(a, b):\n    return a + b\n```";
  const codeStats = countMarkdownStats(codeDoc);
  // def, add, a, b, return, a, b = 7
  assert.equal(codeStats.words, 7);
});

test("formatWordCountLabel and formatWordCountTitle localize zh/en cleanly", () => {
  const mixed = {
    words: 1234,
    cjkChars: 800,
    latinWords: 434,
    mathTokens: 0,
    chars: 3456,
    lines: 82,
    readingMinutes: 4,
  };
  assert.equal(formatWordCountLabel(mixed, "zh"), "1,234 字");
  assert.equal(formatWordCountLabel(mixed, "en"), "1,234 words");
  assert.equal(
    formatWordCountTitle(mixed, "zh"),
    "1,234 字（中文/CJK 800，英文/数字 434） · 3,456 字符 · 82 行 · 约 4 分钟阅读"
  );
  assert.equal(
    formatWordCountTitle(mixed, "en"),
    "1,234 words (800 CJK, 434 Latin/num) · 3,456 chars · 82 lines · ~4 min read"
  );

  const single = {
    words: 1,
    cjkChars: 0,
    latinWords: 1,
    mathTokens: 0,
    chars: 1,
    lines: 1,
    readingMinutes: 1,
  };
  assert.equal(formatWordCountLabel(single, "en"), "1 word");
  assert.equal(formatWordCountTitle(single, "en"), "1 word · 1 char · 1 line · ~1 min read");

  const empty = {
    words: 0,
    cjkChars: 0,
    latinWords: 0,
    mathTokens: 0,
    chars: 0,
    lines: 0,
    readingMinutes: 0,
  };
  assert.equal(formatWordCountLabel(empty, "en"), "0 words");
  assert.equal(formatWordCountTitle(empty, "en"), "0 words · 0 chars · 0 lines");
  assert.equal(formatWordCountTitle(empty, "zh"), "0 字 · 0 字符 · 0 行");
});
