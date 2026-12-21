/**
 * Smart outline / bullet list maintenance for the Crosstalk message composer.
 *
 * Supports:
 * - Top-level numbered items (`1. `, `2) `) with automatic renumbering on insert, promote, demote, or delete
 * - Sub-level lettered items (`  2.a. `, `  2.b. `) via Tab on a numbered line
 * - Two-step Shift+Tab: `  2.a. foo` -> `3. foo` -> `foo` (cancel bullet)
 * - Unordered bullet lists (`- `, `* `, `• `) with Tab indent / Shift+Tab outdent -> cancel bullet
 */

export interface ComposerEditResult {
  text: string;
  cursor: number;
}

type ParsedLine =
  | {
      kind: "sub-alpha";
      indent: string;
      parentNum: number;
      letters: string;
      punct: string;
      space: string;
      prefixLen: number;
      body: string;
    }
  | {
      kind: "top-num";
      indent: string;
      num: number;
      punct: string;
      space: string;
      prefixLen: number;
      body: string;
    }
  | {
      kind: "bullet";
      indent: string;
      bullet: string;
      space: string;
      prefixLen: number;
      body: string;
    }
  | {
      kind: "plain";
      raw: string;
    };

const SUB_ALPHA_RE = /^([ \t]*)(\d+)\.([a-z]+)([.)])([ \t]+)(.*)$/;
const TOP_NUM_RE = /^([ \t]*)(\d+)([.)])([ \t]+)(.*)$/;
const BULLET_RE = /^([ \t]*)([-*•])([ \t]+)(.*)$/;

