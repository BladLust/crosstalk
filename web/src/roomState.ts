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

export interface NoRoomView {
  title: string;
  placeholder: string;
  detail: string | null;
  action: "retry" | "create" | null;
}

export function deriveNoRoomView(
  roomsStatus: RoomListStatus,
  roomsError: string | null
): NoRoomView {
  if (roomsStatus === "error") {
    return {
      title: "加载房间列表失败",
      placeholder: "房间列表加载失败，请重试",
      detail: roomsError || "无法连接到 Crosstalk 服务",
      action: "retry",
    };
  }
  if (roomsStatus === "ready") {
    return {
      title: "暂无聊天室",
      placeholder: "请先创建一个聊天室…",
      detail: null,
      action: "create",
    };
  }
  return {
    title: "正在加载房间…",
    placeholder: "正在加载房间…",
    detail: null,
    action: null,
  };
}
