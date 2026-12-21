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

export function shortWindowLabel(bucket: Pick<QuotaBucket, "window" | "label">): string {
  const w = (bucket.window || "").trim().toLowerCase();
  if (w === "5h") return "5h";
  if (w === "weekly" || w === "7d") return "周";
  return bucket.window || bucket.label;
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

export function formatResetCountdown(resetIso: string | null, nowMs: number = Date.now()): string | null {
  if (!resetIso) return null;
  const target = Date.parse(resetIso);
  if (!Number.isFinite(target)) return null;
  const diffSec = Math.floor((target - nowMs) / 1000);
  if (diffSec <= 0) {
    return diffSec < -120 ? "已过重置时间" : "即将重置";
  }
  const mins = Math.ceil(diffSec / 60);
  if (mins < 60) {
    return `${mins}m 后重置`;
  }
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hours < 24) {
    return remMins > 0 ? `${hours}h ${remMins}m 后重置` : `${hours}h 后重置`;
  }
  const days = Math.floor(hours / 24);
  const remHours = hours % 24;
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
  kind: "context" | "platform";
  label: string;
  detail: string | null;
  pct: number;
  level: QuotaLevel;
  title: string;
}

export function deriveMemberQuotaSummary(
  platform: string,
  hostId: string,
  tokenUsage: AgentTokenUsage | null | undefined,
  snapshot: QuotaSnapshot | null,
  nowMs: number = Date.now()
): MemberQuotaSummary | null {
  if (tokenUsage && tokenUsage.remaining_pct != null && Number.isFinite(tokenUsage.remaining_pct)) {
    const pct = clampPct(tokenUsage.remaining_pct);
    const hasExact =
      tokenUsage.remaining_tokens != null &&
      tokenUsage.limit_tokens != null &&
      tokenUsage.limit_tokens > 0;
    const detail = hasExact
      ? `${formatCompactTokens(tokenUsage.remaining_tokens!)}/${formatCompactTokens(tokenUsage.limit_tokens!)}`
      : tokenUsage.model || null;
    const titleParts = [`当前会话上下文剩余 ${pct.toFixed(1)}%`];
    if (tokenUsage.used_tokens != null && tokenUsage.limit_tokens != null) {
      titleParts.push(
        `已用 ${tokenUsage.used_tokens.toLocaleString()} / ${tokenUsage.limit_tokens.toLocaleString()} tokens`
      );
    }
    if (tokenUsage.model) titleParts.push(`模型: ${tokenUsage.model}`);
    if (tokenUsage.source === "codex_session") titleParts.push("来源: 本地 Codex 会话自动采样");
    else if (tokenUsage.source === "reported") titleParts.push("来源: Agent 主动上报");
    return {
      kind: "context",
      label: `上下文剩 ${formatPct(pct)}`,
      detail,
      pct,
      level: quotaLevel(pct),
      title: titleParts.join("\n"),
    };
  }

  // Only inherit local platform account quota for local agents when per-session context isn't available
  if (hostId && hostId !== "local") return null;
  const provider = findProviderForPlatform(platform, snapshot);
  if (!provider) return null;
  const validGroups = provider.groups.filter((g) => g.buckets.length > 0);
  if (validGroups.length === 0) return null;

  const matched = matchQuotaGroupForModel(provider, tokenUsage?.model);

  const titleLines: string[] = [];
  if (matched) {
    titleLines.push(`${provider.label} 平台账号额度（${matched.name}）`);
  } else {
    titleLines.push(`${provider.label} 平台账号额度（多模型分组）`);
  }
  const sortedForTitle = [...validGroups].sort((a, b) =>
    shortGroupName(a).localeCompare(shortGroupName(b))
  );
  for (const g of sortedForTitle) {
    for (const b of g.buckets) {
      const expired = isBucketExpired(b, nowMs);
      const reset = formatResetCountdown(b.reset_time, nowMs);
      titleLines.push(
        expired
          ? `${g.name} · ${b.label}: 已过期（旧采样 ${clampPct(b.remaining_pct).toFixed(1)}%，待刷新）`
          : `${g.name} · ${b.label}: 剩余 ${clampPct(b.remaining_pct).toFixed(1)}%` +
              (reset ? `（${reset}）` : "")
      );
    }
  }

  if (matched) {
    const live = activeBuckets(matched, nowMs);
    const label =
      validGroups.length > 1 ? `账号额度 · ${shortGroupName(matched)}` : "账号额度";
    if (live.length === 0) {
      return {
        kind: "platform",
        label,
        detail: "已过期（待刷新）",
        pct: 0,
        level: "stale",
        title: titleLines.join("\n"),
      };
    }
    const minPct = minBucketPct(live);
    const bucketText = live
      .map((b) => `${shortWindowLabel(b)} ${formatPct(b.remaining_pct)}`)
      .join(" · ");
    return {
      kind: "platform",
      label,
      detail: bucketText,
      pct: minPct,
      level: quotaLevel(minPct),
      title: titleLines.join("\n"),
    };
  }

  // Multiple groups with unknown/ambiguous model: explicitly label every group in deterministic order
  const ordered = [...validGroups].sort((a, b) =>
    shortGroupName(a).localeCompare(shortGroupName(b))
  );
  const liveGroups = ordered
    .map((g) => ({ group: g, live: activeBuckets(g, nowMs) }))
    .filter((entry) => entry.live.length > 0);
  if (liveGroups.length === 0) {
    return {
      kind: "platform",
      label: "账号额度",
      detail: "已过期（待刷新）",
      pct: 0,
      level: "stale",
      title: titleLines.join("\n"),
    };
  }
  const allMinPct = Math.min(...liveGroups.map((entry) => minBucketPct(entry.live)));
  const groupSummary = ordered
    .map((g) => {
      const live = activeBuckets(g, nowMs);
      return live.length > 0
        ? `${shortGroupName(g)} ${formatPct(minBucketPct(live))}`
        : `${shortGroupName(g)} 已过期`;
    })
    .join(" · ");
  return {
    kind: "platform",
    label: "账号额度",
    detail: groupSummary,
    pct: allMinPct,
    level: quotaLevel(allMinPct),
    title: titleLines.join("\n"),
  };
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
