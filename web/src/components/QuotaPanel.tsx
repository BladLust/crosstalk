import React, { useEffect, useRef, useState } from "react";
import { tr, useLanguage } from "../i18n";
import type { ClaudeModStatus, QuotaSnapshot } from "../types";
import {
  clampPct,
  extractWeeklyRingQuotas,
  filterVisibleWeeklyRings,
  formatPct,
  formatResetCountdown,
  isBucketExpired,
  normalizePlatformKey,
  quotaLevel,
  shortWindowLabel,
  type WeeklyRingPlatform,
} from "../quotaFormat";

interface Props {
  snapshot: QuotaSnapshot | null;
  status: "loading" | "ready" | "error";
  error: string | null;
  refreshing: boolean;
  isCompact: boolean;
  nowMs?: number;
  onRefresh: () => void;
  activePlatforms?: string[];
  claudeMod?: ClaudeModStatus | null;
  claudeModInstalling?: boolean;
  claudeModNotice?: string | null;
  onInstallClaudeMod?: () => void;
  onPrefillClaudeModPrompt?: (installCommand: string) => void;
}

const RING_CX = 14;
const RING_CY = 14;
const RING_RADIUS = 11.2;

// Split-ring Codex-style gauge:
// - Bottom 180° arc (9 o'clock -> 6 o'clock -> 3 o'clock, left-to-right): weekly quota
// - Top 96° arc (±48° around 12 o'clock, left-to-right): 5-hour quota
// - Symmetric 42° gaps on upper-left & upper-right; all arc ends circular (round caps)
const WEEKLY_ARC_LENGTH = Math.PI * RING_RADIUS;
const WEEKLY_ARC_PATH = `M ${(RING_CX - RING_RADIUS).toFixed(3)} ${RING_CY} A ${RING_RADIUS} ${RING_RADIUS} 0 0 0 ${(RING_CX + RING_RADIUS).toFixed(3)} ${RING_CY}`;

const FIVE_HOUR_HALF_RAD = (48 * Math.PI) / 180;
const FIVE_HOUR_ARC_LENGTH = 2 * FIVE_HOUR_HALF_RAD * RING_RADIUS;
const FIVE_HOUR_DX = RING_RADIUS * Math.sin(FIVE_HOUR_HALF_RAD);
const FIVE_HOUR_DY = RING_RADIUS * Math.cos(FIVE_HOUR_HALF_RAD);
const FIVE_HOUR_ARC_PATH = `M ${(RING_CX - FIVE_HOUR_DX).toFixed(3)} ${(RING_CY - FIVE_HOUR_DY).toFixed(3)} A ${RING_RADIUS} ${RING_RADIUS} 0 0 1 ${(RING_CX + FIVE_HOUR_DX).toFixed(3)} ${(RING_CY - FIVE_HOUR_DY).toFixed(3)}`;

const ProviderCenterLogo: React.FC<{ platform: WeeklyRingPlatform }> = ({ platform }) => {
  if (platform === "claude") {
    // Claude / Anthropic starburst mark centered in 28x28 split-ring gauge
    return (
      <g
        className="quota-ring-logo logo-claude"
        transform={`translate(${RING_CX} ${RING_CY})`}
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
      >
        <line x1="0" y1="-5.0" x2="0" y2="5.0" />
        <line x1="-5.0" y1="0" x2="5.0" y2="0" />
        <line x1="-3.55" y1="-3.55" x2="3.55" y2="3.55" />
        <line x1="3.55" y1="-3.55" x2="-3.55" y2="3.55" />
        <circle cx="0" cy="0" r="1.35" fill="currentColor" stroke="none" />
      </g>
    );
  }
  if (platform === "codex") {
    // OpenAI / Codex hexagonal knot mark centered in 28x28 split-ring gauge
    return (
      <g
        className="quota-ring-logo logo-codex"
        transform={`translate(${RING_CX} ${RING_CY}) scale(0.45)`}
        fill="none"
        stroke="currentColor"
        strokeWidth="2.4"
        strokeLinejoin="round"
        strokeLinecap="round"
      >
        <path d="M0 -10.5 L9.1 -5.25 L9.1 5.25 L0 10.5 L-9.1 5.25 L-9.1 -5.25 Z" />
        <path d="M0 -5.2 L4.5 -2.6 L4.5 2.6 L0 5.2 L-4.5 2.6 L-4.5 -2.6 Z" />
        <line x1="0" y1="-10.5" x2="0" y2="-5.2" />
        <line x1="9.1" y1="-5.25" x2="4.5" y2="-2.6" />
        <line x1="9.1" y1="5.25" x2="4.5" y2="2.6" />
        <line x1="0" y1="10.5" x2="0" y2="5.2" />
        <line x1="-9.1" y1="5.25" x2="-4.5" y2="2.6" />
        <line x1="-9.1" y1="-5.25" x2="-4.5" y2="-2.6" />
      </g>
    );
  }
  // Gemini / Antigravity four-point sparkle star centered in 28x28 split-ring gauge
  return (
    <path
      className="quota-ring-logo logo-antigravity"
      d={`M${RING_CX} ${RING_CY - 5.6} C${RING_CX} ${RING_CY - 2.5} ${RING_CX + 2.5} ${RING_CY} ${RING_CX + 5.6} ${RING_CY} C${RING_CX + 2.5} ${RING_CY} ${RING_CX} ${RING_CY + 2.5} ${RING_CX} ${RING_CY + 5.6} C${RING_CX} ${RING_CY + 2.5} ${RING_CX - 2.5} ${RING_CY} ${RING_CX - 5.6} ${RING_CY} C${RING_CX - 2.5} ${RING_CY} ${RING_CX} ${RING_CY - 2.5} ${RING_CX} ${RING_CY - 5.6} Z`}
      fill="currentColor"
    />
  );
};

