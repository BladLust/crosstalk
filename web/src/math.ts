import katex from "katex";

export type BlockSegment =
  | { type: "code"; lang: string; content: string }
  | { type: "display-math"; expr: string }
  | { type: "text"; content: string };

export type InlineMathSegment =
  | { type: "text"; content: string }
  | { type: "inline-math"; expr: string };

export function renderLatex(expr: string, displayMode: boolean): string {
  return katex.renderToString(expr.trim(), {
    displayMode,
    throwOnError: false,
    strict: false,
    trust: false,
    output: "htmlAndMathml",
  });
}

/**
 * Split message body into fenced code blocks, display math blocks ($$...$$ or \[...\]),
 * and remaining text blocks. Fenced code blocks always take highest priority.
 */
export function splitBlocks(input: string): BlockSegment[] {
  const out: BlockSegment[] = [];
  const codeSplit = input.split(/(```[\s\S]*?```)/g);

  for (const chunk of codeSplit) {
    if (!chunk) continue;
    if (chunk.startsWith("```") && chunk.endsWith("```") && chunk.length >= 6) {
      const inner = chunk.slice(3, -3);
      const firstNl = inner.indexOf("\n");
      const lang = firstNl >= 0 ? inner.slice(0, firstNl).trim() : "";
      const code = firstNl >= 0 ? inner.slice(firstNl + 1) : inner;
      out.push({ type: "code", lang, content: code });
      continue;
    }

    // Scan chunk for display math: $$...$$ or \[...\] (ignoring escaped \$$ or \\\[)
    let i = 0;
    let buf = "";
    const flushText = () => {
      if (buf) {
        out.push({ type: "text", content: buf });
        buf = "";
      }
    };

    while (i < chunk.length) {
      // Skip inline code spans intact so `$$x$$` inside backticks is never treated as display math
      if (chunk[i] === "`") {
        const endTick = chunk.indexOf("`", i + 1);
        const nextNl = chunk.indexOf("\n", i + 1);
        if (endTick !== -1 && (nextNl === -1 || endTick < nextNl)) {
          buf += chunk.slice(i, endTick + 1);
          i = endTick + 1;
          continue;
        }
      }

      const prevChar = i > 0 ? chunk[i - 1] : "";
      // Check $$...$$
      if (chunk[i] === "$" && chunk[i + 1] === "$" && prevChar !== "\\") {
        const closeIdx = findClosingDisplayDollar(chunk, i + 2);
        if (closeIdx !== -1) {
          const expr = chunk.slice(i + 2, closeIdx);
          if (expr.trim()) {
            flushText();
            out.push({ type: "display-math", expr });
            i = closeIdx + 2;
            continue;
          }
        }
      }

      // Check \[...\]
      if (chunk[i] === "\\" && chunk[i + 1] === "[" && prevChar !== "\\") {
        const closeIdx = findClosingBracketMath(chunk, i + 2);
        if (closeIdx !== -1) {
          const expr = chunk.slice(i + 2, closeIdx);
          if (expr.trim()) {
            flushText();
            out.push({ type: "display-math", expr });
            i = closeIdx + 2;
            continue;
          }
        }
      }

      buf += chunk[i];
      i += 1;
    }
    flushText();
  }

  return out;
}

function findClosingDisplayDollar(text: string, start: number): number {
  let i = start;
  while (i < text.length - 1) {
    if (text[i] === "\\" && i + 1 < text.length) {
      i += 2;
      continue;
    }
    if (text[i] === "$" && text[i + 1] === "$") {
      return i;
    }
    i += 1;
  }
  return -1;
}

function findClosingBracketMath(text: string, start: number): number {
  let i = start;
  while (i < text.length - 1) {
    if (text[i] === "\\" && text[i + 1] === "]") {
      // Ensure the backslash itself isn't escaped
      let bs = 0;
      let k = i - 1;
      while (k >= start && text[k] === "\\") {
        bs += 1;
        k -= 1;
      }
      if (bs % 2 === 0) return i;
    }
    i += 1;
  }
  return -1;
}

/**
 * Split a non-code inline text span into plain text and inline LaTeX ($...$ or \(...\)).
 * Protects shell variables ($HOME, $CODEX_THREAD_ID), prices ($100 and $200, $5-$10), and escaped \$.
 */
export function splitInlineMath(text: string): InlineMathSegment[] {
  const out: InlineMathSegment[] = [];
  let buf = "";
  let i = 0;

  const flush = () => {
    if (buf) {
      out.push({ type: "text", content: buf });
      buf = "";
    }
  };

  while (i < text.length) {
    // Escaped literal \$
    if (text[i] === "\\" && text[i + 1] === "$") {
      buf += "$";
      i += 2;
      continue;
    }

    // \( ... \) inline math
    if (text[i] === "\\" && text[i + 1] === "(" && (i === 0 || text[i - 1] !== "\\")) {
      const closeIdx = findClosingParenMath(text, i + 2);
      if (closeIdx !== -1) {
        const expr = text.slice(i + 2, closeIdx);
        if (expr.trim()) {
          flush();
          out.push({ type: "inline-math", expr });
          i = closeIdx + 2;
          continue;
        }
      }
    }

    // $ ... $ inline math (single-line)
    if (text[i] === "$" && text[i + 1] !== "$") {
      const prev = i > 0 ? text[i - 1] : "";
      const next = text[i + 1] || "";
      const validOpen =
        next !== "" &&
        !/[\s$]/.test(next) &&
        !/[A-Za-z0-9\\]/.test(prev);

      if (validOpen) {
        const closeIdx = findClosingInlineDollar(text, i + 1);
        if (closeIdx !== -1) {
          const expr = text.slice(i + 1, closeIdx);
          const after = text[closeIdx + 1] || "";
          // Reject currency ranges like $5-$10 (closing $ followed immediately by digit)
          if (expr.trim() && !/[0-9]/.test(after)) {
            flush();
            out.push({ type: "inline-math", expr });
            i = closeIdx + 1;
            continue;
          }
        }
      }
    }

    buf += text[i];
    i += 1;
  }

  flush();
  return out;
}

function findClosingParenMath(text: string, start: number): number {
  let i = start;
  while (i < text.length - 1) {
    if (text[i] === "\n") return -1;
    if (text[i] === "\\" && text[i + 1] === ")") {
      return i;
    }
    i += 1;
  }
  return -1;
}

function findClosingInlineDollar(text: string, start: number): number {
  let i = start;
  while (i < text.length) {
    if (text[i] === "\n") return -1;
    if (text[i] === "\\" && i + 1 < text.length) {
      i += 2;
      continue;
    }
    if (text[i] === "$") {
      const prev = i > start ? text[i - 1] : "";
      if (prev && !/\s/.test(prev) && text[i + 1] !== "$") {
        return i;
      }
      return -1;
    }
    i += 1;
  }
  return -1;
}
