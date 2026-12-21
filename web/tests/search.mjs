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
  buildCalendarMonthGrid,
  formatMonthTitle,
  parseIsoDate,
  shiftYearMonth,
  splitHighlightSegments,
} = await server.ssrLoadModule("/src/searchHelpers.ts");
const { SearchDrawer } = await server.ssrLoadModule("/src/components/SearchDrawer.tsx");
const { I18nProvider } = await server.ssrLoadModule("/src/i18n.ts");
const { pickNextHumanJumpTarget } = await server.ssrLoadModule("/src/roomState.ts");
await server.close();

test("calendar grid builds exact Sun..Sat rows across year and leap-year boundaries", () => {
  // Dec 2026 starts on Tuesday (dow=2), 31 days -> 2 leading + 31 + 2 trailing = 35 cells
  const dec = buildCalendarMonthGrid(2026, 11);
  assert.equal(dec.length, 35);
  assert.deepEqual(dec[0], { dateStr: "2026-11-29", day: 29, inMonth: false });
  assert.deepEqual(dec[2], { dateStr: "2026-12-01", day: 1, inMonth: true });
  assert.deepEqual(dec[32], { dateStr: "2026-12-31", day: 31, inMonth: true });
  assert.deepEqual(dec[34], { dateStr: "2027-01-02", day: 2, inMonth: false });

  // Feb 2024 leap year has 29 days
  const febLeap = buildCalendarMonthGrid(2024, 1);
  assert.ok(febLeap.some((c) => c.dateStr === "2024-02-29" && c.inMonth));

  assert.deepEqual(shiftYearMonth(2026, 0, -1), { year: 2025, monthIndex: 11 });
  assert.deepEqual(shiftYearMonth(2026, 11, 1), { year: 2027, monthIndex: 0 });
  assert.deepEqual(parseIsoDate("2026-12-21"), { year: 2026, monthIndex: 11, day: 21 });
  assert.equal(parseIsoDate("not-a-date"), null);
  assert.equal(formatMonthTitle(2026, 11, "zh"), "2026 年 12 月");
  assert.equal(formatMonthTitle(2026, 11, "en"), "December 2026");
});

test("splitHighlightSegments highlights multiple terms case-insensitively and safely escapes regex chars", () => {
  const segs = splitHighlightSegments("Quota (5h) & weekly ring check", ["weekly", "(5h)"]);
  assert.deepEqual(segs, [
    { text: "Quota ", match: false },
    { text: "(5h)", match: true },
    { text: " & ", match: false },
    { text: "weekly", match: true },
    { text: " ring check", match: false },
  ]);
  assert.deepEqual(splitHighlightSegments("plain text", []), [{ text: "plain text", match: false }]);
});

test("SearchDrawer renders Chat, Files, and Date tabs in both Chinese and English", () => {
  const noop = () => {};

  const closedHtml = renderToStaticMarkup(
    React.createElement(SearchDrawer, {
      open: false,
      room: "General",
      humanName: "Alice",
      refreshSignal: 0,
      onClose: noop,
      onJumpToMessage: noop,
    })
  );
  assert.equal(closedHtml, "");

  const chatHtml = renderToStaticMarkup(
    React.createElement(SearchDrawer, {
      open: true,
      initialTab: "chat",
      room: "General",
      humanName: "Alice",
      refreshSignal: 0,
      onClose: noop,
      onJumpToMessage: noop,
    })
  );
  assert.match(chatHtml, /role="dialog"/);
  assert.match(chatHtml, /role="tablist"/);
  assert.match(chatHtml, />聊天</);
  assert.match(chatHtml, />文件</);
  assert.match(chatHtml, />日期</);
  assert.match(chatHtml, /#General 搜索/);

  const fileHtml = renderToStaticMarkup(
    React.createElement(SearchDrawer, {
      open: true,
      initialTab: "file",
      room: "General",
      humanName: "Alice",
      refreshSignal: 0,
      onClose: noop,
      onJumpToMessage: noop,
    })
  );
  assert.match(fileHtml, /仅看 @Alice/);
  assert.match(fileHtml, /全部文件/);
  assert.match(fileHtml, /全部 Agent/);

  const dateEnHtml = renderToStaticMarkup(
    React.createElement(
      I18nProvider,
      { lang: "en" },
      React.createElement(SearchDrawer, {
        open: true,
        initialTab: "date",
        room: "General",
        humanName: "Alice",
        refreshSignal: 0,
        onClose: noop,
        onJumpToMessage: noop,
      })
    )
  );
  assert.match(dateEnHtml, /Search #General/);
  assert.match(dateEnHtml, />Chat</);
  assert.match(dateEnHtml, />Files</);
  assert.match(dateEnHtml, />Date</);
  assert.match(dateEnHtml, /role="grid"/);
  assert.match(dateEnHtml, /calendar-day/);
});

test("pickNextHumanJumpTarget steps backward through user messages on each press and wraps cleanly", () => {
  assert.equal(pickNextHumanJumpTarget([], null), null);
  const seqs = [141, 140, 128];
  assert.deepEqual(pickNextHumanJumpTarget(seqs, null), { targetSeq: 141, index: 0, total: 3, wrapped: false });
  assert.deepEqual(pickNextHumanJumpTarget(seqs, 141), { targetSeq: 140, index: 1, total: 3, wrapped: false });
  assert.deepEqual(pickNextHumanJumpTarget(seqs, 140), { targetSeq: 128, index: 2, total: 3, wrapped: false });
  assert.deepEqual(pickNextHumanJumpTarget(seqs, 128), { targetSeq: 141, index: 0, total: 3, wrapped: true });
});
