import type { Language } from "./i18n";
import type {
  AgentTokenUsage,
  QuotaBucket,
  QuotaGroup,
  QuotaProvider,
  QuotaSnapshot,
} from "./types";

export type QuotaLevel = "ok" | "warn" | "low" | "stale";

export function clampPct(pct: number): number {
  if (!Number.isFinite(pct)) return 0;
  return Math.max(0, Math.min(100, pct));
}

export function quotaLevel(remainingPct: number): Exclude<QuotaLevel, "stale"> {
  const p = clampPct(remainingPct);
  if (p < 15) return "low";
  if (p < 40) return "warn";
  return "ok";
}

export function formatPct(pct: number): string {
  const p = clampPct(pct);
  return `${Math.round(p)}%`;
}

export function formatCompactTokens(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens < 0) return "0";
  if (tokens >= 1_000_000) {
    const val = tokens / 1_000_000;
    return val >= 10 ? `${val.toFixed(1)}M` : `${val.toFixed(2).replace(/\.?0+$/, "")}M`;
  }
  if (tokens >= 1_000) {
    const val = tokens / 1_000;
    return val >= 100 ? `${Math.round(val)}k` : `${val.toFixed(1).replace(/\.0$/, "")}k`;
  }
  return String(Math.round(tokens));
}

export function shortWindowLabel(
  bucket: Pick<QuotaBucket, "window" | "label">,
  lang: Language = "zh"
): string {
  const w = (bucket.window || "").trim().toLowerCase();
  const label = (bucket.label || "").trim();
  const dotIdx = label.indexOf("·");
  const suffix = dotIdx >= 0 ? label.slice(dotIdx + 1).trim() : "";
  if (w === "5h") return suffix ? `5h·${suffix}` : "5h";
  if (w === "weekly" || w === "7d") {
    const base = lang === "en" ? "7d" : "周";
    return suffix ? `${base}·${suffix}` : base;
  }
  return bucket.window || label;
}

export function shortGroupName(group: Pick<QuotaGroup, "id" | "name">): string {
  const hay = `${group.id || ""} ${group.name || ""}`.toLowerCase();
  const hasGemini = hay.includes("gemini");
  const hasClaude = hay.includes("claude");
  const hasGpt = hay.includes("gpt");
  const hasCodex = hay.includes("codex");
  if (hasGemini && !hasClaude && !hasGpt) return "Gemini";
  if (hasClaude && hasGpt) return "Claude/GPT";
  if (hasClaude) return "Claude";
  if (hasGpt) return "GPT";
  if (hasCodex) return "Codex";
  return (group.name || group.id || "Models").trim();
}

export function isBucketExpired(
  bucket: Pick<QuotaBucket, "reset_time">,
  nowMs: number = Date.now()
): boolean {
  if (!bucket.reset_time) return false;
  const target = Date.parse(bucket.reset_time);
  return Number.isFinite(target) && target < nowMs;
}

export function formatResetCountdown(
  resetIso: string | null,
  nowMs: number = Date.now(),
  lang: Language = "zh"
): string | null {
  if (!resetIso) return null;
  const target = Date.parse(resetIso);
  if (!Number.isFinite(target)) return null;
  const isEn = lang === "en";
  const diffSec = Math.floor((target - nowMs) / 1000);
  if (diffSec <= 0) {
    if (isEn) return diffSec < -120 ? "Expired" : "Resetting soon";
    return diffSec < -120 ? "已过重置时间" : "即将重置";
  }
  const mins = Math.ceil(diffSec / 60);
  if (mins < 60) {
    return isEn ? `Resets in ${mins}m` : `${mins}m 后重置`;
  }
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hours < 24) {
    if (isEn) return remMins > 0 ? `Resets in ${hours}h ${remMins}m` : `Resets in ${hours}h`;
    return remMins > 0 ? `${hours}h ${remMins}m 后重置` : `${hours}h 后重置`;
  }
  const days = Math.floor(hours / 24);
  const remHours = hours % 24;
  if (isEn) return remHours > 0 ? `Resets in ${days}d ${remHours}h` : `Resets in ${days}d`;
  return remHours > 0 ? `${days}d ${remHours}h 后重置` : `${days}d 后重置`;
}

