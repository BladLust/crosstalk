import MarkdownIt from "markdown-it";
import { api } from "./api";
import type { Language } from "./i18n";
import { renderLatex } from "./math";

export interface MarkdownWordStats {
  words: number;
  cjkChars: number;
  latinWords: number;
  mathTokens: number;
  chars: number;
  lines: number;
  readingMinutes: number;
}

const CJK_CHAR_RE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/gu;
const LATIN_WORD_RE = /[\p{L}\p{N}]+(?:['’._-][\p{L}\p{N}]+)*/gu;
const YAML_FRONT_MATTER_RE = /^(?:\uFEFF)?---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/;

// Relative files go through the same server-side path checks as a file chip.
function resolveRef(file: string, raw: string, image: boolean) {
  if (raw.startsWith("#")) return raw;
  if (/^(https?:|\/\/)/i.test(raw) || (!image && /^mailto:/i.test(raw))) return raw;
  if (/^[a-z][a-z+.-]*:/i.test(raw)) return "";
  try {
    const base = new URL(file.split("/").map(encodeURIComponent).join("/"), "http://local/");
    const url = new URL(raw, base);
    const path = decodeURIComponent(url.pathname);
    return (!image && /\.(md|markdown)$/i.test(path) ? api.markdownUrl(path) : api.fileRawUrl(path)) + url.hash;
  } catch {
    return "";
  }
}

function createMarkdownIt(allowHtml = false): MarkdownIt {
  const md = new MarkdownIt({ html: allowHtml, linkify: true });
  // Parse before Markdown can consume TeX backslashes and underscores.
  md.inline.ruler.before("escape", "math", (state, silent) => {
    const pos = state.pos;
    if (state.src[pos] !== "$") return false;
    const marker = state.src.startsWith("$$", pos) ? "$$" : "$";
    const start = pos + marker.length;
    if (marker === "$" && /\s/.test(state.src[start])) return false;
    let end = state.src.indexOf(marker, start);
    while (end >= start && state.src[end - 1] === "\\") end = state.src.indexOf(marker, end + 1);
    if (end <= start || end >= state.posMax) return false;
    const expr = state.src.slice(start, end);
    if (marker === "$" && (/\n|\s$/.test(expr) || /\d/.test(state.src[end + 1]))) return false;
    if (!silent) {
      const t = state.push("math", "span", 0);
      t.content = expr;
      t.markup = marker;
    }
    state.pos = end + marker.length;
    return true;
  });
  return md;
}

function stripYamlFrontMatter(source: string): string {
  const match = source.match(YAML_FRONT_MATTER_RE);
  if (!match) return source;
  const lines = match[1].split(/\r?\n/);
  let hasKey = false;
  for (const line of lines) {
    if (!line.trim()) continue;
    if (/^[A-Za-z0-9_.-]+(?:\s+[A-Za-z0-9_.-]+)?\s*:/.test(line)) {
      hasKey = true;
      continue;
    }
    if (/^\s+/.test(line) || /^-\s+/.test(line)) {
      continue;
    }
    return source;
  }
  return hasKey ? source.slice(match[0].length) : source;
}

function stripHtmlMarkup(raw: string): string {
  return raw.replace(/<!--[\s\S]*?-->/g, " ").replace(/<[^>]+>/g, " ");
}

function countSourceLines(source: string): number {
  if (!source.trim()) return 0;
  return source.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n").length;
}

export function countMarkdownStats(source: string): MarkdownWordStats {
  const lines = countSourceLines(source);
  const body = stripYamlFrontMatter(source);
  if (!body.trim()) {
    return { words: 0, cjkChars: 0, latinWords: 0, mathTokens: 0, chars: 0, lines, readingMinutes: 0 };
  }

  const md = createMarkdownIt(true);
  const tokens = md.parse(body, {});
  const textChunks: string[] = [];
  let mathTokens = 0;
  let mathChars = 0;

  for (const block of tokens) {
    if (block.type === "inline" && block.children) {
      let chunk = "";
      for (const child of block.children) {
        if (child.type === "text" || child.type === "code_inline") {
          chunk += child.content;
        } else if (child.type === "softbreak" || child.type === "hardbreak") {
          chunk += " ";
        } else if (child.type === "math") {
          const compact = child.content.replace(/\s+/g, "");
          if (compact.length > 0) {
            mathTokens += 1;
            mathChars += [...compact].length;
          }
          chunk += " ";
        } else if (child.type === "html_inline") {
          chunk += stripHtmlMarkup(child.content);
        }
      }
      if (chunk) textChunks.push(chunk);
    } else if (block.type === "fence" || block.type === "code_block") {
      if (block.content) textChunks.push(block.content);
    } else if (block.type === "html_block") {
      const cleaned = stripHtmlMarkup(block.content);
      if (cleaned.trim()) textChunks.push(cleaned);
    }
  }

  const plainText = textChunks.join("\n");
  const cjkChars = plainText.match(CJK_CHAR_RE)?.length ?? 0;
  const nonCjkText = plainText.replace(CJK_CHAR_RE, " ");
  const latinWords = nonCjkText.match(LATIN_WORD_RE)?.length ?? 0;
  const words = cjkChars + latinWords + mathTokens;
  const chars = [...plainText.replace(/\s+/g, "")].length + mathChars;
  const readingMinutes =
    words === 0 ? 0 : Math.max(1, Math.round(cjkChars / 350 + (latinWords + mathTokens) / 200));

  return { words, cjkChars, latinWords, mathTokens, chars, lines, readingMinutes };
}

export function formatWordCountLabel(stats: MarkdownWordStats, lang: Language): string {
  const num = stats.words.toLocaleString(lang === "en" ? "en-US" : "zh-CN");
  if (lang === "en") {
    return `${num} ${stats.words === 1 ? "word" : "words"}`;
  }
  return `${num} 字`;
}

export function formatWordCountTitle(stats: MarkdownWordStats, lang: Language): string {
  const locale = lang === "en" ? "en-US" : "zh-CN";
  const fmt = (n: number) => n.toLocaleString(locale);
  const wordsLabel = formatWordCountLabel(stats, lang);

  if (stats.words === 0) {
    return lang === "en"
      ? `${wordsLabel} · 0 chars · ${fmt(stats.lines)} ${stats.lines === 1 ? "line" : "lines"}`
      : `${wordsLabel} · 0 字符 · ${fmt(stats.lines)} 行`;
  }

  const breakdown: string[] = [];
  if (stats.cjkChars > 0) {
    breakdown.push(lang === "en" ? `${fmt(stats.cjkChars)} CJK` : `中文/CJK ${fmt(stats.cjkChars)}`);
  }
  if (stats.latinWords > 0) {
    breakdown.push(lang === "en" ? `${fmt(stats.latinWords)} Latin/num` : `英文/数字 ${fmt(stats.latinWords)}`);
  }
  if (stats.mathTokens > 0) {
    breakdown.push(lang === "en" ? `${fmt(stats.mathTokens)} math` : `公式 ${fmt(stats.mathTokens)}`);
  }

  const breakdownText =
    breakdown.length > 1 || stats.mathTokens > 0
      ? lang === "en"
        ? ` (${breakdown.join(", ")})`
        : `（${breakdown.join("，")}）`
      : "";

  if (lang === "en") {
    return [
      `${wordsLabel}${breakdownText}`,
      `${fmt(stats.chars)} ${stats.chars === 1 ? "char" : "chars"}`,
      `${fmt(stats.lines)} ${stats.lines === 1 ? "line" : "lines"}`,
      `~${fmt(stats.readingMinutes)} min read`,
    ].join(" · ");
  }

  return [
    `${wordsLabel}${breakdownText}`,
    `${fmt(stats.chars)} 字符`,
    `${fmt(stats.lines)} 行`,
    `约 ${fmt(stats.readingMinutes)} 分钟阅读`,
  ].join(" · ");
}

export function renderMarkdown(source: string, file: string) {
  const md = createMarkdownIt(false);
  md.renderer.rules.math = (tokens, i) => renderLatex(tokens[i].content, tokens[i].markup === "$$");
  const ids = new Set<string>();
  md.core.ruler.push("document_links", (state) => {
    state.tokens.forEach((block, i) => {
      if (block.type === "heading_open") {
        const slug = state.tokens[i + 1].content.toLowerCase().trim()
          .replace(/[^\p{L}\p{N}_ -]/gu, "").replace(/ +/g, "-") || "section";
        let id = slug, n = 1;
        while (ids.has(id)) id = slug + "-" + n++;
        ids.add(id);
        block.attrSet("id", id);
      }
      for (const t of block.children ?? []) {
        const image = t.type === "image";
        if (!image && t.type !== "link_open") continue;
        const attr = image ? "src" : "href";
        const url = resolveRef(file, t.attrGet(attr) || "", image);
        t.attrSet(attr, url);
        if (image) {
          t.attrSet("loading", "lazy");
          t.attrSet("referrerpolicy", "no-referrer");
        }
        else if (!url.startsWith("#")) {
          t.attrSet("target", "_blank");
          t.attrSet("rel", "noopener noreferrer");
        }
      }
    });
  });
  return md.render(source);
}
