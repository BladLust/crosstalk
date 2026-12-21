import React, { useEffect, useRef, useState } from "react";
import type { QuotaSnapshot } from "../types";
import {
  clampPct,
  formatPct,
  formatQuotaCollapsedSummary,
  formatResetCountdown,
  isBucketExpired,
  quotaLevel,
  shortWindowLabel,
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

  const effectiveNow = nowMs ?? Date.now();
  const availableProviders = (snapshot?.providers || []).filter(
    (p) => p.available && p.groups.length > 0
  );
  const collapsedSummary = formatQuotaCollapsedSummary(snapshot, effectiveNow);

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
          <span>Token 额度</span>
          {collapsed && collapsedSummary && (
            <span className="quota-summary-pill">{collapsedSummary}</span>
          )}
          {collapsed && !collapsedSummary && error && (
            <span className="quota-summary-pill lvl-low">读取失败</span>
          )}
        </button>
        <button
          type="button"
          className="btn-ghost-xs quota-refresh-btn"
          disabled={refreshing}
          onClick={onRefresh}
          title="立即刷新平台额度与本地会话上下文"
          aria-label="刷新 Token 额度"
        >
          {refreshing ? "…" : "刷新"}
        </button>
      </div>

      {!collapsed && (
        <div className="quota-body">
          {status === "loading" && !snapshot ? (
            <div className="muted-xs">正在读取平台额度…</div>
          ) : status === "error" && !snapshot ? (
            <div className="quota-err-row">
              <span className="muted-xs">{error || "读取额度失败"}</span>
              <button type="button" className="btn-ghost-xs" onClick={onRefresh}>
                重试
              </button>
            </div>
          ) : availableProviders.length === 0 ? (
            <div className="muted-xs">
              未检测到本地平台额度（支持 agy CLI 与本地 Codex 会话）
            </div>
          ) : (
            <div className="quota-providers">
              {error && <div className="quota-inline-err">刷新失败：{error}</div>}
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
                        const reset = formatResetCountdown(b.reset_time, effectiveNow);
                        return (
                          <div
                            key={b.id}
                            className="quota-bucket"
                            title={
                              expired
                                ? `${grp.name} · ${b.label}: 已过重置时间（旧采样 ${pct.toFixed(1)}%，待刷新）`
                                : `${grp.name} · ${b.label}: 剩余 ${pct.toFixed(1)}%${reset ? `（${reset}）` : ""}`
                            }
                          >
                            <div className="quota-bucket-top">
                              <span className="quota-win">{shortWindowLabel(b)}</span>
                              <span className={`quota-pct lvl-${lvl}`}>
                                {expired ? "已过期" : formatPct(pct)}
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