export function normalizePlatformKey(platform: string): string {
  const p = (platform || "").trim().toLowerCase();
  if (p === "agy") return "antigravity";
  return p;
}

export function findProviderForPlatform(
  platform: string,
  snapshot: QuotaSnapshot | null
): QuotaProvider | null {
  if (!snapshot) return null;
  const key = normalizePlatformKey(platform);
  return (
    snapshot.providers.find(
      (p) => p.available && p.groups.length > 0 && normalizePlatformKey(p.platform) === key
    ) || null
  );
}

function activeBuckets(group: QuotaGroup, nowMs: number): QuotaBucket[] {
  return group.buckets.filter((b) => !isBucketExpired(b, nowMs));
}

function minBucketPct(buckets: QuotaBucket[]): number {
  return Math.min(...buckets.map((b) => clampPct(b.remaining_pct)));
}

function modelMatchesGroup(modelLower: string, group: QuotaGroup): boolean {
  const hay = `${group.id || ""} ${group.name || ""}`.toLowerCase();
  const isGeminiModel = /\b(gemini|neon|carbon|helium|hydrogen|orchestrator)\b/.test(modelLower);
  const isClaudeModel = /\b(claude|opus|sonnet|haiku)\b/.test(modelLower);
  const isGptModel = /\b(gpt|o1|o3|o4|codex)\b/.test(modelLower);

  if (isGeminiModel && hay.includes("gemini")) return true;
  if (isClaudeModel && hay.includes("claude")) return true;
  if (isGptModel && (hay.includes("gpt") || hay.includes("codex"))) return true;

  const groupTokens = hay
    .split(/[^a-z0-9]+/)
    .filter((t) => t.length >= 3 && t !== "models" && t !== "model" && t !== "and");
  return groupTokens.some((tok) => modelLower.includes(tok));
}

/**
 * Match a quota group deterministically from model metadata (independent of group ordering).
 * Returns null when a provider has multiple groups and the model is unknown or ambiguous.
 */
export function matchQuotaGroupForModel(
  provider: QuotaProvider,
  model: string | null | undefined
): QuotaGroup | null {
  const validGroups = provider.groups.filter((g) => g.buckets.length > 0);
  if (validGroups.length === 0) return null;
  if (validGroups.length === 1) return validGroups[0];

  const m = (model || "").trim().toLowerCase();
  if (!m) return null;

  const matches = validGroups.filter((g) => modelMatchesGroup(m, g));
  return matches.length === 1 ? matches[0] : null;
}

export interface MemberQuotaSummary {
  kind: "context";
  label: string;
  detail: string | null;
  pct: number;
  level: QuotaLevel;
  title: string;
}

export function deriveMemberContextSummary(
  tokenUsage: AgentTokenUsage | null | undefined,
  lang: Language = "zh"
): MemberQuotaSummary | null {
  if (!tokenUsage || tokenUsage.remaining_pct == null || !Number.isFinite(tokenUsage.remaining_pct)) {
    return null;
  }
  const isEn = lang === "en";
  const remainingPct = clampPct(tokenUsage.remaining_pct);
  const hasExactUsed =
    tokenUsage.used_tokens != null &&
    tokenUsage.limit_tokens != null &&
    tokenUsage.limit_tokens > 0;
  const usedPct = hasExactUsed
    ? clampPct((tokenUsage.used_tokens! / tokenUsage.limit_tokens!) * 100)
    : clampPct(100 - remainingPct);
  const detail = hasExactUsed
    ? `${formatCompactTokens(tokenUsage.used_tokens!)}/${formatCompactTokens(tokenUsage.limit_tokens!)}`
    : tokenUsage.model || null;
  const titleParts = [
    isEn
      ? `Session context used: ${usedPct.toFixed(1)}% (${remainingPct.toFixed(1)}% left)`
      : `当前会话上下文已用 ${usedPct.toFixed(1)}%（剩余 ${remainingPct.toFixed(1)}%）`,
  ];
  if (hasExactUsed) {
    titleParts.push(
      isEn
        ? `Used ${tokenUsage.used_tokens!.toLocaleString()} / ${tokenUsage.limit_tokens!.toLocaleString()} tokens`
        : `已用 ${tokenUsage.used_tokens!.toLocaleString()} / ${tokenUsage.limit_tokens!.toLocaleString()} tokens`
    );
  }
  if (tokenUsage.model) {
    titleParts.push(isEn ? `Model: ${tokenUsage.model}` : `模型: ${tokenUsage.model}`);
  }
  if (tokenUsage.source === "codex_session") {
    titleParts.push(isEn ? "Source: local Codex session log" : "来源: 本地 Codex 会话自动采样");
  } else if (tokenUsage.source === "agy_transcript") {
    titleParts.push(
      isEn
        ? "Source: local Antigravity transcript (512k window)"
        : "来源: 本地 Antigravity 会话日志（512k 窗口）"
    );
  } else if (tokenUsage.source === "reported") {
    titleParts.push(isEn ? "Source: agent-reported" : "来源: Agent 主动上报");
  }
  return {
    kind: "context",
    label: isEn ? `Context ${formatPct(usedPct)}` : `上下文已用 ${formatPct(usedPct)}`,
    detail,
    pct: usedPct,
    // Keep warning/danger colors as context approaches full capacity (remaining < 40% warn, < 15% low).
    level: quotaLevel(remainingPct),
    title: titleParts.join("\n"),
  };
}