const RefreshCircleIcon: React.FC<{ spinning: boolean }> = ({ spinning }) => (
  <svg
    className={`quota-refresh-icon ${spinning ? "is-spinning" : ""}`}
    width="14"
    height="14"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2.1"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    <path d="M21 12a9 9 0 1 1-2.64-6.36" />
    <polyline points="21 3 21 9 15 9" />
  </svg>
);

export const QuotaPanel: React.FC<Props> = ({
  snapshot,
  status,
  error,
  refreshing,
  isCompact,
  nowMs,
  onRefresh,
  activePlatforms = [],
  claudeMod = null,
  claudeModInstalling = false,
  claudeModNotice = null,
  onInstallClaudeMod,
  onPrefillClaudeModPrompt,
}) => {
  const [collapsed, setCollapsed] = useState(isCompact);
  const userToggledRef = useRef(false);

  useEffect(() => {
    if (!userToggledRef.current) {
      setCollapsed(isCompact);
    }
  }, [isCompact]);

  const lang = useLanguage();
  const effectiveNow = nowMs ?? Date.now();
  const availableProviders = (snapshot?.providers || []).filter(
    (p) => p.available && p.groups.length > 0
  );
  const transientFailedProviders = (snapshot?.providers || []).filter((p) => {
    if (p.available) return false;
    const plat = normalizePlatformKey(p.platform);
    const err = (p.error || "").trim();
    if (plat !== "antigravity" || !err) return false;
    return err !== "未检测到 agy CLI" && err !== "已禁用本地额度探测";
  });
  const activePlatformSet = new Set(
    activePlatforms.map((p) => normalizePlatformKey(p)).filter(Boolean)
  );
  const hasClaudeProvider = availableProviders.some(
    (p) => p.platform.trim().toLowerCase() === "claude"
  );
  const hasClaudePresence =
    Boolean(claudeMod?.cli) || Boolean(claudeMod?.installed) || activePlatformSet.has("claude");
  const showClaudeSetupCard = !hasClaudeProvider && claudeMod !== null && hasClaudePresence;
  const showClaudeModError = Boolean(
    claudeMod?.error && !(claudeMod.installed && claudeMod.enabled) && Boolean(claudeMod.cli)
  );
  const weeklyRings = filterVisibleWeeklyRings(
    extractWeeklyRingQuotas(snapshot, effectiveNow, lang),
    {
      activePlatforms: activePlatformSet,
      claudeModInstalled: Boolean(claudeMod?.installed),
    }
  );

  const renderClaudeModControl = () => {
    if (!claudeMod) return null;
    if (claudeMod.installed && claudeMod.enabled) {
      return (
        <span
          className="quota-mod-badge is-installed"
          title={tr(
            lang,
            `已接入 ${claudeMod.plugin}：新开的 Claude 会话每轮自动同步额度`,
            `${claudeMod.plugin} installed: new Claude sessions auto-sync quota each turn`
          )}
        >
          ✓ {tr(lang, "已接入", "Installed")}
        </span>
      );
    }
    const hasCli = Boolean(claudeMod.cli);
    return (
      <button
        type="button"
        className={`quota-mod-btn ${claudeModInstalling ? "is-busy" : ""}`}
        disabled={claudeModInstalling}
        onClick={() => {
          if (hasCli) {
            onInstallClaudeMod?.();
          } else {
            onPrefillClaudeModPrompt?.(claudeMod.install_command);
          }
        }}
        title={
          hasCli
            ? tr(
                lang,
                `安装 ${claudeMod.plugin}，让本机 Claude 会话每轮自动更新额度（约 10–15 秒）`,
                `Install ${claudeMod.plugin} so local Claude sessions auto-update quota each turn (~10–15s)`
              )
            : tr(
                lang,
                "未检测到 claude CLI，点击往输入框预填安装指令交给 Claude 安装",
                "claude CLI not found; click to prefill install command in the composer"
              )
        }
      >
        {claudeModInstalling
          ? tr(lang, "安装中…", "Installing…")
          : tr(lang, "安装 mod", "Install mod")}
      </button>
    );
  };

  const toggle = () => {
    userToggledRef.current = true;
    setCollapsed((v) => !v);
  };

  return (
    <div className={`sidebar-section sidebar-quota ${collapsed ? "is-collapsed" : ""}`}>
      <div className="section-head quota-head">
        <button
          type="button"
          className="quota-toggle-btn"
          aria-expanded={!collapsed}
          onClick={toggle}
        >
          <span className="quota-chevron" aria-hidden="true">
            {collapsed ? "▸" : "▾"}
          </span>
          <span className="quota-title-label">{tr(lang, "额度", "QUOTA")}</span>
          {weeklyRings.length > 0 && (
            <span className="quota-rings" aria-label={tr(lang, "平台 5h 与周额度概览", "5h & weekly quota overview")}>
              {weeklyRings.map((ring) => {
                const weeklyOffset = WEEKLY_ARC_LENGTH * (1 - ring.weekly.pct / 100);
                const fiveHourOffset = FIVE_HOUR_ARC_LENGTH * (1 - ring.fiveHour.pct / 100);
                return (
                  <span
                    key={ring.platform}
                    className={`quota-ring lvl-${ring.level} ${ring.available ? "is-available" : "is-unavailable"}`}
                    data-provider={ring.platform}
                    title={ring.title}
                    aria-label={ring.title}
                  >
                    <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true">
                      {/* Top arc (5-hour quota, left -> right) */}
                      <path
                        className="quota-ring-track quota-ring-track-5h"
                        d={FIVE_HOUR_ARC_PATH}
                        fill="none"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                      />
                      {ring.fiveHour.available && ring.fiveHour.pct > 0 && (
                        <path
                          className={`quota-ring-arc quota-ring-arc-5h lvl-${ring.fiveHour.level}`}
                          d={FIVE_HOUR_ARC_PATH}
                          fill="none"
                          strokeWidth="2.5"
                          strokeLinecap="round"
                          strokeDasharray={`${FIVE_HOUR_ARC_LENGTH} ${FIVE_HOUR_ARC_LENGTH + 10}`}
                          strokeDashoffset={fiveHourOffset}
                        />
                      )}
                      {/* Bottom arc (weekly quota, left -> right) */}
                      <path
                        className="quota-ring-track quota-ring-track-weekly"
                        d={WEEKLY_ARC_PATH}
                        fill="none"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                      />
                      {ring.weekly.available && ring.weekly.pct > 0 && (
                        <path
                          className={`quota-ring-arc quota-ring-arc-weekly lvl-${ring.weekly.level}`}
                          d={WEEKLY_ARC_PATH}
                          fill="none"
                          strokeWidth="2.5"
                          strokeLinecap="round"
                          strokeDasharray={`${WEEKLY_ARC_LENGTH} ${WEEKLY_ARC_LENGTH + 10}`}
                          strokeDashoffset={weeklyOffset}
                        />
                      )}
                      <ProviderCenterLogo platform={ring.platform} />
                    </svg>
                  </span>
                );
              })}
            </span>
          )}
        </button>
        <button
          type="button"
          className="btn-ghost-xs quota-refresh-btn"
          disabled={refreshing}
          onClick={onRefresh}
          title={tr(lang, "刷新平台额度与本地会话上下文", "Refresh platform quotas & local session context")}
          aria-label={tr(lang, "刷新额度", "Refresh quota")}
        >
          <RefreshCircleIcon spinning={refreshing} />
        </button>
      </div>

      {!collapsed && (
        <div className="quota-body">
          {status === "loading" && !snapshot ? (
            <div className="muted-xs">{tr(lang, "正在读取平台额度…", "Loading platform quotas…")}</div>
          ) : status === "error" && !snapshot ? (
            <div className="quota-err-row">
              <span className="muted-xs">{error || tr(lang, "读取额度失败", "Failed to load quotas")}</span>
              <button type="button" className="btn-ghost-xs" onClick={onRefresh}>
                {tr(lang, "重试", "Retry")}
              </button>
            </div>
          ) : availableProviders.length === 0 &&
            transientFailedProviders.length === 0 &&
            !showClaudeSetupCard ? (
            <div className="muted-xs">
              {tr(
                lang,
                "暂未检测到平台额度（仅自动显示本机已接入的平台）",
                "No platform quotas detected yet (only platforms active on this machine are shown)"
              )}
            </div>
          ) : (
            <div className="quota-providers">
              {error && (
                <div className="quota-inline-err">
                  {tr(lang, `刷新失败：${error}`, `Refresh failed: ${error}`)}
                </div>
              )}
              {availableProviders.map((prov) => {
                const isClaude = prov.platform.trim().toLowerCase() === "claude";
                return (
                  <div key={prov.platform} className="quota-provider">
                    <div className="quota-provider-head">
                      <span className="quota-provider-title">
                        <span className="quota-provider-name">{prov.label}</span>
                        {prov.plan_type && <span className="quota-plan-tag">{prov.plan_type}</span>}
                      </span>
                      {isClaude && renderClaudeModControl()}
                    </div>
                    {isClaude && claudeModNotice && (
                      <div className="quota-mod-note">{claudeModNotice}</div>
                    )}
                    {isClaude && showClaudeModError && claudeMod?.error && (
                      <div className="quota-mod-err">{claudeMod.error}</div>
                    )}
                    {prov.groups.map((grp) => (
                      <div key={grp.id} className="quota-group">
                        {prov.groups.length > 1 && (
                          <div className="quota-group-name" title={grp.name}>
                            {grp.name}
                          </div>
                        )}
                        {grp.buckets.map((b) => {
                          const expired = isBucketExpired(b, effectiveNow);
                          const pct = clampPct(b.remaining_pct);
                          const lvl = expired ? "stale" : quotaLevel(pct);
                          const reset = formatResetCountdown(b.reset_time, effectiveNow, lang);
                          const estNote = b.estimated
                            ? tr(lang, "（窗口已重置，估计值）", " (window rolled over, estimated)")
                            : "";
                          return (
                            <div
                              key={b.id}
                              className="quota-bucket"
                              title={
                                expired
                                  ? tr(
                                      lang,
                                      `${grp.name} · ${b.label}: 已过重置时间（旧采样 ${pct.toFixed(1)}%，待刷新）`,
                                      `${grp.name} · ${shortWindowLabel(b, lang)}: Expired (last ${pct.toFixed(1)}%, refresh needed)`
                                    )
                                  : tr(
                                      lang,
                                      `${grp.name} · ${b.label}: 剩余 ${pct.toFixed(1)}%${reset ? `（${reset}）` : ""}${estNote}`,
                                      `${grp.name} · ${shortWindowLabel(b, lang)}: ${pct.toFixed(1)}% left${reset ? ` (${reset})` : ""}${estNote}`
                                    )
                              }
                            >
                              <div className="quota-bucket-top">
                                <span className="quota-win">{shortWindowLabel(b, lang)}</span>
                                <span className={`quota-pct lvl-${lvl}`}>
                                  {expired
                                    ? tr(lang, "已过期", "Expired")
                                    : `${b.estimated ? "~" : ""}${formatPct(pct)}`}
                                </span>
                                {reset && <span className="quota-reset">{reset}</span>}
                              </div>
                              <div className="usage-bar-track" aria-hidden="true">
                                <div
                                  className={`usage-bar-fill lvl-${lvl}`}
                                  style={{ width: `${expired ? 0 : pct}%` }}
                                />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    ))}
                  </div>
                );
              })}
              {transientFailedProviders.map((prov) => (
                <div key={`err-${prov.platform}`} className="quota-provider quota-provider-error">
                  <div className="quota-provider-head">
                    <span className="quota-provider-title">
                      <span className="quota-provider-name">{prov.label}</span>
                    </span>
                  </div>
                  <div className="quota-mod-err">{prov.error}</div>
                </div>
              ))}
              {showClaudeSetupCard && (
                <div className="quota-provider quota-provider-setup">
                  <div className="quota-provider-head">
                    <span className="quota-provider-title">
                      <span className="quota-provider-name">Claude</span>
                    </span>
                    {renderClaudeModControl()}
                  </div>
                  {claudeModNotice ? (
                    <div className="quota-mod-note">{claudeModNotice}</div>
                  ) : (
                    <div className="muted-xs">
                      {claudeMod?.installed && claudeMod?.enabled
                        ? tr(
                            lang,
                            "已接入 mod，新开的 Claude 会话对话后将自动显示额度。",
                            "Mod installed. Quotas will appear after your next Claude session turn."
                          )
                        : tr(
                            lang,
                            "安装 mod 后，本机 Claude 会话每轮自动同步 5h 与周额度。",
                            "Install the mod to auto-sync 5h and weekly Claude quotas each turn."
                          )}
                    </div>
                  )}
                  {showClaudeModError && claudeMod?.error && (
                    <div className="quota-mod-err">{claudeMod.error}</div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
