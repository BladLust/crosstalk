export interface RoomSummary {
  id: number;
  slug: string;
  title: string;
  description: string;
  collab_dir: string;
  board_max_chars: number;
  created_at: string;
  member_count?: number;
  latest_seq?: number;
  open_alerts?: number;
}

export interface AgentTokenUsage {
  used_tokens: number | null;
  limit_tokens: number | null;
  remaining_tokens: number | null;
  remaining_pct: number | null;
  model: string | null;
  updated_at: string | null;
  source: "reported" | "codex_session" | string;
}

export type CodexMode = "background" | "desktop";
export type CodexRuntimeState = "idle" | "starting" | "running" | "interrupting";

export interface CodexControl {
  mode: CodexMode;
  runtime_state: CodexRuntimeState;
  holds_lock: boolean;
  turn_id: string | null;
  started_at: string | null;
}

export interface RoomMember {
  conv_id: string;
  handle: string;
  platform: string;
  platform_session_ref: string | null;
  host_id: string;
  status: "idle" | "busy" | "waiting_approval" | "offline";
  status_updated_at: string;
  status_stale: boolean;
  heartbeat_at: string | null;
  watch_online: boolean;
  codex_wake?: "queued" | "retry" | "blocked" | "busy" | "stalled" | "consumed";
  codex_control?: CodexControl | null;
  include_in_all?: boolean;
  last_read_seq: number;
  joined_at: string;
  token_usage?: AgentTokenUsage | null;
}

export interface FileRef {
  path: string;
  name: string;
  exists: boolean;
  is_dir: boolean;
  size: number | null;
  ext: string;
  protected?: boolean;
}

export interface MediaItem {
  media_type: "image" | "video";
  path: string;
  filename: string;
  size: number;
}

export interface MessageAck {
  target_conv_id: string;
  target_handle: string;
  status: "pending" | "acked";
  delivered_at: string | null;
  acked_at: string | null;
}

export interface ChatMessage {
  id: number;
  room_id: number;
  room?: string;
  seq: number;
  kind: "text" | "media";
  sender_role: "human" | "agent";
  verified_human: boolean;
  sender_conv_id: string | null;
  sender_handle: string;
  text_body: string | null;
  file_refs: FileRef[];
  media_items: MediaItem[];
  mentions: {
    alarm_id?: number;
    raw?: string[];
    resolved?: string[];
    is_all?: boolean;
    mentions_human?: boolean;
  };
  acks: MessageAck[];
  created_at: string;
}

export interface BoardItem {
  key: string;
  label: string;
  value: string;
  icon: string | null;
  sort_order: number;
  updated_by: string;
  updated_at: string;
}

export interface BoardState {
  room: string;
  max_chars: number;
  used_chars: number;
  items: BoardItem[];
}

export interface HumanAlert {
  id: number;
  room_id: number;
  room: string;
  message_seq: number;
  sender_handle: string;
  preview: string;
  kind?: "mention" | "pin";
  created_at: string;
  dismissed_at: string | null;
}

export interface PasskeyCredentialInfo {
  credential_id: string;
  label: string;
  sign_count: number;
  transports: string[];
  created_at: string;
  last_used_at: string | null;
}

export interface AuthStatus {
  password_configured: boolean;
  credentials: PasskeyCredentialInfo[];
  zero_cookie: boolean;
  human_handle: string;
  touch_id_available?: boolean | null;
}

export interface AppSettings {
  human_name: string;
  human_mention_alerts_enabled: boolean;
  language?: "zh" | "en";
}

export interface UploadedItem {
  path: string;
  name: string;
  saved_name: string;
  kind: "media" | "file";
  media_type: "image" | "video" | null;
  size: number;
}

export interface RoomReportItem {
  path: string;
  name: string;
  ext: string;
  exists: boolean;
  size: number | null;
  servable: boolean;
  previewable: boolean;
  latest_seq: number;
  latest_created_at: string;
  latest_sender_handle: string;
  latest_sender_conv_id: string | null;
  latest_excerpt: string;
  mentions_human: boolean;
  senders: string[];
  mention_count: number;
  message_seqs: number[];
}

export interface RoomReportsResponse {
  room: string;
  total_count: number;
  senders: string[];
  reports: RoomReportItem[];
}

export interface RoomSearchResultItem {
  seq: number;
  kind: "text" | "media";
  sender_role: "human" | "agent";
  verified_human: boolean;
  sender_handle: string;
  created_at: string;
  excerpt: string;
  match_terms: string[];
  file_names: string[];
}

export interface RoomSearchResponse {
  room: string;
  query: string;
  total_matches: number;
  senders: string[];
  results: RoomSearchResultItem[];
}

export interface RoomCalendarDay {
  date: string; // YYYY-MM-DD in requester's local timezone
  count: number;
  first_seq: number;
  last_seq: number;
  first_created_at: string;
}

export interface RoomCalendarResponse {
  room: string;
  tz_offset_minutes: number;
  total_messages: number;
  first_date: string | null;
  last_date: string | null;
  days: RoomCalendarDay[];
}

export interface QuotaBucket {
  id: string;
  window: string;
  label: string;
  remaining_pct: number;
  reset_time: string | null;
  estimated?: boolean;
}

export interface QuotaGroup {
  id: string;
  name: string;
  buckets: QuotaBucket[];
}

export interface QuotaProvider {
  platform: string;
  label: string;
  available: boolean;
  source: string;
  updated_at: string;
  error: string | null;
  plan_type?: string | null;
  groups: QuotaGroup[];
}

export interface QuotaSnapshot {
  fetched_at: string;
  cache_ttl_seconds: number;
  providers: QuotaProvider[];
}

export interface ClaudeModStatus {
  plugin: string;
  installed: boolean;
  enabled: boolean;
  cli: string | null;
  error: string | null;
  install_command: string;
}

export interface UpdateCommitItem {
  sha: string;
  date: string;
  tag: "feature" | "fix" | "docs" | "improvement" | string;
  note_en: string;
  note_zh: string;
  subject: string;
  installed: boolean;
}

export interface LocalUpdatesResponse {
  available: boolean;
  current_sha: string | null;
  branch: string | null;
  remote_ref: string | null;
  installed: UpdateCommitItem[];
  error: string | null;
}

export interface RemoteUpdatesCheckResponse {
  checked_at: string;
  remote_ref: string | null;
  remote_sha: string | null;
  ahead_count: number;
  up_to_date: boolean;
  can_apply?: boolean;
  apply_block_reason_en?: string | null;
  apply_block_reason_zh?: string | null;
  uninstalled: UpdateCommitItem[];
  error: string | null;
}

export interface ApplyUpdatesResponse {
  ok: boolean;
  updated: boolean;
  up_to_date: boolean;
  previous_sha: string | null;
  current_sha: string | null;
  branch: string | null;
  remote_ref: string | null;
  commits_applied: number;
  web_changed: boolean;
  web_rebuilt: boolean;
  backend_changed: boolean;
  deps_changed: boolean;
  restart_required: boolean;
  build_error: string | null;
  error: string | null;
  error_zh?: string | null;
  verified_method?: string;
  next_challenge?: {
    challenge_id: string;
    options: Record<string, unknown>;
    expires_in: number;
  } | null;
  touch_id_available?: boolean | null;
}