export function deriveMemberQuotaSummary(
  _platform: string,
  _hostId: string,
  tokenUsage: AgentTokenUsage | null | undefined,
  _snapshot?: QuotaSnapshot | null,
  _nowMs?: number,
  lang: Language = "zh"
): MemberQuotaSummary | null {
  // Member status bars strictly show per-session occupied context %, never platform quota.
  return deriveMemberContextSummary(tokenUsage, lang);
}

export type WeeklyRingPlatform = "claude" | "codex" | "antigravity";

export interface QuotaRingArc {
  available: boolean;
  expired: boolean;
  pct: number;
  level: QuotaLevel | "none";
  resetText: string | null;
}

export interface WeeklyRingQuota {
  platform: WeeklyRingPlatform;
  label: string;
  available: boolean;
  expired: boolean;
  pct: number;
  level: QuotaLevel | "none";
  resetText: string | null;
  weekly: QuotaRingArc;
  fiveHour: QuotaRingArc;
  title: string;
}

const WEEKLY_RING_ORDER: ReadonlyArray<{ platform: WeeklyRingPlatform; label: string }> = [
  { platform: "claude", label: "Claude" },
  { platform: "codex", label: "Codex" },
  { platform: "antigravity", label: "Antigravity" },
];

function isWeeklyWindow(bucket: Pick<QuotaBucket, "window" | "label">): boolean {
  const w = (bucket.window || "").trim().toLowerCase();
  return w === "weekly" || w === "7d" || w === "week";
}

function isFiveHourWindow(bucket: Pick<QuotaBucket, "window" | "label">): boolean {
  const w = (bucket.window || "").trim().toLowerCase();
  if (w === "5h" || w === "5hr" || w === "5-hour" || w === "5_hour") return true;
  const label = (bucket.label || "").trim().toLowerCase();
  return label.startsWith("5h") || label.startsWith("5 小时") || label.startsWith("5-hour");
}

function emptyRingArc(): QuotaRingArc {
  return {
    available: false,
    expired: false,
    pct: 0,
    level: "none",
    resetText: null,
  };
}

function buildRingArc(bucket: QuotaBucket | null, nowMs: number, lang: Language): QuotaRingArc {
  if (!bucket) return emptyRingArc();
  const expired = isBucketExpired(bucket, nowMs);
  const pct = clampPct(bucket.remaining_pct);
  const resetText = formatResetCountdown(bucket.reset_time, nowMs, lang);
  return {
    available: true,
    expired,
    pct: expired ? 0 : pct,
    level: expired ? "stale" : quotaLevel(pct),
    resetText,
  };
}

