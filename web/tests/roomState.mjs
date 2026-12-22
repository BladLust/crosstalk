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
  BOTTOM_STICKY_THRESHOLD_PX,
  computeJumpWindow,
  countRefreshNewMessages,
  decideResizeReaction,
  decideTailArrivalAction,
  deriveNoRoomView,
  formatNewMessagesBadge,
  insertLiveMessage,
  isNearBottom,
  mergeMessagesBySeq,
  mergeRoomLoadSnapshot,
  pickActiveRoomSlug,
  shouldReleaseBottomOnGapLoad,
  shouldSyncRoomsOnSseOpen,
} = await server.ssrLoadModule("/src/roomState.ts");
const { App } = await server.ssrLoadModule("/src/App.tsx");
await server.close();

function makeSummary(slug) {
  return {
    id: 1,
    slug,
    title: slug,
    description: "",
    collab_dir: `/tmp/rooms/${slug}`,
    board_max_chars: 600,
    member_count: 0,
    latest_seq: 0,
    open_alerts: 0,
    created_at: "2026-12-20T00:00:00Z",
  };
}

test("pickActiveRoomSlug handles empty lists, prototype-named rooms, and active retention", () => {
  assert.equal(pickActiveRoomSlug([], ""), "");
  assert.equal(pickActiveRoomSlug([], "General"), "");
  assert.equal(pickActiveRoomSlug([makeSummary("constructor")], ""), "constructor");
  assert.equal(
    pickActiveRoomSlug([makeSummary("toString"), makeSummary("General")], "General"),
    "General"
  );
  assert.equal(
    pickActiveRoomSlug([makeSummary("toString"), makeSummary("General")], "RemovedRoom"),
    "toString"
  );
});

test("deriveNoRoomView distinguishes loading, 503 error with retry, and empty room list", () => {
  const loading = deriveNoRoomView("loading", null);
  assert.equal(loading.action, null);
  assert.match(loading.title, /加载/);

  const error = deriveNoRoomView("error", "HTTP 503 Service Unavailable");
  assert.equal(error.action, "retry");
  assert.equal(error.detail, "HTTP 503 Service Unavailable");
  assert.match(error.title, /失败/);

  const empty = deriveNoRoomView("ready", null);
  assert.equal(empty.action, "create");
  assert.match(empty.title, /暂无/);
});

test("shouldSyncRoomsOnSseOpen recovers error or empty list without reloading active room", () => {
  assert.equal(shouldSyncRoomsOnSseOpen("error", ""), true);
  assert.equal(shouldSyncRoomsOnSseOpen("ready", ""), true);
  // Active room must not trigger a concurrent history refetch that can overwrite live SSE messages.
  assert.equal(shouldSyncRoomsOnSseOpen("ready", "General"), false);
  assert.equal(shouldSyncRoomsOnSseOpen("loading", ""), false);
});

