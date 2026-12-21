import type { Language } from "./i18n";
import type { BoardState, ChatMessage, RoomMember, RoomSummary } from "./types";

export interface RoomSnapshot {
  room: RoomSummary;
  members: RoomMember[];
  board: BoardState;
  messages: ChatMessage[];
}

export type RoomListStatus = "loading" | "ready" | "error";

export function pickActiveRoomSlug(rooms: RoomSummary[], currentSlug: string): string {
  if (rooms.length === 0) return "";
  if (currentSlug && rooms.some((r) => r.slug === currentSlug)) {
    return currentSlug;
  }
  return rooms[0].slug;
}

export function shouldSyncRoomsOnSseOpen(
  roomsStatus: RoomListStatus,
  activeSlug: string
): boolean {
  return roomsStatus === "error" || (roomsStatus === "ready" && !activeSlug);
}

function mergeMessageAcks(
  primaryAcks: ChatMessage["acks"] | undefined,
  secondaryAcks: ChatMessage["acks"] | undefined
): ChatMessage["acks"] {
  const pList = Array.isArray(primaryAcks) ? primaryAcks : [];
  const sList = Array.isArray(secondaryAcks) ? secondaryAcks : [];
  if (sList.length === 0) return pList;
  if (pList.length === 0) return sList;

  const byTarget = new Map<string, ChatMessage["acks"][number]>();
  const order: string[] = [];
  for (const a of pList) {
    byTarget.set(a.target_conv_id, a);
    order.push(a.target_conv_id);
  }
  let changed = false;
  for (const b of sList) {
    const a = byTarget.get(b.target_conv_id);
    if (!a) {
      byTarget.set(b.target_conv_id, b);
      order.push(b.target_conv_id);
      changed = true;
      continue;
    }
    const status = a.status === "acked" || b.status === "acked" ? "acked" : "pending";
    const delivered_at = a.delivered_at ?? b.delivered_at ?? null;
    const acked_at = a.acked_at ?? b.acked_at ?? null;
    const target_handle = a.target_handle || b.target_handle;
    if (
      status !== a.status ||
      delivered_at !== a.delivered_at ||
      acked_at !== a.acked_at ||
      target_handle !== a.target_handle
    ) {
      byTarget.set(b.target_conv_id, {
        ...a,
        target_handle,
        status,
        delivered_at,
        acked_at,
      });
      changed = true;
    }
  }
  return changed ? order.map((id) => byTarget.get(id)!) : pList;
}

function mergeSameSeqMessage(primary: ChatMessage, secondary: ChatMessage): ChatMessage {
  if (!Array.isArray(primary.acks) && !Array.isArray(secondary.acks)) {
    return primary;
  }
  const mergedAcks = mergeMessageAcks(primary.acks, secondary.acks);
  if (mergedAcks === primary.acks) return primary;
  return { ...primary, acks: mergedAcks };
}

/**
 * Merge newly loaded historical or live messages by seq without losing
 * concurrent live SSE updates or monotonic ack progress, returning ascending seq order.
 */