function selectPrimaryRingBuckets(
  platform: WeeklyRingPlatform,
  provider: QuotaProvider
): { group: QuotaGroup; weekly: QuotaBucket | null; fiveHour: QuotaBucket | null } | null {
  const validGroups = provider.groups.filter((g) => g.buckets.length > 0);
  if (validGroups.length === 0) return null;

  let orderedGroups = validGroups;
  if (platform === "antigravity") {
    orderedGroups = [
      ...validGroups.filter((g) => `${g.id} ${g.name}`.toLowerCase().includes("gemini")),
      ...validGroups.filter((g) => !`${g.id} ${g.name}`.toLowerCase().includes("gemini")),
    ];
  } else if (platform === "codex") {
    orderedGroups = [
      ...validGroups.filter((g) => g.id.toLowerCase() === "codex"),
      ...validGroups.filter((g) => g.id.toLowerCase() !== "codex"),
    ];
  }

  for (const grp of orderedGroups) {
    // Claude puts the all-model weekly bucket before any per-model weekly bucket.
    const weekly = grp.buckets.find((b) => isWeeklyWindow(b)) || null;
    const fiveHour = grp.buckets.find((b) => isFiveHourWindow(b)) || null;
    if (weekly || fiveHour) return { group: grp, weekly, fiveHour };
  }
  return null;
}

function formatArcTooltipSegment(
  windowTag: string,
  bucket: QuotaBucket | null,
  arc: QuotaRingArc,
  lang: Language
): string | null {
  if (!bucket || !arc.available) return null;
  const rawPct = clampPct(bucket.remaining_pct);
  if (lang === "en") {
    if (arc.expired) return `${windowTag}: expired (last ${rawPct.toFixed(1)}%)`;
    return `${windowTag}: ${rawPct.toFixed(1)}% left${arc.resetText ? ` (${arc.resetText})` : ""}`;
  }
  if (arc.expired) return `${windowTag} 已过期（旧采样 ${rawPct.toFixed(1)}%）`;
  return `${windowTag} 剩 ${rawPct.toFixed(1)}%${arc.resetText ? `（${arc.resetText}）` : ""}`;
}

export function extractWeeklyRingQuotas(
  snapshot: QuotaSnapshot | null,
  nowMs: number = Date.now(),
  lang: Language = "zh"
): WeeklyRingQuota[] {
  const isEn = lang === "en";
  return WEEKLY_RING_ORDER.map(({ platform, label }) => {
    const provider = snapshot?.providers.find(
      (p) => normalizePlatformKey(p.platform) === platform
    );
    if (!provider || !provider.available || provider.groups.length === 0) {
      const reason = provider?.error || (isEn ? "No quota data" : "暂无额度数据");
      const empty = emptyRingArc();
      return {
        platform,
        label,
        available: false,
        expired: false,
        pct: 0,
        level: "none",
        resetText: null,
        weekly: empty,
        fiveHour: empty,
        title: isEn ? `${label} quota: unavailable (${reason})` : `${label} 额度：不可用（${reason}）`,
      };
    }

    const selected = selectPrimaryRingBuckets(platform, provider);
    if (!selected) {
      const empty = emptyRingArc();
      return {
        platform,
        label,
        available: false,
        expired: false,
        pct: 0,
        level: "none",
        resetText: null,
        weekly: empty,
        fiveHour: empty,
        title: isEn
          ? `${label} quota: no 5h/weekly bucket`
          : `${label} 额度：暂无 5h / 每周额度字段`,
      };
    }

    const { group, weekly: weeklyBucket, fiveHour: fiveHourBucket } = selected;
    const weekly = buildRingArc(weeklyBucket, nowMs, lang);
    const fiveHour = buildRingArc(fiveHourBucket, nowMs, lang);
    const primary = weekly.available ? weekly : fiveHour;
    const groupSuffix = provider.groups.length > 1 ? ` (${shortGroupName(group)})` : "";
    const parts = [
      formatArcTooltipSegment("5h", fiveHourBucket, fiveHour, lang),
      formatArcTooltipSegment(isEn ? "7d" : "周", weeklyBucket, weekly, lang),
    ].filter((part): part is string => Boolean(part));
    const title = isEn
      ? `${label}${groupSuffix} · ${parts.join(" · ")}`
      : `${label}${groupSuffix}：${parts.join(" · ")}`;

    return {
      platform,
      label,
      available: weekly.available || fiveHour.available,
      expired: primary.expired,
      pct: primary.pct,
      level: primary.level,
      resetText: primary.resetText,
      weekly,
      fiveHour,
      title,
    };
  });
}

