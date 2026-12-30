import type {
  ApplyUpdatesResponse,
  AppSettings,
  AuthStatus,
  BoardState,
  ChatMessage,
  ClaudeModStatus,
  CodexControl,
  CodexMode,
  HumanAlert,
  LocalUpdatesResponse,
  QuotaSnapshot,
  RemoteUpdatesCheckResponse,
  RoomCalendarResponse,
  RoomMember,
  RoomReportsResponse,
  RoomSearchResponse,
  RoomSummary,
  UploadedItem,
} from "./types";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || "GET").toUpperCase();
  const opts: RequestInit = {
    cache: method === "GET" ? "no-store" : init?.cache,
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(init?.headers || {}),
    },
  };
  let res: Response;
  try {
    res = await fetch(path, opts);
  } catch (err) {
    // Retry once on transient GET network errors (e.g. Safari reusing a closed HTTP/1.1 keep-alive socket)
    if (method === "GET" && !(init?.signal && init.signal.aborted)) {
      res = await fetch(path, opts);
    } else {
      throw err;
    }
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (data?.detail) msg = String(data.detail);
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  authStatus: () => req<AuthStatus>("/api/auth/status"),
  authBiometry: () => req<{ touch_id_available: boolean | null }>("/api/auth/biometry"),
  getSettings: () => req<AppSettings>("/api/settings"),
  getQuota: (refresh = false, signal?: AbortSignal) =>
    req<QuotaSnapshot>(
      refresh ? "/api/quota?refresh=true" : "/api/quota",
      signal ? { signal } : undefined
    ),
  getClaudeModStatus: (signal?: AbortSignal) =>
    req<ClaudeModStatus>("/api/quota/claude/mod", signal ? { signal } : undefined),
  installClaudeMod: () =>
    req<ClaudeModStatus>("/api/quota/claude/mod/install", {
      method: "POST",
      body: JSON.stringify({ confirm: true }),
    }),
  getLocalUpdates: (limit = 15, signal?: AbortSignal) =>
    req<LocalUpdatesResponse>(
      `/api/updates?limit=${encodeURIComponent(String(limit))}`,
      signal ? { signal } : undefined
    ),
  checkRemoteUpdates: (limit = 30, signal?: AbortSignal) =>
    req<RemoteUpdatesCheckResponse>(
      `/api/updates/check?limit=${encodeURIComponent(String(limit))}`,
      { method: "POST", ...(signal ? { signal } : {}) }
    ),
  applyRemoteUpdates: (auth: Record<string, unknown>) =>
    req<ApplyUpdatesResponse>("/api/updates/apply", {
      method: "POST",
      body: JSON.stringify({ auth }),
    }),
  updateSettings: (payload: Partial<Pick<AppSettings, "human_mention_alerts_enabled" | "language">>) =>
    req<AppSettings>("/api/settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  setupPassword: (password: string) =>
    req<{ ok: boolean }>("/api/auth/setup-password", {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  changePassword: (current_password: string, new_password: string) =>
    req<{ ok: boolean }>("/api/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password }),
    }),
  webauthnRegisterOptions: (password: string, label: string) =>
    req<{ challenge_id: string; options: Record<string, unknown>; expires_in: number }>(
      "/api/auth/webauthn/register-options",
      {
        method: "POST",
        body: JSON.stringify({ password, label }),
      }
    ),
  webauthnRegisterVerify: (challenge_id: string, credential: Record<string, unknown>) =>
    req<{ ok: boolean; credential: { credential_id: string; label: string } }>(
      "/api/auth/webauthn/register-verify",
      {
        method: "POST",
        body: JSON.stringify({ challenge_id, credential }),
      }
    ),
  webauthnDeleteCredential: (credentialId: string, password: string) =>
    req<{ ok: boolean }>(`/api/auth/webauthn/credentials/${encodeURIComponent(credentialId)}`, {
      method: "DELETE",
      body: JSON.stringify({ password }),
    }),
  webauthnChallenge: () =>
    req<{
      available: boolean;
      challenge: { challenge_id: string; options: Record<string, unknown>; expires_in: number } | null;
      touch_id_available?: boolean | null;
    }>("/api/auth/webauthn/challenge", { method: "POST" }),

  listRooms: () => req<{ rooms: RoomSummary[] }>("/api/rooms"),
  createRoom: (slug: string, title?: string, description?: string) =>
    req<{ room: RoomSummary }>("/api/rooms", {
      method: "POST",
      body: JSON.stringify({ slug, title: title || slug, description: description || "" }),
    }),
  renameRoom: (slug: string, new_slug: string, title?: string, description?: string) =>
    req<{ ok: boolean; old_slug: string; room: RoomSummary }>(
      `/api/rooms/${encodeURIComponent(slug)}`,
      {
        method: "PATCH",
        body: JSON.stringify({
          new_slug,
          ...(title !== undefined ? { title } : {}),
          ...(description !== undefined ? { description } : {}),
        }),
      }
    ),
  getRoom: (slug: string, signal?: AbortSignal) =>
    req<{
      room: RoomSummary;
      members: RoomMember[];
      board: BoardState;
    }>(`/api/rooms/${encodeURIComponent(slug)}`, signal ? { signal } : undefined),
  kickMember: (slug: string, convId: string) =>
    req<{
      ok: boolean;
      room: string;
      removed: { conv_id: string; handle: string };
      cleared_pending_acks: number;
      cancelled_alarms: number;
      members: RoomMember[];
    }>(
      `/api/rooms/${encodeURIComponent(slug)}/members/${encodeURIComponent(convId)}`,
      { method: "DELETE" }
    ),

  setMemberIncludeInAll: (slug: string, convId: string, includeInAll: boolean) =>
    req<{
      ok: boolean;
      room: string;
      member: { conv_id: string; handle: string; include_in_all: boolean };
      members: RoomMember[];
    }>(
      `/api/rooms/${encodeURIComponent(slug)}/members/${encodeURIComponent(convId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ include_in_all: includeInAll }),
      }
    ),

  setCodexMode: (convId: string, mode: CodexMode) =>
    req<{
      ok: boolean;
      conv_id: string;
      codex_control: CodexControl;
      desktop_url: string | null;
    }>(`/api/agents/${encodeURIComponent(convId)}/codex/mode`, {
      method: "POST",
      body: JSON.stringify({ mode }),
    }),

  interruptCodexTurn: (convId: string, turnId: string) =>
    req<{
      ok: boolean;
      conv_id: string;
      reason?: string;
      codex_control: CodexControl;
      desktop_url: string | null;
    }>(`/api/agents/${encodeURIComponent(convId)}/codex/interrupt`, {
      method: "POST",
      body: JSON.stringify({ turn_id: turnId }),
    }),

  listMessages: (slug: string, since = 0, limit = 200, signal?: AbortSignal, before = 0) => {
    const params = new URLSearchParams({ since: String(since), limit: String(limit) });
    if (before > 0) params.set("before", String(before));
    return req<{ room: string; messages: ChatMessage[] }>(
      `/api/rooms/${encodeURIComponent(slug)}/messages?${params.toString()}`,
      signal ? { signal } : undefined
    );
  },

  listReports: (
    slug: string,
    opts?: {
      only_mentions_human?: boolean;
      sender?: string;
      include_all_files?: boolean;
      include_human?: boolean;
      q?: string;
    },
    signal?: AbortSignal
  ) => {
    const params = new URLSearchParams();
    if (opts?.only_mentions_human) params.set("only_mentions_human", "true");
    if (opts?.sender) params.set("sender", opts.sender);
    if (opts?.include_all_files) params.set("include_all_files", "true");
    if (opts?.include_human) params.set("include_human", "true");
    if (opts?.q) params.set("q", opts.q);
    const qs = params.toString();
    return req<RoomReportsResponse>(
      `/api/rooms/${encodeURIComponent(slug)}/reports${qs ? `?${qs}` : ""}`,
      signal ? { signal } : undefined
    );
  },

  searchRoom: (
    slug: string,
    opts?: {
      q?: string;
      sender?: string;
      limit?: number;
      offset?: number;
    },
    signal?: AbortSignal
  ) => {
    const params = new URLSearchParams();
    if (opts?.q) params.set("q", opts.q);
    if (opts?.sender) params.set("sender", opts.sender);
    if (opts?.limit != null) params.set("limit", String(opts.limit));
    if (opts?.offset != null && opts.offset > 0) params.set("offset", String(opts.offset));
    const qs = params.toString();
    return req<RoomSearchResponse>(
      `/api/rooms/${encodeURIComponent(slug)}/search${qs ? `?${qs}` : ""}`,
      signal ? { signal } : undefined
    );
  },

  roomCalendar: (slug: string, tzOffsetMinutes: number, signal?: AbortSignal) => {
    const params = new URLSearchParams({ tz_offset_minutes: String(tzOffsetMinutes) });
    return req<RoomCalendarResponse>(
      `/api/rooms/${encodeURIComponent(slug)}/calendar?${params.toString()}`,
      signal ? { signal } : undefined
    );
  },

  listHumanMessageSeqs: (slug: string, signal?: AbortSignal) =>
    req<{ room: string; seqs: number[] }>(
      `/api/rooms/${encodeURIComponent(slug)}/human-messages`,
      signal ? { signal } : undefined
    ),

  humanSend: (
    slug: string,
    payload: {
      auth: Record<string, unknown>;
      text_body?: string | null;
      file_refs?: string[];
      media_paths?: string[];
    }
  ) =>
    req<{
      ok: boolean;
      verified_via: string;
      messages: ChatMessage[];
      next_challenge: { challenge_id: string; options: Record<string, unknown>; expires_in: number } | null;
      touch_id_available?: boolean | null;
    }>(`/api/rooms/${encodeURIComponent(slug)}/human-send`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  uploadFile: async (slug: string, file: File): Promise<UploadedItem> => {
    const fd = new FormData();
    fd.append("file", file);
    return req<UploadedItem>(`/api/rooms/${encodeURIComponent(slug)}/upload`, {
      method: "POST",
      body: fd,
    });
  },

  fileOpenWith: (path: string) =>
    req<{ ok: boolean }>("/api/files/open-with", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  fileReveal: (path: string) =>
    req<{ ok: boolean }>("/api/files/reveal", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  fileRawUrl: (path: string) => `/api/files/raw?path=${encodeURIComponent(path)}`,
  markdownUrl: (path: string) => `/markdown?path=${encodeURIComponent(path)}`,

  setBoardItem: (
    slug: string,
    key: string,
    payload: { label: string; value: string; icon?: string | null; sort_order?: number }
  ) =>
    req<BoardState>(`/api/rooms/${encodeURIComponent(slug)}/board/${encodeURIComponent(key)}`, {
      method: "PUT",
      // The server attributes web edits to its configured human name.
      body: JSON.stringify(payload),
    }),
  deleteBoardItem: (slug: string, key: string) =>
    req<BoardState>(`/api/rooms/${encodeURIComponent(slug)}/board/${encodeURIComponent(key)}`, {
      method: "DELETE",
    }),

  listAlerts: () => req<{ alerts: HumanAlert[] }>("/api/alerts"),
  pinMessage: (slug: string, seq: number) =>
    req<{ ok: boolean; already_pinned: boolean; alert: HumanAlert }>(
      `/api/rooms/${encodeURIComponent(slug)}/messages/${seq}/pin`,
      { method: "POST" }
    ),
  unpinMessage: (slug: string, seq: number) =>
    req<{ ok: boolean; unpinned_ids: number[] }>(
      `/api/rooms/${encodeURIComponent(slug)}/messages/${seq}/pin`,
      { method: "DELETE" }
    ),
  dismissAlert: (id: number) =>
    req<{ ok: boolean }>(`/api/alerts/${id}/dismiss`, { method: "POST" }),
  dismissAllAlerts: () =>
    req<{ ok: boolean; cleared: number }>("/api/alerts/dismiss-all", { method: "POST" }),
};