export function mergeMessagesBySeq(
  existing: ChatMessage[],
  incoming: ChatMessage[]
): ChatMessage[] {
  const bySeq = new Map<number, ChatMessage>();
  for (const m of incoming) {
    const prev = bySeq.get(m.seq);
    bySeq.set(m.seq, prev ? mergeSameSeqMessage(prev, m) : m);
  }
  for (const m of existing) {
    const prev = bySeq.get(m.seq);
    bySeq.set(m.seq, prev ? mergeSameSeqMessage(m, prev) : m);
  }
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

/**
 * Compute a bounded [since, before, limit] window centered around targetSeq
 * so jumping to any historical message (even #1 in a 10,000-message room)
 * completes in a single request.
 */
export function computeJumpWindow(
  targetSeq: number,
  radius = 30
): { since: number; before: number; limit: number } {
  const safeTarget = Math.max(1, Math.floor(targetSeq));
  const since = Math.max(0, safeTarget - radius - 1);
  const before = safeTarget + radius + 1;
  return { since, before, limit: before - since };
}

export const BOTTOM_STICKY_THRESHOLD_PX = 64;

export function isNearBottom(
  scrollTop: number,
  clientHeight: number,
  scrollHeight: number,
  thresholdPx = BOTTOM_STICKY_THRESHOLD_PX
): boolean {
  if (scrollHeight <= clientHeight) return true;
  return scrollHeight - (scrollTop + clientHeight) <= thresholdPx;
}

/**
 * Insert a single real-time SSE message into a room list sorted ascending by seq,
 * deduplicating repeated deliveries. Works even when concurrent publishes arrive
 * out of seq order (e.g. #32, then #31, then #33).
 */
export function insertLiveMessage(
  existing: ChatMessage[],
  incoming: ChatMessage
): { messages: ChatMessage[]; inserted: boolean } {
  const len = existing.length;
  if (len === 0 || incoming.seq > existing[len - 1].seq) {
    return { messages: [...existing, incoming], inserted: true };
  }
  if (existing.some((m) => m.seq === incoming.seq)) {
    return { messages: existing, inserted: false };
  }
  return {
    messages: mergeMessagesBySeq(existing, [incoming]),
    inserted: true,
  };
}

export interface PendingRoomAck {
  conv_id: string;
  acked_seqs: number[];
}

/**
 * Merge a room history HTTP snapshot with any real-time SSE messages and acks that
 * arrived while the fetch was in flight, preserving server ack timestamps and
 * ensuring stale pending echoes never regress acked receipts.
 */
export function mergeRoomLoadSnapshot(
  fetched: ChatMessage[],
  inFlightLive: ChatMessage[],
  inFlightAcks: PendingRoomAck[] = []
): ChatMessage[] {
  const merged =
    inFlightLive.length > 0 ? mergeMessagesBySeq(fetched, inFlightLive) : mergeMessagesBySeq(fetched, []);
  if (inFlightAcks.length === 0) {
    return merged;
  }
  const ackedBySeq = new Map<number, Set<string>>();
  for (const ack of inFlightAcks) {
    for (const seq of ack.acked_seqs) {
      let targets = ackedBySeq.get(seq);
      if (!targets) {
        targets = new Set<string>();
        ackedBySeq.set(seq, targets);
      }
      targets.add(ack.conv_id);
    }
  }
  if (ackedBySeq.size === 0) return merged;
  return merged.map((m) => {
    const targets = ackedBySeq.get(m.seq);
    if (!targets) return m;
    return {
      ...m,
      acks: m.acks.map((a) => (targets.has(a.target_conv_id) ? { ...a, status: "acked" } : a)),
    };
  });
}

/**
 * Count messages returned by a cached-room background refresh that are strictly newer
 * than the cache baseline and not already present in the current displayed list.
 */
export function countRefreshNewMessages(
  currentDisplayed: ChatMessage[],
  fetched: ChatMessage[],
  baselineTailSeq: number
): number {
  if (fetched.length === 0) return 0;
  const existingSeqs = new Set<number>();
  for (const m of currentDisplayed) existingSeqs.add(m.seq);
  let count = 0;
  for (const m of fetched) {
    if (m.seq > baselineTailSeq && !existingSeqs.has(m.seq)) {
      count += 1;
    }
  }
  return count;
}

export function shouldReleaseBottomOnGapLoad(params: {
  insertedCount: number;
  userReturnedToBottomSinceRequest: boolean;
}): boolean {
  return params.insertedCount > 0 && !params.userReturnedToBottomSinceRequest;
}

export type ResizeReaction =
  | { kind: "stick_bottom" }
  | { kind: "reached_bottom" }
  | { kind: "noop" };

/**
 * Decide how to react when either the message viewport or inner message content
 * changes dimensions without firing a scroll event (e.g. expanding/collapsing
 * BoardBar, resizing window, or delayed image loading).
 */
export function decideResizeReaction(params: {
  wasAtBottom: boolean;
  hasActiveJump: boolean;
  scrollTop: number;
  clientHeight: number;
  scrollHeight: number;
  thresholdPx?: number;
}): ResizeReaction {
  const {
    wasAtBottom,
    hasActiveJump,
    scrollTop,
    clientHeight,
    scrollHeight,
    thresholdPx = BOTTOM_STICKY_THRESHOLD_PX,
  } = params;
  if (clientHeight <= 0) return { kind: "noop" };
  if (hasActiveJump) {
    return { kind: "noop" };
  }
  if (wasAtBottom) {
    if (scrollHeight > clientHeight && scrollHeight - (scrollTop + clientHeight) > 1) {
      return { kind: "stick_bottom" };
    }
    return { kind: "reached_bottom" };
  }
  if (isNearBottom(scrollTop, clientHeight, scrollHeight, thresholdPx)) {
    return { kind: "reached_bottom" };
  }
  return { kind: "noop" };
}

export type TailArrivalAction =
  | { kind: "scroll" }
  | { kind: "notify"; added: number }
  | { kind: "noop" };

/**
 * Decide how the message viewport should react when newer tail message(s) arrive.
 * Auto-scrolls only when anchored at the bottom without an active historical jump;
 * otherwise notifies via the bottom-right jump pill when messages overflow the pane.
 */
export function decideTailArrivalAction(params: {
  addedCount: number;
  wasAtBottom: boolean;
  hasActiveJump: boolean;
  scrollTop: number;
  clientHeight: number;
  scrollHeight: number;
  thresholdPx?: number;
}): TailArrivalAction {
  const {
    addedCount,
    wasAtBottom,
    hasActiveJump,
    scrollTop,
    clientHeight,
    scrollHeight,
    thresholdPx = BOTTOM_STICKY_THRESHOLD_PX,
  } = params;
  if (addedCount <= 0) return { kind: "noop" };
  if (!hasActiveJump && wasAtBottom) {
    return { kind: "scroll" };
  }
  if (scrollHeight <= clientHeight + thresholdPx) {
    return { kind: "noop" };
  }
  if (!hasActiveJump && isNearBottom(scrollTop, clientHeight, scrollHeight, thresholdPx)) {
    return { kind: "noop" };
  }
  return { kind: "notify", added: addedCount };
}

export function formatNewMessagesBadge(count: number, lang: Language = "zh"): string {
  if (count <= 0) return "";
  const shown = count > 99 ? "99+" : String(count);
  return lang === "en"
    ? `${shown} new ${count === 1 ? "message" : "messages"} below`
    : `最下方有 ${shown} 条新消息`;
}

export interface NoRoomView {
  title: string;
  placeholder: string;
  detail: string | null;
  action: "retry" | "create" | null;
}

export function deriveNoRoomView(
  roomsStatus: RoomListStatus,
  roomsError: string | null,
  lang: Language = "zh"
): NoRoomView {
  const isEn = lang === "en";
  if (roomsStatus === "error") {
    return {
      title: isEn ? "Failed to load rooms" : "加载房间列表失败",
      placeholder: isEn ? "Failed to load rooms, please retry" : "房间列表加载失败，请重试",
      detail: roomsError || (isEn ? "Cannot connect to Crosstalk server" : "无法连接到 Crosstalk 服务"),
      action: "retry",
    };
  }
  if (roomsStatus === "ready") {
    return {
      title: isEn ? "No rooms yet" : "暂无聊天室",
      placeholder: isEn ? "Create a room first…" : "请先创建一个聊天室…",
      detail: null,
      action: "create",
    };
  }
  return {
    title: isEn ? "Loading rooms…" : "正在加载房间…",
    placeholder: isEn ? "Loading rooms…" : "正在加载房间…",
    detail: null,
    action: null,
  };
}

export interface HumanJumpPick {
  targetSeq: number;
  index: number;
  total: number;
  wrapped: boolean;
}

/**
 * Pick the next user (human) message to jump to from a descending seq list.
 * - First click (currentSteppedSeq == null) jumps to the latest human message.
 * - Repeated clicks step backward to earlier human messages, wrapping back to latest at the end.
 */
export function pickNextHumanJumpTarget(
  humanSeqsDesc: number[],
  currentSteppedSeq: number | null
): HumanJumpPick | null {
  if (humanSeqsDesc.length === 0) return null;
  const total = humanSeqsDesc.length;
  if (currentSteppedSeq == null) {
    return { targetSeq: humanSeqsDesc[0], index: 0, total, wrapped: false };
  }
  const nextIdx = humanSeqsDesc.findIndex((seq) => seq < currentSteppedSeq);
  if (nextIdx >= 0) {
    return { targetSeq: humanSeqsDesc[nextIdx], index: nextIdx, total, wrapped: false };
  }
  return { targetSeq: humanSeqsDesc[0], index: 0, total, wrapped: true };
}
