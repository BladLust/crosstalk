import React, { useEffect, useRef, useState } from "react";
import { tr, useLanguage } from "../i18n";
import type { QuotaSnapshot } from "../types";
import {
  clampPct,
  extractWeeklyRingQuotas,
  formatPct,
  formatResetCountdown,
  isBucketExpired,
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
}

const RING_RADIUS = 11;
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

const ProviderCenterLogo: React.FC<{ platform: WeeklyRingPlatform }> = ({ platform }) => {
  if (platform === "claude") {
    // Claude / Anthropic starburst mark centered in 28x28 ring
    return (
      <g
        className="quota-ring-logo logo-claude"
        transform="translate(14 14)"
        stroke="currentColor"
        strokeWidth="1.55"
        strokeLinecap="round"
      >
        <line x1="0" y1="-5.2" x2="0" y2="5.2" />
        <line x1="-5.2" y1="0" x2="5.2" y2="0" />
        <line x1="-3.7" y1="-3.7" x2="3.7" y2="3.7" />
        <line x1="3.7" y1="-3.7" x2="-3.7" y2="3.7" />
        <circle cx="0" cy="0" r="1.4" fill="currentColor" stroke="none" />
      </g>
    );
  }
  if (platform === "codex") {
    // OpenAI / Codex hexagonal knot mark centered in 28x28 ring
    return (
      <g
        className="quota-ring-logo logo-codex"
        transform="translate(14 14) scale(0.46)"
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
  // Gemini / Antigravity four-point sparkle star centered in 28x28 ring
  return (
    <path
      className="quota-ring-logo logo-antigravity"
      d="M14 8.2 C14 11.4 16.6 14 19.8 14 C16.6 14 14 16.6 14 19.8 C14 16.6 11.4 14 8.2 14 C11.4 14 14 11.4 14 8.2 Z"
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
  const weeklyRings = extractWeeklyRingQuotas(snapshot, effectiveNow, lang);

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
          <span className="quota-rings" aria-label={tr(lang, "三平台周额度概览", "Weekly quota overview")}>
            {weeklyRings.map((ring) => {
              const offset = RING_CIRCUMFERENCE * (1 - ring.pct / 100);
              return (
                <span
                  key={ring.platform}
                  className={`quota-ring lvl-${ring.level} ${ring.available ? "is-available" : "is-unavailable"}`}
                  data-provider={ring.platform}
                  title={ring.title}
                  aria-label={ring.title}
                >
                  <svg width="26" height="26" viewBox="0 0 28 28" aria-hidden="true">
                    <circle
                      className="quota-ring-track"
                      cx="14"
                      cy="14"
                      r={RING_RADIUS}
                      fill="none"
                      strokeWidth="2.5"
                    />
                    {ring.available && ring.pct > 0 && (
                      <circle
                        className={`quota-ring-arc lvl-${ring.level}`}
                        cx="14"
                        cy="14"
                        r={RING_RADIUS}
                        fill="none"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                        strokeDasharray={RING_CIRCUMFERENCE}
                        strokeDashoffset={offset}
                        transform="rotate(-90 14 14)"
                      />
                    )}
                    <ProviderCenterLogo platform={ring.platform} />
                  </svg>
                </span>
              );
            })}
          </span>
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
          ) : availableProviders.length === 0 ? (
            <div className="muted-xs">
              {tr(
                lang,
                "未检测到平台额度（支持 Claude 上报、Codex 会话与 agy CLI）",
                "No platform quotas detected (Claude report, Codex sessions, agy CLI)"
              )}
            </div>
          ) : (
            <div className="quota-providers">
              {error && (
                <div className="quota-inline-err">
                  {tr(lang, `刷新失败：${error}`, `Refresh failed: ${error}`)}
                </div>
              )}
              {availableProviders.map((prov) => (
                <div key={prov.platform} className="quota-provider">
                  <div className="quota-provider-head">
                    <span className="quota-provider-name">{prov.label}</span>
                    {prov.plan_type && <span className="quota-plan-tag">{prov.plan_type}</span>}
                  </div>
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
                                    `${grp.name} · ${b.label}: 剩余 ${pct.toFixed(1)}%${reset ? `（${reset}）` : ""}`,
                                    `${grp.name} · ${shortWindowLabel(b, lang)}: ${pct.toFixed(1)}% left${reset ? ` (${reset})` : ""}`
                                  )
                            }
                          >
                            <div className="quota-bucket-top">
                              <span className="quota-win">{shortWindowLabel(b, lang)}</span>
                              <span className={`quota-pct lvl-${lvl}`}>
                                {expired ? tr(lang, "已过期", "Expired") : formatPct(pct)}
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
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
