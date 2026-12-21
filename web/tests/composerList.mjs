import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
const {
  applyListBackspace,
  applyListTab,
  applySmartNewline,
  indexToLetters,
} = await server.ssrLoadModule("/src/composerList.ts");
await server.close();

function withCursor(textWithPipe) {
  const pos = textWithPipe.indexOf("|");
  assert.notEqual(pos, -1, "Test helper requires '|' cursor marker");
  return {
    text: textWithPipe.slice(0, pos) + textWithPipe.slice(pos + 1),
    pos,
  };
}

function formatWithCursor(res) {
  assert.ok(res, "Expected non-null ComposerEditResult");
  return res.text.slice(0, res.cursor) + "|" + res.text.slice(res.cursor);
}

test("indexToLetters handles a..z and multi-letter overflow cleanly", () => {
  assert.equal(indexToLetters(1), "a");
  assert.equal(indexToLetters(2), "b");
  assert.equal(indexToLetters(26), "z");
  assert.equal(indexToLetters(27), "aa");
});

test("inserting a line between 1. and 2. gives 2. and renumbers old 2. to 3.", () => {
  const { text, pos } = withCursor("1. first|\n2. second");
  const res = applySmartNewline(text, pos, pos);
  assert.equal(formatWithCursor(res), "1. first\n2. |\n3. second");
});

test("splitting text inside a numbered line moves trailing text to 2. and shifts later items", () => {
  const { text, pos } = withCursor("1. hello| world\n2. second");
  const res = applySmartNewline(text, pos, pos);
  assert.equal(formatWithCursor(res), "1. hello\n2. |world\n3. second");
});

test("Tab demotes a numbered line to 2.a. sub-item and renumbers following items", () => {
  const { text, pos } = withCursor("1. first\n2. second\n3. sub|\n4. fourth");
  const res = applyListTab(text, pos, pos, false);
  assert.equal(formatWithCursor(res), "1. first\n2. second\n  2.a. sub|\n3. fourth");

  // Adding another sub-item via Shift+Enter increments to 2.b.
  const r2 = applySmartNewline(res.text, res.cursor, res.cursor);
  assert.equal(formatWithCursor(r2), "1. first\n2. second\n  2.a. sub\n  2.b. |\n3. fourth");

  // Inserting between 2.a. and 2.b. renumbers old 2.b. to 2.c.
  const withTwoSubs = withCursor("1. first\n2. second\n  2.a. sub1|\n  2.b. sub2\n3. fourth");
  const r3 = applySmartNewline(withTwoSubs.text, withTwoSubs.pos, withTwoSubs.pos);
  assert.equal(
    formatWithCursor(r3),
    "1. first\n2. second\n  2.a. sub1\n  2.b. |\n  2.c. sub2\n3. fourth"
  );
});

test("Shift+Tab promotes 2.a. back to 3., and a second Shift+Tab cancels the bullet", () => {
  const { text, pos } = withCursor("1. first\n2. second\n  2.a. detail|\n  2.b. more\n3. next");
  // First Shift+Tab: 2.a. -> 3., remaining 2.b. re-parents to 3.a., old 3. -> 4.
  const r1 = applyListTab(text, pos, pos, true);
  assert.equal(
    formatWithCursor(r1),
    "1. first\n2. second\n3. detail|\n  3.a. more\n4. next"
  );

  // Second Shift+Tab on 3. detail: cancels bullet to plain text and renumbers continuing tail
  const single = withCursor("1. first\n2. second\n3. detail|\n4. next");
  const r2 = applyListTab(single.text, single.pos, single.pos, true);
  assert.equal(formatWithCursor(r2), "1. first\n2. second\ndetail|\n3. next");
});

test("Tab on first item 1. keeps valid numbering and Shift+Enter on empty sub-item promotes cleanly", () => {
  const first = withCursor("1. first|\n2. second");
  const rTab = applyListTab(first.text, first.pos, first.pos, false);
  assert.equal(formatWithCursor(rTab), "1. first|\n2. second");

  // Empty sub-item + newline -> promotes to top-level 3.
  const emptySub = withCursor("1. first\n2. second\n  2.a. |\n3. next");
  const rEnter = applySmartNewline(emptySub.text, emptySub.pos, emptySub.pos);
  assert.equal(formatWithCursor(rEnter), "1. first\n2. second\n3. |\n4. next");

  // Empty top-level + newline -> exits list and renumbers following
  const emptyTop = withCursor("1. first\n2. |\n3. next");
  const rExit = applySmartNewline(emptyTop.text, emptyTop.pos, emptyTop.pos);
  assert.equal(formatWithCursor(rExit), "1. first\n|\n2. next");
});

test("Backspace at end of empty numbered marker cancels marker and renumbers below", () => {
  const empty = withCursor("1. first\n2. |\n3. third");
  const r1 = applyListBackspace(empty.text, empty.pos, empty.pos);
  assert.equal(formatWithCursor(r1), "1. first\n|\n2. third");

  // Backspace on non-empty line returns null so normal text editing runs
  const nonEmpty = withCursor("1. first\n2. x|");
  assert.equal(applyListBackspace(nonEmpty.text, nonEmpty.pos, nonEmpty.pos), null);
});

test("unordered bullets support Tab indent, Shift+Tab outdent, and Shift+Tab cancel", () => {
  const b0 = withCursor("- alpha|");
  const b1 = applyListTab(b0.text, b0.pos, b0.pos, false);
  assert.equal(formatWithCursor(b1), "  - alpha|");
  const b2 = applyListTab(b1.text, b1.cursor, b1.cursor, true);
  assert.equal(formatWithCursor(b2), "- alpha|");
  const b3 = applyListTab(b2.text, b2.cursor, b2.cursor, true);
  assert.equal(formatWithCursor(b3), "alpha|");
});

test("separate lists split by a prose heading do not collide on renumber", () => {
  const doc = withCursor("Part A\n1. a|\n2. b\nPart B\n1. c\n2. d");
  const res = applySmartNewline(doc.text, doc.pos, doc.pos);
  assert.equal(formatWithCursor(res), "Part A\n1. a\n2. |\n3. b\nPart B\n1. c\n2. d");
});