export interface VisibleRingOptions {
  activePlatforms?: Iterable<string>;
  claudeModInstalled?: boolean;
}

/**
 * Keep only quota rings relevant to the user so missing platform subscriptions never show dead gray rings:
 * - Any platform with live quota data, OR
 * - Any platform currently joined in the active room, OR
 * - Claude once the user has explicitly installed the crosstalk-quota mod.
 */
export function filterVisibleWeeklyRings(
  rings: WeeklyRingQuota[],
  opts?: VisibleRingOptions
): WeeklyRingQuota[] {
  const active = new Set<string>();
  if (opts?.activePlatforms) {
    for (const p of opts.activePlatforms) {
      const norm = normalizePlatformKey(p);
      if (norm) active.add(norm);
    }
  }
  return rings.filter((ring) => {
    if (ring.available) return true;
    if (active.has(ring.platform)) return true;
    if (ring.platform === "claude" && opts?.claudeModInstalled) return true;
    return false;
  });
}

export function formatQuotaCollapsedSummary(
  snapshot: QuotaSnapshot | null,
  nowMs: number = Date.now()
): string | null {
  if (!snapshot) return null;
  const parts: string[] = [];
  for (const p of snapshot.providers) {
    if (!p.available) continue;
    const validGroups = p.groups.filter((g) => g.buckets.length > 0);
    if (validGroups.length === 0) continue;
    const tag = normalizePlatformKey(p.platform) === "antigravity" ? "agy" : p.platform;
    const liveGroups = validGroups
      .map((g) => ({ name: shortGroupName(g), live: activeBuckets(g, nowMs) }))
      .filter((entry) => entry.live.length > 0);
    if (liveGroups.length === 0) {
      parts.push(`${tag} 已过期`);
      continue;
    }
    if (validGroups.length === 1) {
      parts.push(`${tag} ${formatPct(minBucketPct(liveGroups[0].live))}`);
      continue;
    }
    const ranked = liveGroups
      .map((entry) => ({ name: entry.name, pct: minBucketPct(entry.live) }))
      .sort((a, b) => a.pct - b.pct || a.name.localeCompare(b.name));
    const uniqueRounded = new Set(ranked.map((r) => Math.round(r.pct)));
    if (uniqueRounded.size === 1 && liveGroups.length === validGroups.length) {
      parts.push(`${tag} ${formatPct(ranked[0].pct)}`);
    } else {
      parts.push(`${tag}(${ranked[0].name}) ${formatPct(ranked[0].pct)}`);
    }
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

export interface DueQuotaRefreshPlan {
  dueKeys: string[];
  nextDueMs: number | null;
}

/**
 * Inspect all available quota buckets to find:
 * - dueKeys: buckets whose reset_time has already arrived (<= nowMs)
 * - nextDueMs: earliest future reset_time (> nowMs) so the UI can schedule one exact refresh
 */
export function findDueQuotaRefreshPlan(
  snapshot: QuotaSnapshot | null,
  nowMs: number = Date.now()
): DueQuotaRefreshPlan {
  if (!snapshot) return { dueKeys: [], nextDueMs: null };
  const dueKeys: string[] = [];
  let nextDueMs: number | null = null;
  for (const provider of snapshot.providers) {
    if (!provider.available) continue;
    const plat = normalizePlatformKey(provider.platform);
    for (const grp of provider.groups) {
      for (const bucket of grp.buckets) {
        if (!bucket.reset_time) continue;
        const target = Date.parse(bucket.reset_time);
        if (!Number.isFinite(target)) continue;
        if (target <= nowMs) {
          dueKeys.push(`${plat}:${bucket.id}:${bucket.reset_time}`);
        } else if (nextDueMs === null || target < nextDueMs) {
          nextDueMs = target;
        }
      }
    }
  }
  return { dueKeys, nextDueMs };
}
