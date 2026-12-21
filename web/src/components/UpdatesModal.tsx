import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { tr, useLanguage, type Language } from "../i18n";
import type {
  LocalUpdatesResponse,
  RemoteUpdatesCheckResponse,
  UpdateCommitItem,
} from "../types";

function formatCommitDate(iso: string, lang: Language): string {
  try {
    const d = new Date(iso);
    if (!Number.isFinite(d.getTime())) return iso;
    return d.toLocaleDateString(lang === "en" ? "en-US" : "zh-CN", {
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso;
  }
}

function tagLabel(tag: string, lang: Language): string {
  switch (tag) {
    case "feature":
      return tr(lang, "新功能", "New");
    case "fix":
      return tr(lang, "修复", "Fix");
    case "docs":
      return tr(lang, "文档", "Docs");
    default:
      return tr(lang, "优化", "Improved");
  }
}

interface Props {
  open: boolean;
  initialLocal?: LocalUpdatesResponse | null;
  initialRemote?: RemoteUpdatesCheckResponse | null;
  triggerRef?: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
  onRemoteChecked?: (remote: RemoteUpdatesCheckResponse) => void;
}

export const UpdatesModal: React.FC<Props> = ({
  open,
  initialLocal = null,
  initialRemote = null,
  triggerRef,
  onClose,
  onRemoteChecked,
}) => {
  const lang = useLanguage();
  const [localData, setLocalData] = useState<LocalUpdatesResponse | null>(initialLocal);
  const [localLoading, setLocalLoading] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  const [remoteData, setRemoteData] = useState<RemoteUpdatesCheckResponse | null>(initialRemote);
  const [checking, setChecking] = useState(false);
  const [copiedPrompt, setCopiedPrompt] = useState(false);

  const panelRef = useRef<HTMLDivElement | null>(null);
  const localAbortRef = useRef<AbortController | null>(null);
  const remoteAbortRef = useRef<AbortController | null>(null);
  const prevOpenRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const onRemoteCheckedRef = useRef(onRemoteChecked);
  onRemoteCheckedRef.current = onRemoteChecked;

  const fetchLocal = useCallback(async () => {
    localAbortRef.current?.abort();
    const ac = new AbortController();
    localAbortRef.current = ac;
    setLocalLoading(true);
    setLocalError(null);
    try {
      const res = await api.getLocalUpdates(15, ac.signal);
      if (ac.signal.aborted) return;
      setLocalData(res);
      if (res.error) setLocalError(res.error);
    } catch (ex) {
      if (ac.signal.aborted) return;
      if (ex instanceof DOMException && ex.name === "AbortError") return;
      setLocalError(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (!ac.signal.aborted) setLocalLoading(false);
    }
  }, []);

  const runRemoteCheck = useCallback(async () => {
    remoteAbortRef.current?.abort();
    const ac = new AbortController();
    remoteAbortRef.current = ac;
    setChecking(true);
    try {
      const res = await api.checkRemoteUpdates(30, ac.signal);
      if (ac.signal.aborted) return;
      setRemoteData(res);
      onRemoteCheckedRef.current?.(res);
    } catch (ex) {
      if (ac.signal.aborted) return;
      if (ex instanceof DOMException && ex.name === "AbortError") return;
      setRemoteData({
        checked_at: new Date().toISOString(),
        remote_ref: localData?.remote_ref || null,
        remote_sha: null,
        ahead_count: 0,
        up_to_date: true,
        uninstalled: [],
        error: ex instanceof Error ? ex.message : String(ex),
      });
    } finally {
      if (!ac.signal.aborted) setChecking(false);
    }
  }, [localData?.remote_ref]);

  // Whenever opened: fetch local changelog immediately AND check remote updates in parallel
  useEffect(() => {
    if (!open) {
      localAbortRef.current?.abort();
      remoteAbortRef.current?.abort();
      return;
    }
    void fetchLocal();
    void runRemoteCheck();
    return () => {
      localAbortRef.current?.abort();
      remoteAbortRef.current?.abort();
    };
  }, [open, fetchLocal, runRemoteCheck]);

  // Escape & focus trap
  useEffect(() => {
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;
    if (open) {
      if (!wasOpen) {
        requestAnimationFrame(() => panelRef.current?.focus());
      }
      const onKeyDown = (e: KeyboardEvent) => {
        if (e.key === "Escape") {
          e.preventDefault();
          onCloseRef.current();
          return;
        }
        if (e.key === "Tab" && panelRef.current) {
          const panel = panelRef.current;
          const focusables = Array.from(
            panel.querySelectorAll<HTMLElement>(
              'button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'
            )
          );
          if (focusables.length === 0) return;
          const active = document.activeElement as HTMLElement | null;
          if (!active || !panel.contains(active)) {
            e.preventDefault();
            focusables[0].focus();
          } else if (e.shiftKey && active === focusables[0]) {
            e.preventDefault();
            focusables[focusables.length - 1].focus();
          } else if (!e.shiftKey && active === focusables[focusables.length - 1]) {
            e.preventDefault();
            focusables[0].focus();
          }
        }
      };
      window.addEventListener("keydown", onKeyDown);
      return () => window.removeEventListener("keydown", onKeyDown);
    }
    if (wasOpen && !open) {
      const trigger = triggerRef?.current;
      if (trigger && trigger.isConnected) {
        requestAnimationFrame(() => trigger.focus());
      }
    }
  }, [open, triggerRef]);

  if (!open) return null;

  const installedCommits = localData?.installed || [];
  const uninstalledCommits = remoteData?.uninstalled || [];
  const aheadCount = remoteData?.ahead_count || 0;
  const remoteRef = remoteData?.remote_ref || localData?.remote_ref || "origin/main";

  const copyUpdatePrompt = async () => {
    const promptText = tr(
      lang,
      `请帮我把 Crosstalk 仓库更新到最新 ${remoteRef}（远程领先 ${aheadCount} 个提交），跑完前后端测试后重新构建并重启本地服务。`,
      `Please update my Crosstalk repo to the latest ${remoteRef} (${aheadCount} new commit${aheadCount === 1 ? "" : "s"} ahead), run tests, rebuild, and restart the local server.`
    );
    try {
      await navigator.clipboard.writeText(promptText);
      setCopiedPrompt(true);
      setTimeout(() => setCopiedPrompt(false), 1800);
    } catch {
      window.prompt(tr(lang, "复制更新指令给 Agent：", "Copy prompt for your agent:"), promptText);
    }
  };

  const renderCommitCard = (c: UpdateCommitItem, isCurrentHead: boolean) => {
    const note = lang === "en" ? c.note_en : c.note_zh;
    const isUninstalled = !c.installed;
    return (
      <article
        key={`${isUninstalled ? "new" : "cur"}-${c.sha}`}
        className={`update-card ${isUninstalled ? "is-uninstalled" : "is-installed"}`}
        title={c.subject}
      >
        <div className="update-card-top">
          <div className="update-card-badges">
            {isUninstalled && (
              <span className="update-pill is-new">{tr(lang, "未安装", "NEW")}</span>
            )}
            <span className={`update-tag tag-${c.tag}`}>{tagLabel(c.tag, lang)}</span>
            {isCurrentHead && (
              <span className="update-pill is-current">{tr(lang, "当前版本", "Current")}</span>
            )}
          </div>
          <div className="update-card-meta">
            <code className="update-sha">{c.sha}</code>
            <time className="update-date" dateTime={c.date}>
              {formatCommitDate(c.date, lang)}
            </time>
          </div>
        </div>
        <p className="update-card-note">{note}</p>
      </article>
    );
  };

  const modal = (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        ref={panelRef}
        tabIndex={-1}
        className="modal-panel updates-panel"
        role="dialog"
        aria-modal="true"
        aria-label={tr(lang, "版本与更新", "Updates & Changelog")}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header updates-header">
          <div className="search-title-group">
            <h2 className="search-title-row">
              <svg
                className="updates-title-icon"
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.1"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M12 3l1.9 5.3L19 10l-5.1 1.7L12 17l-1.9-5.3L5 10l5.1-1.7L12 3z" />
              </svg>
              <span>{tr(lang, "更新动态", "Updates")}</span>
              {localData?.current_sha && (
                <code className="updates-head-badge">
                  {localData.branch ? `${localData.branch} · ` : ""}
                  {localData.current_sha}
                </code>
              )}
            </h2>
            <p className="modal-sub">
              {tr(
                lang,
                "查看当前已安装版本说明并检查远程仓库更新（不自动覆盖，由你的 Agent 执行更新）",
                "Recent human-readable updates & remote check (never auto-updates; let your agent pull)"
              )}
            </p>
          </div>
          <div className="row-gap">
            <button
              type="button"
              className="btn-ghost-xs"
              disabled={checking}
              onClick={() => void runRemoteCheck()}
            >
              {checking ? tr(lang, "检查中…", "Checking…") : tr(lang, "重新检查", "Check")}
            </button>
            <button type="button" className="btn-ghost-xs" onClick={onClose}>
              {tr(lang, "关闭", "Close")}
            </button>
          </div>
        </div>

        {/* Non-blocking remote update status banner */}
        <div
          className={[
            "updates-status-bar",
            checking
              ? "is-checking"
              : remoteData?.error
                ? "is-error"
                : aheadCount > 0
                  ? "is-ahead"
                  : remoteData
                    ? "is-latest"
                    : "is-checking",
          ].join(" ")}
          role="status"
          aria-live="polite"
        >
          {checking ? (
            <div className="updates-status-main">
              <span className="updates-spinner" aria-hidden="true" />
              <span>
                {tr(
                  lang,
                  `正在检查 ${remoteRef} 是否有新更新…`,
                  `Checking ${remoteRef} for new updates…`
                )}
              </span>
            </div>
          ) : remoteData?.error ? (
            <div className="updates-status-row">
              <span>
                {tr(
                  lang,
                  `无法连接远程仓库检查更新（${remoteData.error}）`,
                  `Could not check remote updates (${remoteData.error})`
                )}
              </span>
              <button type="button" className="btn-ghost-xs" onClick={() => void runRemoteCheck()}>
                {tr(lang, "重试", "Retry")}
              </button>
            </div>
          ) : aheadCount > 0 ? (
            <div className="updates-ahead-box">
              <div className="updates-status-row">
                <span className="updates-ahead-title">
                  {tr(
                    lang,
                    `发现 ${aheadCount} 个新提交领先当前版本（${remoteRef}）`,
                    `${aheadCount} new commit${aheadCount === 1 ? "" : "s"} ahead on ${remoteRef}`
                  )}
                </span>
                <button
                  type="button"
                  className="updates-copy-btn"
                  onClick={() => void copyUpdatePrompt()}
                >
                  {copiedPrompt
                    ? tr(lang, "✓ 已复制指令", "✓ Copied prompt")
                    : tr(lang, "复制更新指令给 Agent", "Copy agent update prompt")}
                </button>
              </div>
              <div className="updates-ahead-hint">
                {tr(
                  lang,
                  "为保证本地改动安全，这里不会自动更新；请复制指令或直接在你的 Agent 会话里让 Agent 拉取更新。",
                  "Auto-update is disabled to protect local work — ask your agent to pull and restart."
                )}
              </div>
            </div>
          ) : (
            <div className="updates-status-main">
              <span className="updates-check-ok" aria-hidden="true">
                ✓
              </span>
              <span>
                {tr(
                  lang,
                  `当前已是最新（已同步至 ${remoteRef}${remoteData?.remote_sha ? ` @ ${remoteData.remote_sha}` : ""}）`,
                  `Up to date with ${remoteRef}${remoteData?.remote_sha ? ` @ ${remoteData.remote_sha}` : ""}`
                )}
              </span>
            </div>
          )}
        </div>

        {/* Commits List: Uninstalled (distinct color) -> Installed (instantaneous) */}
        <div className="updates-list">
          {aheadCount > 0 && uninstalledCommits.length > 0 && (
            <section className="updates-section">
              <div className="updates-section-head is-uninstalled">
                <span>
                  {tr(
                    lang,
                    `可安装的新更新（${aheadCount}）`,
                    `Available Updates (${aheadCount})`
                  )}
                </span>
              </div>
              <div className="updates-cards">
                {uninstalledCommits.map((c) => renderCommitCard(c, false))}
              </div>
            </section>
          )}

          <section className="updates-section">
            <div className="updates-section-head">
              <span>{tr(lang, "当前版本与近期更新", "Installed & Recent Changes")}</span>
            </div>
            {localLoading && installedCommits.length === 0 ? (
              <div className="reports-empty">{tr(lang, "正在读取当前版本更新日志…", "Loading local changelog…")}</div>
            ) : localError && installedCommits.length === 0 ? (
              <div className="reports-empty">
                <div className="alert-err">{localError}</div>
              </div>
            ) : installedCommits.length === 0 ? (
              <div className="reports-empty">
                {tr(lang, "暂无可展示的提交记录", "No commit history available")}
              </div>
            ) : (
              <div className="updates-cards">
                {installedCommits.map((c, idx) => renderCommitCard(c, idx === 0))}
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(modal, document.body) : modal;
};