export function indexToLetters(index: number): string {
  let n = Math.max(1, Math.floor(index));
  let out = "";
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(97 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

function parseLine(line: string): ParsedLine {
  const subM = line.match(SUB_ALPHA_RE);
  if (subM) {
    const [, indent, parentStr, letters, punct, space, body] = subM;
    return {
      kind: "sub-alpha",
      indent,
      parentNum: parseInt(parentStr, 10),
      letters,
      punct,
      space,
      prefixLen: indent.length + parentStr.length + 1 + letters.length + punct.length + space.length,
      body,
    };
  }
  const numM = line.match(TOP_NUM_RE);
  if (numM) {
    const [, indent, numStr, punct, space, body] = numM;
    return {
      kind: "top-num",
      indent,
      num: parseInt(numStr, 10),
      punct,
      space,
      prefixLen: indent.length + numStr.length + punct.length + space.length,
      body,
    };
  }
  const bulM = line.match(BULLET_RE);
  if (bulM) {
    const [, indent, bullet, space, body] = bulM;
    return {
      kind: "bullet",
      indent,
      bullet,
      space,
      prefixLen: indent.length + bullet.length + space.length,
      body,
    };
  }
  return { kind: "plain", raw: line };
}

function isOutlineKind(p: ParsedLine): p is Extract<ParsedLine, { kind: "top-num" | "sub-alpha" }> {
  return p.kind === "top-num" || p.kind === "sub-alpha";
}

function offsetToLineCol(lines: string[], offset: number): { line: number; col: number } {
  let pos = 0;
  for (let i = 0; i < lines.length; i++) {
    const end = pos + lines[i].length;
    if (offset <= end || i === lines.length - 1) {
      return { line: i, col: Math.max(0, Math.min(lines[i].length, offset - pos)) };
    }
    pos = end + 1;
  }
  return { line: 0, col: 0 };
}

function lineColToOffset(lines: string[], line: number, col: number): number {
  let pos = 0;
  for (let i = 0; i < line; i++) {
    pos += lines[i].length + 1;
  }
  return pos + Math.max(0, Math.min(lines[line].length, col));
}

function findOutlineBlock(
  lines: string[],
  anchorIdx: number,
  bridgeLineIdx?: number
): { start: number; end: number; baseIndent: string; startNum: number } {
  let start = anchorIdx;
  while (start > 0) {
    const prevIdx = start - 1;
    if (prevIdx === bridgeLineIdx) {
      if (prevIdx > 0 && isOutlineKind(parseLine(lines[prevIdx - 1]))) {
        start = prevIdx;
        continue;
      }
      break;
    }
    if (isOutlineKind(parseLine(lines[prevIdx]))) {
      start = prevIdx;
    } else {
      break;
    }
  }

  let end = anchorIdx;
  while (end < lines.length - 1) {
    const nextIdx = end + 1;
    if (nextIdx === bridgeLineIdx) {
      if (nextIdx < lines.length - 1 && isOutlineKind(parseLine(lines[nextIdx + 1]))) {
        end = nextIdx;
        continue;
      }
      break;
    }
    if (isOutlineKind(parseLine(lines[nextIdx]))) {
      end = nextIdx;
    } else {
      break;
    }
  }

  let baseIndent = "";
  let startNum = 1;
  for (let i = start; i <= end; i++) {
    if (i === bridgeLineIdx) continue;
    const p = parseLine(lines[i]);
    if (p.kind === "top-num") {
      baseIndent = p.indent;
      startNum = Math.max(1, p.num);
      break;
    }
  }
  return { start, end, baseIndent, startNum };
}

function renumberOutlineLines(
  lines: string[],
  start: number,
  end: number,
  baseIndent: string,
  startNum: number,
  cursorLine: number,
  cursorCol: number,
  skipLineIdx?: number
): { lines: string[]; cursorCol: number } {
  const nextLines = [...lines];
  let nextCol = cursorCol;
  let topNum = startNum - 1;
  let subIdx = 0;
  const subIndent = `${baseIndent}  `;

  for (let i = start; i <= end; i++) {
    if (i === skipLineIdx) continue;
    const parsed = parseLine(nextLines[i]);
    if (parsed.kind === "top-num") {
      topNum += 1;
      subIdx = 0;
      const newPrefix = `${baseIndent}${topNum}${parsed.punct}${parsed.space}`;
      const newLine = newPrefix + parsed.body;
      if (i === cursorLine) {
        if (nextCol >= parsed.prefixLen) {
          nextCol += newPrefix.length - parsed.prefixLen;
        } else {
          nextCol = newPrefix.length;
        }
      }
      nextLines[i] = newLine;
    } else if (parsed.kind === "sub-alpha") {
      if (topNum < startNum) {
        // No parent top-level item above (e.g. item 1 was removed): promote cleanly to top-level
        topNum = startNum;
        subIdx = 0;
        const newPrefix = `${baseIndent}${topNum}.${parsed.space}`;
        const newLine = newPrefix + parsed.body;
        if (i === cursorLine) {
          if (nextCol >= parsed.prefixLen) {
            nextCol += newPrefix.length - parsed.prefixLen;
          } else {
            nextCol = newPrefix.length;
          }
        }
        nextLines[i] = newLine;
      } else {
        subIdx += 1;
        const newPrefix = `${subIndent}${topNum}.${indexToLetters(subIdx)}.${parsed.space}`;
        const newLine = newPrefix + parsed.body;
        if (i === cursorLine) {
          if (nextCol >= parsed.prefixLen) {
            nextCol += newPrefix.length - parsed.prefixLen;
          } else {
            nextCol = newPrefix.length;
          }
        }
        nextLines[i] = newLine;
      }
    }
  }

  return { lines: nextLines, cursorCol: nextCol };
}

/**
 * Handle Shift+Enter (desktop) or Enter (touch) inside a list line:
 * - Continues top-level numbered lists (`1. ` -> `2. `) and auto-renumbers following items (`2.` -> `3.`)
 * - Continues sub-level outline items (`  2.a. ` -> `  2.b. `) and auto-renumbers following sub-items
 * - Pressing newline on an empty sub-item promotes it to the next top-level number (`3. `)
 * - Pressing newline on an empty top-level or bullet item exits the list and renumbers following items
 */
export function applySmartNewline(
  text: string,
  selectionStart: number,
  selectionEnd: number
): ComposerEditResult | null {
  if (selectionStart !== selectionEnd) return null;
  const lines = text.split("\n");
  const { line: curIdx, col: curCol } = offsetToLineCol(lines, selectionStart);
  const current = lines[curIdx];
  const parsed = parseLine(current);

  if (parsed.kind === "plain") return null;
  if (curCol < parsed.prefixLen) return null;

  if (parsed.kind === "bullet") {
    if (parsed.body.trim() === "" && curCol === current.length) {
      const nextLines = [...lines];
      nextLines[curIdx] = "";
      return {
        text: nextLines.join("\n"),
        cursor: lineColToOffset(nextLines, curIdx, 0),
      };
    }
    const before = current.slice(0, curCol);
    const after = current.slice(curCol).replace(/^[ \t]+/, "");
    const newPrefix = `${parsed.indent}${parsed.bullet}${parsed.space}`;
    const nextLines = [
      ...lines.slice(0, curIdx),
      before,
      newPrefix + after,
      ...lines.slice(curIdx + 1),
    ];
    return {
      text: nextLines.join("\n"),
      cursor: lineColToOffset(nextLines, curIdx + 1, newPrefix.length),
    };
  }

  // Outline item (`top-num` or `sub-alpha`)
  const blockBefore = findOutlineBlock(lines, curIdx);

  if (parsed.body.trim() === "" && curCol === current.length) {
    if (parsed.kind === "sub-alpha") {
      // Empty sub-item -> promote to next top-level item on the same line
      const nextLines = [...lines];
      const tempPrefix = `${blockBefore.baseIndent}${parsed.parentNum + 1}.${parsed.space}`;
      nextLines[curIdx] = tempPrefix;
      const ren = renumberOutlineLines(
        nextLines,
        blockBefore.start,
        blockBefore.end,
        blockBefore.baseIndent,
        blockBefore.startNum,
        curIdx,
        tempPrefix.length
      );
      return {
        text: ren.lines.join("\n"),
        cursor: lineColToOffset(ren.lines, curIdx, ren.cursorCol),
      };
    }

    // Empty top-level numbered item -> exit list and renumber any continuing items below
    const nextLines = [...lines];
    nextLines[curIdx] = "";
    const ren = renumberOutlineLines(
      nextLines,
      blockBefore.start,
      blockBefore.end,
      blockBefore.baseIndent,
      blockBefore.startNum,
      curIdx,
      0,
      curIdx
    );
    return {
      text: ren.lines.join("\n"),
      cursor: lineColToOffset(ren.lines, curIdx, 0),
    };
  }

  // Non-empty outline line -> split at cursor and insert next sibling item, then renumber entire block
  const before = current.slice(0, curCol);
  const after = current.slice(curCol).replace(/^[ \t]+/, "");
  const insertedPrefix =
    parsed.kind === "sub-alpha"
      ? `${parsed.indent}${parsed.parentNum}.${parsed.letters}.${parsed.space}`
      : `${parsed.indent}${parsed.num + 1}${parsed.punct}${parsed.space}`;
  const nextLines = [
    ...lines.slice(0, curIdx),
    before,
    insertedPrefix + after,
    ...lines.slice(curIdx + 1),
  ];
  const ren = renumberOutlineLines(
    nextLines,
    blockBefore.start,
    blockBefore.end + 1,
    blockBefore.baseIndent,
    blockBefore.startNum,
    curIdx + 1,
    insertedPrefix.length
  );
  return {
    text: ren.lines.join("\n"),
    cursor: lineColToOffset(ren.lines, curIdx + 1, ren.cursorCol),
  };
}

/**
 * Handle Tab / Shift+Tab on an existing bullet/numbered line:
 * - Tab on top-level numbered item (`3. foo` after `2. bar`) -> `  2.a. foo` + renumbers below (`4.` -> `3.`)
 * - Shift+Tab on sub-item (`  2.a. foo`) -> `3. foo` + renumbers below
 * - Shift+Tab on top-level numbered item (`3. foo`) -> cancels bullet (`foo`) + renumbers continuing tail below
 * - Tab / Shift+Tab on unordered bullet (`- foo`) -> indent / outdent / cancel bullet
 */
export function applyListTab(
  text: string,
  selectionStart: number,
  selectionEnd: number,
  shiftKey: boolean
): ComposerEditResult | null {
  if (selectionStart !== selectionEnd) return null;
  const lines = text.split("\n");
  const { line: curIdx, col: curCol } = offsetToLineCol(lines, selectionStart);
  const current = lines[curIdx];
  const parsed = parseLine(current);

  if (parsed.kind === "plain") return null;

  if (parsed.kind === "bullet") {
    const nextLines = [...lines];
    if (!shiftKey) {
      nextLines[curIdx] = "  " + current;
      return {
        text: nextLines.join("\n"),
        cursor: lineColToOffset(nextLines, curIdx, curCol + 2),
      };
    }
    if (current.startsWith("  ")) {
      nextLines[curIdx] = current.slice(2);
      return {
        text: nextLines.join("\n"),
        cursor: lineColToOffset(nextLines, curIdx, Math.max(0, curCol - 2)),
      };
    }
    if (current.startsWith("\t")) {
      nextLines[curIdx] = current.slice(1);
      return {
        text: nextLines.join("\n"),
        cursor: lineColToOffset(nextLines, curIdx, Math.max(0, curCol - 1)),
      };
    }
    // Top-level bullet -> cancel bullet
    nextLines[curIdx] = parsed.body;
    const nextCol = Math.max(0, curCol - parsed.prefixLen);
    return {
      text: nextLines.join("\n"),
      cursor: lineColToOffset(nextLines, curIdx, nextCol),
    };
  }

  const block = findOutlineBlock(lines, curIdx);

  if (!shiftKey) {
    // Tab: demote top-level numbered item into sub-item (`2.a.`) under preceding numbered item
    if (parsed.kind === "sub-alpha") {
      // Already at sub-level: consume Tab cleanly without losing focus
      return { text, cursor: selectionStart };
    }
    // Need a preceding outline item to be the parent
    const hasParent = curIdx > block.start;
    if (!hasParent) {
      return { text, cursor: selectionStart };
    }
    const nextLines = [...lines];
    const tempPrefix = `${block.baseIndent}  1.a.${parsed.space}`;
    nextLines[curIdx] = tempPrefix + parsed.body;
    const adjustedCol =
      curCol >= parsed.prefixLen ? curCol + (tempPrefix.length - parsed.prefixLen) : tempPrefix.length;
    const ren = renumberOutlineLines(
      nextLines,
      block.start,
      block.end,
      block.baseIndent,
      block.startNum,
      curIdx,
      adjustedCol
    );
    return {
      text: ren.lines.join("\n"),
      cursor: lineColToOffset(ren.lines, curIdx, ren.cursorCol),
    };
  }

  // Shift+Tab
  if (parsed.kind === "sub-alpha") {
    // Promote `  2.a. foo` -> top-level `3. foo`
    const nextLines = [...lines];
    const tempPrefix = `${block.baseIndent}${parsed.parentNum + 1}.${parsed.space}`;
    nextLines[curIdx] = tempPrefix + parsed.body;
    const adjustedCol =
      curCol >= parsed.prefixLen ? curCol + (tempPrefix.length - parsed.prefixLen) : tempPrefix.length;
    const ren = renumberOutlineLines(
      nextLines,
      block.start,
      block.end,
      block.baseIndent,
      block.startNum,
      curIdx,
      adjustedCol
    );
    return {
      text: ren.lines.join("\n"),
      cursor: lineColToOffset(ren.lines, curIdx, ren.cursorCol),
    };
  }

  // Shift+Tab on top-level numbered item (`3. foo`) -> cancel bullet (`foo`) & renumber continuing tail
  const nextLines = [...lines];
  nextLines[curIdx] = parsed.body;
  const nextCol = Math.max(0, curCol - parsed.prefixLen);
  const ren = renumberOutlineLines(
    nextLines,
    block.start,
    block.end,
    block.baseIndent,
    block.startNum,
    curIdx,
    nextCol,
    curIdx
  );
  return {
    text: ren.lines.join("\n"),
    cursor: lineColToOffset(ren.lines, curIdx, nextCol),
  };
}

/**
 * Handle Backspace right at the end of an empty list marker (`2. |`, `  2.a. |`, `- |`):
 * removes the marker and cleanly renumbers remaining numbered items in the block.
 */
export function applyListBackspace(
  text: string,
  selectionStart: number,
  selectionEnd: number
): ComposerEditResult | null {
  if (selectionStart !== selectionEnd) return null;
  const lines = text.split("\n");
  const { line: curIdx, col: curCol } = offsetToLineCol(lines, selectionStart);
  const current = lines[curIdx];
  const parsed = parseLine(current);

  if (parsed.kind === "plain") return null;
  if (parsed.body !== "" || curCol !== parsed.prefixLen) return null;

  if (parsed.kind === "bullet") {
    const nextLines = [...lines];
    nextLines[curIdx] = "";
    return {
      text: nextLines.join("\n"),
      cursor: lineColToOffset(nextLines, curIdx, 0),
    };
  }

  const block = findOutlineBlock(lines, curIdx);
  const nextLines = [...lines];
  nextLines[curIdx] = "";
  const ren = renumberOutlineLines(
    nextLines,
    block.start,
    block.end,
    block.baseIndent,
    block.startNum,
    curIdx,
    0,
    curIdx
  );
  return {
    text: ren.lines.join("\n"),
    cursor: lineColToOffset(ren.lines, curIdx, 0),
  };
}