test("App initial render shows loading state without bare # prefix", () => {
  const html = renderToStaticMarkup(React.createElement(App));
  assert.match(html, /正在加载房间…/);
  assert.match(html, /class="messages-stage"/);
  assert.doesNotMatch(html, /new-messages-fab/);
  assert.doesNotMatch(html, /<h1>#<\/h1>/);
  assert.doesNotMatch(html, /# 还没有消息/);
});

test("isNearBottom handles short panes and exact bottom threshold boundaries", () => {
  assert.equal(isNearBottom(0, 600, 400), true);
  assert.equal(isNearBottom(0, 600, 600), true);
  assert.equal(isNearBottom(400 - BOTTOM_STICKY_THRESHOLD_PX, 600, 1000), true);
  assert.equal(isNearBottom(400 - BOTTOM_STICKY_THRESHOLD_PX - 1, 600, 1000), false);
  assert.equal(isNearBottom(120, 600, 2400), false);
});

test("decideTailArrivalAction auto-scrolls at bottom, notifies when reading history, and stays quiet on short panes", () => {
  // User anchored at bottom, no active jump -> auto-scroll
  assert.deepEqual(
    decideTailArrivalAction({
      addedCount: 1,
      wasAtBottom: true,
      hasActiveJump: false,
      scrollTop: 1800,
      clientHeight: 600,
      scrollHeight: 2600,
    }),
    { kind: "scroll" }
  );

  // User scrolled up reading history -> DO NOT auto-scroll, show jump pill with added count
  assert.deepEqual(
    decideTailArrivalAction({
      addedCount: 2,
      wasAtBottom: false,
      hasActiveJump: false,
      scrollTop: 150,
      clientHeight: 600,
      scrollHeight: 2600,
    }),
    { kind: "notify", added: 2 }
  );

  // Active historical jump on overflowing pane -> DO NOT steal focus, notify user
  assert.deepEqual(
    decideTailArrivalAction({
      addedCount: 1,
      wasAtBottom: true,
      hasActiveJump: true,
      scrollTop: 2000,
      clientHeight: 600,
      scrollHeight: 2650,
    }),
    { kind: "notify", added: 1 }
  );

  // Short pane where everything fits without scrolling -> no spurious pill
  assert.deepEqual(
    decideTailArrivalAction({
      addedCount: 1,
      wasAtBottom: false,
      hasActiveJump: false,
      scrollTop: 0,
      clientHeight: 600,
      scrollHeight: 420,
    }),
    { kind: "noop" }
  );

  // Already back at bottom without active jump -> no spurious pill
  assert.deepEqual(
    decideTailArrivalAction({
      addedCount: 1,
      wasAtBottom: false,
      hasActiveJump: false,
      scrollTop: 1960,
      clientHeight: 600,
      scrollHeight: 2600,
    }),
    { kind: "noop" }
  );

  assert.deepEqual(
    decideTailArrivalAction({
      addedCount: 0,
      wasAtBottom: false,
      hasActiveJump: false,
      scrollTop: 0,
      clientHeight: 600,
      scrollHeight: 2600,
    }),
    { kind: "noop" }
  );
});

test("formatNewMessagesBadge formats counts and caps above 99", () => {
  assert.equal(formatNewMessagesBadge(0), "");
  assert.equal(formatNewMessagesBadge(-1), "");
  assert.equal(formatNewMessagesBadge(1), "最下方有 1 条新消息");
  assert.equal(formatNewMessagesBadge(7), "最下方有 7 条新消息");
  assert.equal(formatNewMessagesBadge(99), "最下方有 99 条新消息");
  assert.equal(formatNewMessagesBadge(100), "最下方有 99+ 条新消息");
});

test("insertLiveMessage sorts out-of-order SSE arrivals (#32, #31, #33) and deduplicates repeats", () => {
  const base = [{ seq: 29 }, { seq: 30 }];
  const r1 = insertLiveMessage(base, { seq: 32 });
  assert.equal(r1.inserted, true);
  assert.deepEqual(r1.messages.map((m) => m.seq), [29, 30, 32]);

  const r2 = insertLiveMessage(r1.messages, { seq: 31 });
  assert.equal(r2.inserted, true);
  assert.deepEqual(r2.messages.map((m) => m.seq), [29, 30, 31, 32]);

  const dup = insertLiveMessage(r2.messages, { seq: 31 });
  assert.equal(dup.inserted, false);
  assert.equal(dup.messages, r2.messages);

  const r3 = insertLiveMessage(r2.messages, { seq: 33 });
  assert.equal(r3.inserted, true);
  assert.deepEqual(r3.messages.map((m) => m.seq), [29, 30, 31, 32, 33]);
});

test("mergeRoomLoadSnapshot and mergeMessagesBySeq preserve acked status and timestamps monotonically", () => {
  const fetched = [
    {
      seq: 29,
      acks: [{ target_conv_id: "c1", target_handle: "Bot1", status: "pending", delivered_at: null, acked_at: null }],
    },
    {
      seq: 30,
      acks: [{ target_conv_id: "c1", target_handle: "Bot1", status: "pending", delivered_at: "2026-12-21T07:59:00Z", acked_at: null }],
    },
    {
      seq: 31,
      acks: [
        { target_conv_id: "c1", target_handle: "Bot1", status: "acked", delivered_at: "2026-12-21T08:00:00Z", acked_at: "2026-12-21T08:00:05Z" },
        { target_conv_id: "c2", target_handle: "Bot2", status: "pending", delivered_at: null, acked_at: null },
      ],
    },
  ];
  // Delayed humanSend POST returns stale pending #31 while SSE also delivered #32 and c2 acked #31
  const inFlightLive = [
    {
      seq: 31,
      acks: [
        { target_conv_id: "c1", target_handle: "Bot1", status: "pending", delivered_at: null, acked_at: null },
        { target_conv_id: "c2", target_handle: "Bot2", status: "pending", delivered_at: null, acked_at: null },
      ],
    },
    { seq: 32, acks: [] },
  ];
  const inFlightAcks = [
    { conv_id: "c1", acked_seqs: [30] },
    { conv_id: "c2", acked_seqs: [31] },
  ];

  const merged = mergeRoomLoadSnapshot(fetched, inFlightLive, inFlightAcks);
  assert.deepEqual(merged.map((m) => m.seq), [29, 30, 31, 32]);
  assert.equal(merged[0].acks[0].status, "pending");
  assert.equal(merged[1].acks[0].status, "acked");
  assert.equal(merged[1].acks[0].delivered_at, "2026-12-21T07:59:00Z");
  // #31 keeps c1's acked status + acked_at (never regressed by stale pending POST) AND gets c2 acked
  assert.equal(merged[2].acks[0].status, "acked");
  assert.equal(merged[2].acks[0].acked_at, "2026-12-21T08:00:05Z");
  assert.equal(merged[2].acks[0].delivered_at, "2026-12-21T08:00:00Z");
  assert.equal(merged[2].acks[1].status, "acked");

  // Direct mergeMessagesBySeq preserves acked + acked_at regardless of argument order
  const pendingCopy = [inFlightLive[0]];
  const ackedCopy = [fetched[2]];
  const mA = mergeMessagesBySeq(pendingCopy, ackedCopy);
  const mB = mergeMessagesBySeq(ackedCopy, pendingCopy);
  assert.equal(mA[0].acks[0].status, "acked");
  assert.equal(mA[0].acks[0].acked_at, "2026-12-21T08:00:05Z");
  assert.equal(mB[0].acks[0].status, "acked");
  assert.equal(mB[0].acks[0].acked_at, "2026-12-21T08:00:05Z");

  // Stale refresh (<= 30) after SSE #31 must report 0 extra arrivals
  assert.equal(countRefreshNewMessages([{ seq: 29 }, { seq: 30 }, { seq: 31 }], fetched.slice(0, 2), 30), 0);

  // Refresh brings #31 that SSE hasn't delivered yet, while SSE already delivered #32 out of order
  assert.equal(
    countRefreshNewMessages(
      [{ seq: 30 }, { seq: 32 }],
      [{ seq: 29 }, { seq: 30 }, { seq: 31 }],
      30
    ),
    1
  );
});

test("decideResizeReaction keeps bottom pinned on image/pane resize, clears badge when bottom comes into view, and never yanks history readers", () => {
  // User reading history (distance=140px), collapses BoardBar -> distance=9px -> clear badge & resume sticky
  assert.deepEqual(
    decideResizeReaction({
      wasAtBottom: false,
      hasActiveJump: false,
      scrollTop: 991,
      clientHeight: 600,
      scrollHeight: 1600,
    }),
    { kind: "reached_bottom" }
  );

  // User reading history (distance=2000px), image loads or BoardBar toggles -> never yank
  assert.deepEqual(
    decideResizeReaction({
      wasAtBottom: false,
      hasActiveJump: false,
      scrollTop: 120,
      clientHeight: 600,
      scrollHeight: 2720,
    }),
    { kind: "noop" }
  );

  // User anchored at bottom, delayed image loads (+300px) -> snap back to bottom
  assert.deepEqual(
    decideResizeReaction({
      wasAtBottom: true,
      hasActiveJump: false,
      scrollTop: 1000,
      clientHeight: 600,
      scrollHeight: 1900,
    }),
    { kind: "stick_bottom" }
  );

  // Hidden / zero-height pane must never falsely clear unseen badge
  assert.deepEqual(
    decideResizeReaction({
      wasAtBottom: false,
      hasActiveJump: false,
      scrollTop: 0,
      clientHeight: 0,
      scrollHeight: 0,
    }),
    { kind: "noop" }
  );

  // Active historical jump must never be overridden by resize observer
  assert.deepEqual(
    decideResizeReaction({
      wasAtBottom: true,
      hasActiveJump: true,
      scrollTop: 1000,
      clientHeight: 600,
      scrollHeight: 1900,
    }),
    { kind: "noop" }
  );
});

test("shouldReleaseBottomOnGapLoad only releases follow mode when new history is inserted and user stayed in gap flow", () => {
  // Normal gap expand inserting #31..#130 -> release bottom-sticky so user reads from #31
  assert.equal(
    shouldReleaseBottomOnGapLoad({
      insertedCount: 100,
      userReturnedToBottomSinceRequest: false,
    }),
    true
  );

  // Path 1: SSE already filled #31 before gap GET returned -> 0 newly inserted -> keep following bottom
  assert.equal(
    shouldReleaseBottomOnGapLoad({
      insertedCount: 0,
      userReturnedToBottomSinceRequest: false,
    }),
    false
  );

  // Path 2: User clicked jump-to-latest / sent / scrolled to bottom while gap GET was in flight -> keep pinned at bottom
  assert.equal(
    shouldReleaseBottomOnGapLoad({
      insertedCount: 100,
      userReturnedToBottomSinceRequest: true,
    }),
    false
  );
});

test("mergeMessagesBySeq prepends older history without overwriting live SSE messages", () => {
  const makeMsg = (seq, text) => ({
    id: seq,
    room_id: 1,
    seq,
    kind: "text",
    sender_role: "agent",
    verified_human: false,
    sender_conv_id: "conv-1",
    sender_handle: "Opus",
    text_body: text,
    file_refs: [],
    media_items: [],
    mentions: {},
    acks: [],
    created_at: "2026-12-20T00:00:00Z",
  });
  const existing = [makeMsg(201, "live 201"), makeMsg(202, "live 202 updated")];
  const incoming = [makeMsg(1, "old 1"), makeMsg(200, "old 200"), makeMsg(202, "stale 202")];
  const merged = mergeMessagesBySeq(existing, incoming);
  assert.deepEqual(
    merged.map((m) => m.seq),
    [1, 200, 201, 202]
  );
  assert.equal(merged[3].text_body, "live 202 updated");
});

test("computeJumpWindow centers around arbitrary historical seq in a single request", () => {
  assert.deepEqual(computeJumpWindow(1), { since: 0, before: 32, limit: 32 });
  assert.deepEqual(computeJumpWindow(500), { since: 469, before: 531, limit: 62 });
  assert.deepEqual(computeJumpWindow(2201, 20), { since: 2180, before: 2222, limit: 42 });
});
