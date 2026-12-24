import MarkdownIt from "markdown-it";
import type Token from "markdown-it/lib/token.mjs";
import React, { useMemo, useState } from "react";
import { api } from "../api";
import { tr, useLanguage } from "../i18n";
import { renderLatex } from "../math";
import type { FileRef } from "../types";

const SUB_ALPHA_RE = /^(\d+\.[a-z]+[.)])[ \t]+/;
const TASK_PREFIX_RE = /^\[([ xX])\][ \t]+/;
const MENTION_RE = /(?:^|[\s(\[{\"'（【，。：；！？*/_])@[A-Za-z0-9_-]+/g;
const LINKIFY_CJK_TRAIL_RE = /[，。；！？、（）【】《》“”‘’\u3000-\u303f\u4e00-\u9fff\uff00-\uffef].*$/;
const LINKIFY_ASCII_TRAIL_RE = /[.,;:!?)'"]+$/;

function findClosingInlineDollar(src: string, start: number, max: number): number {
  let i = start;
  while (i < max) {
    if (src[i] === "\n") return -1;
    if (src[i] === "\\" && i + 1 < max) {
      i += 2;
      continue;
    }
    if (src[i] === "$") {
      const prev = i > start ? src[i - 1] : "";
      if (prev && !/\s/.test(prev) && src[i + 1] !== "$") {
        return i;
      }
      return -1;
    }
    i += 1;
  }
  return -1;
}

function findClosingDisplayDollar(src: string, start: number, max: number): number {
  let i = start;
  while (i < max - 1) {
    if (src[i] === "\\" && i + 1 < max) {
      i += 2;
      continue;
    }
    if (src[i] === "$" && src[i + 1] === "$") {
      return i;
    }
    i += 1;
  }
  return -1;
}

function findClosingEscapedPair(src: string, start: number, max: number, closeChar: string, allowNewline: boolean): number {
  let i = start;
  while (i < max - 1) {
    if (!allowNewline && src[i] === "\n") return -1;
    if (src[i] === "\\" && src[i + 1] === closeChar) {
      let bs = 0;
      let k = i - 1;
      while (k >= start && src[k] === "\\") {
        bs += 1;
        k -= 1;
      }
      if (bs % 2 === 0) return i;
    }
    i += 1;
  }
  return -1;
}

function isUnescapedBackslashAt(src: string, pos: number): boolean {
  let bs = 0;
  let k = pos - 1;
  while (k >= 0 && src[k] === "\\") {
    bs += 1;
    k -= 1;
  }
  return bs % 2 === 0;
}

function createChatMarkdownIt(): MarkdownIt {
  const md = new MarkdownIt({
    html: false,
    linkify: true,
    breaks: true,
  });
  // Disable fuzzy domain/email autolinking so filenames like app.py or README.md stay plain text.
  md.linkify.set({ fuzzyLink: false, fuzzyEmail: false });

  // Block-level display math: $$...$$ or \[...\] (single-line or multi-line).
  md.block.ruler.before("paragraph", "math_block", (state, startLine, endLine, silent) => {
    const startPos = state.bMarks[startLine] + state.tShift[startLine];
    const maxPos = state.eMarks[startLine];
    if (startPos + 2 > maxPos) return false;
    // Standard CommonMark 4-space indented code check
    if (state.sCount[startLine] - state.blkIndent >= 4) return false;

    const firstTwo = state.src.slice(startPos, startPos + 2);
    if (firstTwo !== "$$" && firstTwo !== "\\[") return false;
    const closeMarker = firstTwo === "$$" ? "$$" : "\\]";

    const lineTail = state.src.slice(startPos + 2, maxPos);
    const trimmedTail = lineTail.trim();

    // Single-line display math: $$ expr $$ or \[ expr \]
    if (trimmedTail.length > closeMarker.length && trimmedTail.endsWith(closeMarker)) {
      const expr = trimmedTail.slice(0, -closeMarker.length).trim();
      if (expr) {
        if (silent) return true;
        const token = state.push("math_block", "div", 0);
        token.block = true;
        token.content = expr;
        token.markup = firstTwo;
        token.map = [startLine, startLine + 1];
        state.line = startLine + 1;
        return true;
      }
    }

    // Multi-line display math: opening marker alone (or with initial content) until a line ending with closeMarker
    let nextLine = startLine + 1;
    let found = false;
    const bodyLines: string[] = [];
    if (trimmedTail && trimmedTail !== closeMarker) {
      bodyLines.push(lineTail);
    }
    while (nextLine < endLine) {
      const lStart = state.bMarks[nextLine] + state.tShift[nextLine];
      const lMax = state.eMarks[nextLine];
      const lineStr = state.src.slice(lStart, lMax);
      const trimmedLine = lineStr.trim();
      if (trimmedLine.endsWith(closeMarker)) {
        const beforeClose = trimmedLine.slice(0, -closeMarker.length);
        if (beforeClose.trim()) {
          bodyLines.push(beforeClose);
        }
        found = true;
        break;
      }
      bodyLines.push(lineStr);
      nextLine += 1;
    }

    if (!found) return false;
    const expr = bodyLines.join("\n").trim();
    if (!expr) return false;
    if (silent) return true;

    const token = state.push("math_block", "div", 0);
    token.block = true;
    token.content = expr;
    token.markup = firstTwo;
    token.map = [startLine, nextLine + 1];
    state.line = nextLine + 1;
    return true;
  }, { alt: ["paragraph", "reference", "blockquote", "list"] });

  // Inline math: $$...$$, \[...\], \(...\), and $...$ (registered before escape so TeX backslashes/underscores survive).
  md.inline.ruler.before("escape", "math_inline", (state, silent) => {
    const pos = state.pos;
    const max = state.posMax;
    const src = state.src;
    const ch = src[pos];

    // Check \[...\] or \(...\)
    if (ch === "\\" && pos + 1 < max && isUnescapedBackslashAt(src, pos)) {
      const next = src[pos + 1];
      if (next === "[") {
        const closeIdx = findClosingEscapedPair(src, pos + 2, max, "]", true);
        if (closeIdx !== -1) {
          const expr = src.slice(pos + 2, closeIdx);
          if (expr.trim()) {
            if (!silent) {
              const t = state.push("math_display_inline", "span", 0);
              t.content = expr;
              t.markup = "\\[";
            }
            state.pos = closeIdx + 2;
            return true;
          }
        }
      } else if (next === "(") {
        const closeIdx = findClosingEscapedPair(src, pos + 2, max, ")", false);
        if (closeIdx !== -1) {
          const expr = src.slice(pos + 2, closeIdx);
          if (expr.trim()) {
            if (!silent) {
              const t = state.push("math_inline", "span", 0);
              t.content = expr;
              t.markup = "\\(";
            }
            state.pos = closeIdx + 2;
            return true;
          }
        }
      }
      return false;
    }

    if (ch !== "$") return false;
    if (pos > 0 && src[pos - 1] === "\\" && isUnescapedBackslashAt(src, pos - 1)) {
      return false;
    }

    // Inline display math $$...$$
    if (src[pos + 1] === "$") {
      const closeIdx = findClosingDisplayDollar(src, pos + 2, max);
      if (closeIdx !== -1) {
        const expr = src.slice(pos + 2, closeIdx);
        if (expr.trim()) {
          if (!silent) {
            const t = state.push("math_display_inline", "span", 0);
            t.content = expr;
            t.markup = "$$";
          }
          state.pos = closeIdx + 2;
          return true;
        }
      }
      return false;
    }

    // Inline math $...$ (single-line; protects $HOME, $100 and $200, $5-$10)
    const prev = pos > 0 ? src[pos - 1] : "";
    const next = pos + 1 < max ? src[pos + 1] : "";
    const validOpen = next !== "" && !/[\s$]/.test(next) && !/[A-Za-z0-9\\]/.test(prev);
    if (!validOpen) return false;

    const closeIdx = findClosingInlineDollar(src, pos + 1, max);
    if (closeIdx === -1) return false;
    const expr = src.slice(pos + 1, closeIdx);
    const after = closeIdx + 1 < max ? src[closeIdx + 1] : "";
    if (!expr.trim() || /[0-9]/.test(after)) return false;

    if (!silent) {
      const t = state.push("math_inline", "span", 0);
      t.content = expr;
      t.markup = "$";
    }
    state.pos = closeIdx + 1;
    return true;
  });

  // Trim CJK characters and trailing punctuation mistakenly swallowed by linkify-it on bare URLs.
  md.core.ruler.after("linkify", "trim_cjk_linkify", (state) => {
    for (const block of state.tokens) {
      if (block.type !== "inline" || !block.children) continue;
      const nextChildren: Token[] = [];
      const kids = block.children;
      for (let i = 0; i < kids.length; i++) {
        const cur = kids[i];
        if (
          cur.type === "link_open" &&
          cur.markup === "linkify" &&
          i + 2 < kids.length &&
          kids[i + 1].type === "text" &&
          kids[i + 2].type === "link_close"
        ) {
          const textTok = kids[i + 1];
          const rawUrl = textTok.content;
          let cleanUrl = rawUrl.replace(LINKIFY_CJK_TRAIL_RE, "");
          cleanUrl = cleanUrl.replace(LINKIFY_ASCII_TRAIL_RE, "");
          if (cleanUrl && cleanUrl !== rawUrl && /^https?:\/\/.+/.test(cleanUrl)) {
            const trailing = rawUrl.slice(cleanUrl.length);
            cur.attrSet("href", cleanUrl);
            textTok.content = cleanUrl;
            nextChildren.push(cur, textTok, kids[i + 2]);
            const trailTok = new state.Token("text", "", 0);
            trailTok.content = trailing;
            nextChildren.push(trailTok);
            i += 2;
            continue;
          }
        }
        nextChildren.push(cur);
      }
      block.children = nextChildren;
    }
  });

  return md;
}

let cachedMd: MarkdownIt | null = null;
function getChatMarkdownIt(): MarkdownIt {
  if (!cachedMd) {
    cachedMd = createChatMarkdownIt();
  }
  return cachedMd;
}

/**
 * Normalize Unicode bullet lines (`• item`) to Markdown `- item` outside fenced code blocks.
 */
export function preprocessChatMarkdown(input: string): string {
  const lines = input.split("\n");
  let fenceChar: string | null = null;
  let fenceLen = 0;
  const out = lines.map((line) => {
    const trimmed = line.trimStart();
    if (fenceChar) {
      const closeRe = new RegExp(`^${fenceChar}{${fenceLen},}\\s*$`);
      if (closeRe.test(trimmed)) {
        fenceChar = null;
        fenceLen = 0;
      }
      return line;
    }
    const openM = trimmed.match(/^(`{3,}|~{3,})/);
    if (openM) {
      fenceChar = openM[1][0];
      fenceLen = openM[1].length;
      return line;
    }
    return line.replace(/^([ \t]*)•([ \t]+)/, "$1-$2");
  });
  return out.join("\n");
}

export function parseChatMarkdown(input: string): Token[] {
  return getChatMarkdownIt().parse(preprocessChatMarkdown(input), {});
}

export function resolveSafeMessageHref(rawHref: string, fileRefs: FileRef[]): string | null {
  const href = rawHref.trim();
  if (!href) return null;
  if (/^https?:\/\//i.test(href) || /^mailto:/i.test(href)) {
    return href;
  }
  let decoded = href;
  try {
    decoded = decodeURIComponent(href);
  } catch {
    // Keep original href if percent-encoding is malformed.
  }
  // Allow linking to server-verified, non-protected file_refs attached to this exact message.
  const matched = fileRefs.find(
    (fr) =>
      !fr.protected &&
      fr.exists &&
      !fr.is_dir &&
      (fr.path === href || fr.name === href || fr.path === decoded || fr.name === decoded)
  );
  if (matched) {
    return /\.(md|markdown)$/i.test(matched.name)
      ? api.markdownUrl(matched.path)
      : api.fileRawUrl(matched.path);
  }
  return null;
}

interface RenderCtx {
  resolvedMentions: Set<string>;
  humanHandleLower: string;
  fileRefs: FileRef[];
  inLink: boolean;
}

function findMatchingClose(tokens: Token[], openIdx: number, endIdx: number): number {
  let depth = 0;
  for (let i = openIdx; i < endIdx; i++) {
    depth += tokens[i].nesting;
    if (depth === 0) return i;
  }
  return endIdx - 1;
}

function renderMentionsInText(text: string, ctx: RenderCtx, keyPrefix: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  MENTION_RE.lastIndex = 0;
  while ((m = MENTION_RE.exec(text)) !== null) {
    if (m.index > last) {
      out.push(text.slice(last, m.index));
    }
    const full = m[0];
    const atPos = full.indexOf("@");
    const prefix = full.slice(0, atPos);
    const mentionToken = full.slice(atPos);
    const handleName = mentionToken.slice(1).toLowerCase();
    const active =
      handleName === "all" ||
      handleName === ctx.humanHandleLower ||
      ctx.resolvedMentions.has(handleName);
    if (prefix) out.push(prefix);
    if (active) {
      out.push(
        <span
          key={`${keyPrefix}-m-${m.index}`}
          className={
            handleName === ctx.humanHandleLower ? "mention-pill mention-human" : "mention-pill"
          }
        >
          {mentionToken}
        </span>
      );
    } else {
      out.push(mentionToken);
    }
    last = MENTION_RE.lastIndex;
  }
  if (last < text.length) {
    out.push(text.slice(last));
  }
  return out;
}

function renderInlineTokens(
  tokens: Token[],
  start: number,
  end: number,
  ctx: RenderCtx,
  keyPrefix: string
): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let i = start;
  while (i < end) {
    const t = tokens[i];
    const key = `${keyPrefix}-${i}`;

    if (t.type === "text") {
      if (ctx.inLink) {
        out.push(t.content);
      } else {
        out.push(...renderMentionsInText(t.content, ctx, key));
      }
      i += 1;
      continue;
    }

    if (t.type === "code_inline") {
      out.push(
        <code key={key} className="inline-code">
          {t.content}
        </code>
      );
      i += 1;
      continue;
    }

    if (t.type === "softbreak" || t.type === "hardbreak") {
      out.push(<br key={key} />);
      i += 1;
      continue;
    }

    if (t.type === "math_inline") {
      out.push(
        <span
          key={key}
          className="math-inline"
          title={t.content.trim()}
          dangerouslySetInnerHTML={{ __html: renderLatex(t.content, false) }}
        />
      );
      i += 1;
      continue;
    }

    if (t.type === "math_display_inline") {
      out.push(
        <span
          key={key}
          className="math-display"
          title={t.content.trim()}
          dangerouslySetInnerHTML={{ __html: renderLatex(t.content, true) }}
        />
      );
      i += 1;
      continue;
    }

    if (t.type === "image") {
      // Never auto-fetch arbitrary remote/local <img> inside text messages; render safe link or alt text.
      const alt = t.content || (t.children ? t.children.map((c) => c.content).join("") : "");
      const src = t.attrGet("src") || "";
      const safe = resolveSafeMessageHref(src, ctx.fileRefs);
      if (safe) {
        out.push(
          <a
            key={key}
            href={safe}
            target="_blank"
            rel="noopener noreferrer"
            className="msg-link"
          >
            [{alt || src}]
          </a>
        );
      } else if (alt) {
        out.push(alt);
      }
      i += 1;
      continue;
    }

    if (t.type === "strong_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(
        <strong key={key}>
          {renderInlineTokens(tokens, i + 1, close, ctx, `${key}-b`)}
        </strong>
      );
      i = close + 1;
      continue;
    }

    if (t.type === "em_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(
        <em key={key}>
          {renderInlineTokens(tokens, i + 1, close, ctx, `${key}-i`)}
        </em>
      );
      i = close + 1;
      continue;
    }

    if (t.type === "s_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(
        <s key={key}>
          {renderInlineTokens(tokens, i + 1, close, ctx, `${key}-s`)}
        </s>
      );
      i = close + 1;
      continue;
    }

    if (t.type === "link_open") {
      const close = findMatchingClose(tokens, i, end);
      const rawHref = t.attrGet("href") || "";
      const safeHref = resolveSafeMessageHref(rawHref, ctx.fileRefs);
      if (safeHref) {
        out.push(
          <a
            key={key}
            href={safeHref}
            target="_blank"
            rel="noopener noreferrer"
            className="msg-link"
          >
            {renderInlineTokens(tokens, i + 1, close, { ...ctx, inLink: true }, `${key}-a`)}
          </a>
        );
      } else {
        out.push(
          <React.Fragment key={key}>
            {renderInlineTokens(tokens, i + 1, close, ctx, `${key}-u`)}
          </React.Fragment>
        );
      }
      i = close + 1;
      continue;
    }

    if (t.content) {
      out.push(t.content);
    }
    i += 1;
  }
  return out;
}

/**
 * Split an inline token list into lines separated by top-level softbreak tokens.
 */
function splitInlineLines(children: Token[]): Token[][] {
  const lines: Token[][] = [[]];
  let depth = 0;
  for (const tok of children) {
    if (tok.type === "softbreak" && depth === 0) {
      lines.push([]);
      continue;
    }
    depth += tok.nesting;
    lines[lines.length - 1].push(tok);
  }
  return lines;
}

function matchSubAlphaLine(lineTokens: Token[]): { marker: string; rest: Token[] } | null {
  if (lineTokens.length === 0) return null;
  const first = lineTokens[0];
  if (first.type !== "text") return null;
  const m = first.content.match(SUB_ALPHA_RE);
  if (!m) return null;
  const remainder = first.content.slice(m[0].length);
  const rest = lineTokens.slice(1);
  if (remainder) {
    const cloned = Object.assign(Object.create(Object.getPrototypeOf(first)), first, {
      content: remainder,
    });
    return { marker: m[1], rest: [cloned, ...rest] };
  }
  return { marker: m[1], rest };
}

function joinInlineLines(lines: Token[][]): Token[] {
  const merged: Token[] = [];
  lines.forEach((line, idx) => {
    if (idx > 0) {
      merged.push({ type: "softbreak", nesting: 0, content: "" } as Token);
    }
    merged.push(...line);
  });
  return merged;
}

function extractTaskCheckbox(children: Token[]): { checked: boolean; rest: Token[] } | null {
  if (children.length === 0) return null;
  const first = children[0];
  if (first.type !== "text") return null;
  const m = first.content.match(TASK_PREFIX_RE);
  if (!m) return null;
  const checked = m[1].toLowerCase() === "x";
  const remainder = first.content.slice(m[0].length);
  const rest = children.slice(1);
  if (remainder) {
    const cloned = Object.assign(Object.create(Object.getPrototypeOf(first)), first, {
      content: remainder,
    });
    return { checked, rest: [cloned, ...rest] };
  }
  return { checked, rest };
}

function parseSafeTextAlign(styleAttr: string | null): React.CSSProperties | undefined {
  if (!styleAttr) return undefined;
  const m = styleAttr.match(/text-align\s*:\s*(left|center|right)/i);
  if (!m) return undefined;
  return { textAlign: m[1].toLowerCase() as "left" | "center" | "right" };
}

const CodeBlock: React.FC<{ lang: string; content: string }> = ({ lang, content }) => {
  const uiLang = useLanguage();
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      window.prompt(tr(uiLang, "复制代码：", "Copy code:"), content);
    }
  };

  return (
    <div className="code-block">
      <div className="code-block-head">
        <span className="code-lang">{lang || "code"}</span>
        <button
          type="button"
          className="code-copy-btn"
          onClick={() => void handleCopy()}
          title={tr(uiLang, "复制代码块", "Copy code block")}
        >
          {copied ? tr(uiLang, "✓ 已复制", "✓ Copied") : tr(uiLang, "复制", "Copy")}
        </button>
      </div>
      <pre className="code-pre">
        <code>{content}</code>
      </pre>
    </div>
  );
};

function renderBulletList(
  tokens: Token[],
  start: number,
  end: number,
  ctx: RenderCtx,
  keyPrefix: string
): React.ReactNode {
  const items: React.ReactNode[] = [];
  let i = start;
  let hasTask = false;

  while (i < end) {
    if (tokens[i].type !== "list_item_open") {
      i += 1;
      continue;
    }
    const close = findMatchingClose(tokens, i, end);
    const key = `${keyPrefix}-li-${i}`;

    // Check for GFM task list checkbox at the start of the first inline paragraph
    let taskInfo: { checked: boolean; rest: Token[] } | null = null;
    if (
      i + 2 < close &&
      tokens[i + 1].type === "paragraph_open" &&
      tokens[i + 2].type === "inline" &&
      tokens[i + 2].children
    ) {
      taskInfo = extractTaskCheckbox(tokens[i + 2].children!);
    }

    if (taskInfo) {
      hasTask = true;
      const paraClose = findMatchingClose(tokens, i + 1, close);
      const afterPara =
        paraClose + 1 < close
          ? renderBlockTokens(tokens, paraClose + 1, close, ctx, `${key}-sub`)
          : null;
      items.push(
        <li key={key} className={taskInfo.checked ? "msg-task-item is-done" : "msg-task-item"}>
          <input
            type="checkbox"
            className="msg-task-checkbox"
            checked={taskInfo.checked}
            readOnly
            disabled
            aria-label={taskInfo.checked ? "Completed" : "Incomplete"}
          />
          <span className="msg-task-body">
            {renderInlineTokens(taskInfo.rest, 0, taskInfo.rest.length, ctx, `${key}-t`)}
            {afterPara}
          </span>
        </li>
      );
    } else {
      items.push(
        <li key={key}>{renderBlockTokens(tokens, i + 1, close, ctx, `${key}-b`)}</li>
      );
    }
    i = close + 1;
  }

  return (
    <ul key={keyPrefix} className={hasTask ? "msg-list msg-ul has-task" : "msg-list msg-ul"}>
      {items}
    </ul>
  );
}

function renderOrderedList(
  openToken: Token,
  tokens: Token[],
  start: number,
  end: number,
  ctx: RenderCtx,
  keyPrefix: string
): React.ReactNode {
  const startAttr = openToken.attrGet("start");
  const startNum = startAttr ? parseInt(startAttr, 10) : 1;
  let hasSubAlpha = false;

  interface ParsedItem {
    key: string;
    value: number;
    leadLines: Token[][];
    subAlphas: Array<{ marker: string; rest: Token[]; key: string }>;
    tailStart: number;
    tailEnd: number;
    plainStart: number;
    plainEnd: number;
    hasSplit: boolean;
  }

  const parsedItems: ParsedItem[] = [];
  let i = start;
  let seqNum = Number.isFinite(startNum) ? startNum : 1;

  while (i < end) {
    if (tokens[i].type !== "list_item_open") {
      i += 1;
      continue;
    }
    const close = findMatchingClose(tokens, i, end);
    const key = `${keyPrefix}-oli-${i}`;
    let hasSplit = false;
    const leadLines: Token[][] = [];
    const subAlphas: Array<{ marker: string; rest: Token[]; key: string }> = [];
    let tailStart = close;
    const tailEnd = close;

    if (
      i + 2 < close &&
      tokens[i + 1].type === "paragraph_open" &&
      tokens[i + 2].type === "inline" &&
      tokens[i + 2].children
    ) {
      const paraClose = findMatchingClose(tokens, i + 1, close);
      const inlineLines = splitInlineLines(tokens[i + 2].children!);
      const anySub = inlineLines.some((ln, idx) => idx > 0 && matchSubAlphaLine(ln) !== null);
      if (anySub) {
        hasSplit = true;
        hasSubAlpha = true;
        tailStart = paraClose + 1;
        inlineLines.forEach((ln, lnIdx) => {
          const matched = lnIdx > 0 ? matchSubAlphaLine(ln) : null;
          if (matched) {
            subAlphas.push({ marker: matched.marker, rest: matched.rest, key: `${key}-sub-${lnIdx}` });
          } else {
            leadLines.push(ln);
          }
        });
      }
    }

    parsedItems.push({
      key,
      value: seqNum,
      leadLines,
      subAlphas,
      tailStart,
      tailEnd,
      plainStart: i + 1,
      plainEnd: close,
      hasSplit,
    });
    seqNum += 1;
    i = close + 1;
  }

  const rendered: React.ReactNode[] = [];
  for (const item of parsedItems) {
    if (item.hasSplit) {
      const leadMerged = joinInlineLines(item.leadLines);
      rendered.push(
        <li key={item.key} value={hasSubAlpha ? item.value : undefined}>
          {renderInlineTokens(leadMerged, 0, leadMerged.length, ctx, `${item.key}-lead`)}
          {item.tailStart < item.tailEnd
            ? renderBlockTokens(tokens, item.tailStart, item.tailEnd, ctx, `${item.key}-tail`)
            : null}
        </li>
      );
      for (const sub of item.subAlphas) {
        rendered.push(
          <li key={sub.key} className="msg-ol-sub">
            <span className="msg-ol-sub-marker">{sub.marker}</span>{" "}
            <span>{renderInlineTokens(sub.rest, 0, sub.rest.length, ctx, `${sub.key}-in`)}</span>
          </li>
        );
      }
    } else {
      rendered.push(
        <li key={item.key} value={hasSubAlpha ? item.value : undefined}>
          {renderBlockTokens(tokens, item.plainStart, item.plainEnd, ctx, `${item.key}-b`)}
        </li>
      );
    }
  }

  return (
    <ol
      key={keyPrefix}
      start={startAttr ? startNum : undefined}
      className={hasSubAlpha ? "msg-list msg-ol has-sub" : "msg-list msg-ol"}
    >
      {rendered}
    </ol>
  );
}

function renderParagraphWithSubAlpha(
  openToken: Token,
  tokens: Token[],
  paraStart: number,
  paraClose: number,
  ctx: RenderCtx,
  key: string
): React.ReactNode {
  if (
    !openToken.hidden &&
    paraStart + 1 === paraClose - 1 &&
    tokens[paraStart + 1].type === "inline" &&
    tokens[paraStart + 1].children
  ) {
    const lines = splitInlineLines(tokens[paraStart + 1].children!);
    if (lines.some((ln) => matchSubAlphaLine(ln) !== null)) {
      const blocks: React.ReactNode[] = [];
      let idx = 0;
      while (idx < lines.length) {
        const subMatch = matchSubAlphaLine(lines[idx]);
        if (subMatch) {
          const subItems: React.ReactNode[] = [];
          const grpStart = idx;
          while (idx < lines.length) {
            const m = matchSubAlphaLine(lines[idx]);
            if (!m) break;
            subItems.push(
              <li key={`${key}-sa-${idx}`} className="msg-ol-sub">
                <span className="msg-ol-sub-marker">{m.marker}</span>{" "}
                <span>{renderInlineTokens(m.rest, 0, m.rest.length, ctx, `${key}-sa-in-${idx}`)}</span>
              </li>
            );
            idx += 1;
          }
          blocks.push(
            <ol key={`${key}-sa-ol-${grpStart}`} className="msg-list msg-ol has-sub">
              {subItems}
            </ol>
          );
          continue;
        }
        const plainLines: Token[][] = [];
        const pStart = idx;
        while (idx < lines.length && !matchSubAlphaLine(lines[idx])) {
          plainLines.push(lines[idx]);
          idx += 1;
        }
        const merged = joinInlineLines(plainLines);
        blocks.push(
          <p key={`${key}-p-${pStart}`} className="msg-p">
            {renderInlineTokens(merged, 0, merged.length, ctx, `${key}-p-in-${pStart}`)}
          </p>
        );
      }
      return <React.Fragment key={key}>{blocks}</React.Fragment>;
    }
  }

  const inner = renderBlockTokens(tokens, paraStart + 1, paraClose, ctx, `${key}-in`);
  if (openToken.hidden) {
    return <React.Fragment key={key}>{inner}</React.Fragment>;
  }
  return (
    <p key={key} className="msg-p">
      {inner}
    </p>
  );
}

function renderBlockTokens(
  tokens: Token[],
  start: number,
  end: number,
  ctx: RenderCtx,
  keyPrefix: string
): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let i = start;

  while (i < end) {
    const t = tokens[i];
    const key = `${keyPrefix}-${i}`;

    if (t.type === "inline") {
      const kids = t.children ?? [];
      out.push(
        <React.Fragment key={key}>
          {renderInlineTokens(kids, 0, kids.length, ctx, `${key}-in`)}
        </React.Fragment>
      );
      i += 1;
      continue;
    }

    if (t.type === "paragraph_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(renderParagraphWithSubAlpha(t, tokens, i, close, ctx, key));
      i = close + 1;
      continue;
    }

    if (t.type === "heading_open") {
      const close = findMatchingClose(tokens, i, end);
      const tag = (["h1", "h2", "h3", "h4", "h5", "h6"].includes(t.tag) ? t.tag : "h4") as
        | "h1"
        | "h2"
        | "h3"
        | "h4"
        | "h5"
        | "h6";
      out.push(
        React.createElement(
          tag,
          { key, className: `msg-heading msg-${tag}` },
          renderBlockTokens(tokens, i + 1, close, ctx, `${key}-h`)
        )
      );
      i = close + 1;
      continue;
    }

    if (t.type === "blockquote_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(
        <blockquote key={key} className="msg-blockquote">
          {renderBlockTokens(tokens, i + 1, close, ctx, `${key}-bq`)}
        </blockquote>
      );
      i = close + 1;
      continue;
    }

    if (t.type === "bullet_list_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(renderBulletList(tokens, i + 1, close, ctx, key));
      i = close + 1;
      continue;
    }

    if (t.type === "ordered_list_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(renderOrderedList(t, tokens, i + 1, close, ctx, key));
      i = close + 1;
      continue;
    }

    if (t.type === "table_open") {
      const close = findMatchingClose(tokens, i, end);
      out.push(
        <div key={key} className="msg-table-wrap">
          <table className="msg-table">
            {renderBlockTokens(tokens, i + 1, close, ctx, `${key}-tbl`)}
          </table>
        </div>
      );
      i = close + 1;
      continue;
    }

    if (t.type === "thead_open" || t.type === "tbody_open" || t.type === "tr_open") {
      const close = findMatchingClose(tokens, i, end);
      const tag = t.type === "thead_open" ? "thead" : t.type === "tbody_open" ? "tbody" : "tr";
      out.push(
        React.createElement(
          tag,
          { key },
          renderBlockTokens(tokens, i + 1, close, ctx, `${key}-${tag}`)
        )
      );
      i = close + 1;
      continue;
    }

    if (t.type === "th_open" || t.type === "td_open") {
      const close = findMatchingClose(tokens, i, end);
      const tag = t.type === "th_open" ? "th" : "td";
      out.push(
        React.createElement(
          tag,
          { key, style: parseSafeTextAlign(t.attrGet("style")) },
          renderBlockTokens(tokens, i + 1, close, ctx, `${key}-${tag}`)
        )
      );
      i = close + 1;
      continue;
    }

    if (t.type === "fence" || t.type === "code_block") {
      const lang = t.type === "fence" ? (t.info || "").trim().split(/\s+/)[0] || "" : "";
      const content = t.content.endsWith("\n") ? t.content.slice(0, -1) : t.content;
      out.push(<CodeBlock key={key} lang={lang} content={content} />);
      i += 1;
      continue;
    }

    if (t.type === "math_block") {
      out.push(
        <div
          key={key}
          className="math-display"
          title={t.content.trim()}
          dangerouslySetInnerHTML={{ __html: renderLatex(t.content, true) }}
        />
      );
      i += 1;
      continue;
    }

    if (t.type === "hr") {
      out.push(<hr key={key} className="msg-hr" />);
      i += 1;
      continue;
    }

    if (t.content) {
      out.push(
        <p key={key} className="msg-p">
          {t.content}
        </p>
      );
    }
    i += 1;
  }

  return out;
}

export interface MessageMarkdownProps {
  text: string;
  resolvedMentions: Set<string>;
  humanHandleLower: string;
  fileRefs?: FileRef[];
}

export const MessageMarkdown: React.FC<MessageMarkdownProps> = React.memo(
  ({ text, resolvedMentions, humanHandleLower, fileRefs = [] }) => {
    const tokens = useMemo(() => parseChatMarkdown(text), [text]);
    const ctx: RenderCtx = {
      resolvedMentions,
      humanHandleLower,
      fileRefs,
      inLink: false,
    };
    return <>{renderBlockTokens(tokens, 0, tokens.length, ctx, "md")}</>;
  }
);
