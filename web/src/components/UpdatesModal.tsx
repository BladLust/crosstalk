import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { tr, useLanguage, type Language } from "../i18n";
import type {
  ApplyUpdatesResponse,
  LocalUpdatesResponse,
  RemoteUpdatesCheckResponse,
  UpdateCommitItem,
} from "../types";
import { isEscapeDismissKey } from "./PasswordPromptModal";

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
  initialApplyResult?: ApplyUpdatesResponse | null;
  humanName?: string;
  authConfigured?: boolean;
  canUseTouchId?: boolean;
  triggerRef?: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
  onOpenSecurity?: () => void;
  onRemoteChecked?: (remote: RemoteUpdatesCheckResponse) => void;
  onApplyUpdateWithTouchId?: () => Promise<ApplyUpdatesResponse | "fallback_password" | null>;
  onApplyUpdateWithPassword?: (password: string) => Promise<ApplyUpdatesResponse>;
}

export const UpdatesModal: React.FC<Props> = ({
  open,
  initialLocal = null,
  initialRemote = null,
  initialApplyResult = null,
  humanName = "Human",
  authConfigured = false,
  canUseTouchId = false,
  triggerRef,
  onClose,
  onOpenSecurity,
  onRemoteChecked,
  onApplyUpdateWithTouchId,
  onApplyUpdateWithPassword,
}) => {
  const lang = useLanguage();
  const [localData, setLocalData] = useState<LocalUpdatesResponse | null>(initialLocal);
  const [localLoading, setLocalLoading] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  const [remoteData, setRemoteData] = useState<RemoteUpdatesCheckResponse | null>(initialRemote);
  const [checking, setChecking] = useState(false);
  const [copiedPrompt, setCopiedPrompt] = useState(false);
  const [applying, setApplying] = useState(false);
  const [applyResult, setApplyResult] = useState<ApplyUpdatesResponse | null>(initialApplyResult);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [pwBoxOpen, setPwBoxOpen] = useState(false);
  const [pwInput, setPwInput] = useState("");
  const [pwNote, setPwNote] = useState<string | null>(null);

  const panelRef = useRef<HTMLDivElement | null>(null);
  const pwInputRef = useRef<HTMLInputElement | null>(null);
  const pwBoxOpenRef = useRef(false);
  pwBoxOpenRef.current = pwBoxOpen;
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
        setApplyError(null);
        setPwBoxOpen(false);
        setPwInput("");
        setPwNote(null);
        if (!initialApplyResult) {
          setApplyResult(null);
        }
        requestAnimationFrame(() => panelRef.current?.focus());
      }
      const onKeyDown = (e: KeyboardEvent) => {
        if (isEscapeDismissKey(e)) {
          e.preventDefault();
          e.stopPropagation();
          if (pwBoxOpenRef.current) {
            setPwBoxOpen(false);
            setPwInput("");
            setPwNote(null);
            setApplyError(null);
            panelRef.current?.focus();
          } else {
            onCloseRef.current();
          }
          return;
        }
        if (e.key === "Tab" && panelRef.current) {
          const panel = panelRef.current;
          const focusables = Array.from(
            panel.querySelectorAll<HTMLElement>(
              'button:not([disabled]), input:not([disabled]):not([hidden]), a[href], [tabindex]:not([tabindex="-1"])'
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
      window.addEventListener("keydown", onKeyDown, true);
      return () => window.removeEventListener("keydown", onKeyDown, true);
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
  const canApplyUpdate = remoteData?.can_apply !== false;
  const blockReason =
    lang === "en"
      ? remoteData?.apply_block_reason_en || null
      : remoteData?.apply_block_reason_zh || remoteData?.apply_block_reason_en || null;

  const finalizeApplyResult = (res: ApplyUpdatesResponse) => {
    setApplyResult(res);
    if (!res.ok) {
      setApplyError(lang === "en" ? res.error || "Update failed" : res.error_zh || res.error || "更新失败");
      return;
    }
    setApplyError(null);
    setPwBoxOpen(false);
    setPwInput("");
    setPwNote(null);
    const updatedRemote: RemoteUpdatesCheckResponse = {
      checked_at: new Date().toISOString(),
      remote_ref: res.remote_ref || remoteRef,
      remote_sha: res.current_sha,
      ahead_count: 0,
      up_to_date: true,
      can_apply: false,
      uninstalled: [],
      error: null,
    };
    setRemoteData(updatedRemote);
    onRemoteCheckedRef.current?.(updatedRemote);
    void fetchLocal();
  };

  const openInlinePasswordBox = (note: string | null = null) => {
    setApplyError(null);
    setPwNote(note);
    setPwInput("");
    setPwBoxOpen(true);
    requestAnimationFrame(() => pwInputRef.current?.focus());
  };

  const handleTouchIdApply = async () => {
    if (applying || !onApplyUpdateWithTouchId) return;
    if (!authConfigured) {
      onClose();
      onOpenSecurity?.();
      return;
    }
    setApplying(true);
    setApplyError(null);
    try {
      const outcome = await onApplyUpdateWithTouchId();
      if (outcome === "fallback_password") {
        openInlinePasswordBox(
          tr(
            lang,
            "Touch ID 已取消或暂不可用，可输入密码完成安全更新。",
            "Touch ID unavailable or cancelled — enter your password to update."
          )
        );
        return;
      }
      if (outcome) {
        finalizeApplyResult(outcome);
      }
    } catch (ex) {
      setApplyError(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setApplying(false);
    }
  };

  const handlePasswordApplySubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (applying || !pwInput || !onApplyUpdateWithPassword) return;
    setApplying(true);
    setApplyError(null);
    try {
      const res = await onApplyUpdateWithPassword(pwInput);
      finalizeApplyResult(res);
    } catch (ex) {
      setApplyError(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setApplying(false);
    }
  };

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
                "每日首次打开自动检查更新；不会后台静默拉取，可经身份验证后安全快进更新或复制指令给 Agent",
                "Auto-checks once per day; never pulls silently — verify to fast-forward safely or ask your agent"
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
            applying || checking
              ? "is-checking"
              : applyResult?.ok && applyResult.updated
                ? "is-latest"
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
          {applying ? (
            <div className="updates-status-main">
              <span className="updates-spinner" aria-hidden="true" />
              <span>
                {tr(
                  lang,
                  `正在安全拉取 ${remoteRef} 并按需重建前端…`,
                  `Fast-forwarding ${remoteRef} and rebuilding assets if needed…`
                )}
              </span>
            </div>
          ) : applyResult?.ok && applyResult.updated ? (
            <div className="updates-ahead-box">
              <div className="updates-status-row">
                <div className="updates-status-main">
                  <span className="updates-check-ok" aria-hidden="true">
                    ✓
                  </span>
                  <span>
                    {tr(
                      lang,
                      `已安全更新 ${applyResult.commits_applied} 个提交（${applyResult.previous_sha} → ${applyResult.current_sha}）`,
                      `Updated ${applyResult.commits_applied} commit${applyResult.commits_applied === 1 ? "" : "s"} (${applyResult.previous_sha} → ${applyResult.current_sha})`
                    )}
                  </span>
                </div>
                {!applyResult.restart_required && (!applyResult.web_changed || applyResult.web_rebuilt) && (
                  <button
                    type="button"
                    className="btn-primary-xs"
                    onClick={() => window.location.reload()}
                  >
                    {tr(lang, "立即刷新", "Reload now")}
                  </button>
                )}
              </div>
              <div className="updates-ahead-hint">
                {applyResult.restart_required
                  ? tr(
                      lang,
                      `包含后端改动${applyResult.deps_changed ? "（含依赖变化，建议先运行 uv sync）" : ""}，请重启 chatroom serve 后刷新页面。`,
                      `Backend files changed${applyResult.deps_changed ? " (dependencies updated — run uv sync)" : ""}: restart chatroom serve, then reload this page.`
                    )
                  : applyResult.web_rebuilt
                    ? tr(
                        lang,
                        "前端资源已自动重新构建，刷新页面即可使用新版本。",
                        "Web bundle rebuilt automatically — reload to use the new version."
                      )
                    : applyResult.web_changed && applyResult.build_error
                      ? tr(
                          lang,
                          "仓库代码已快进更新，但前端未能自动重建，请手动执行 `cd web && npm run build` 后刷新页面。",
                          "Git fast-forward succeeded, but web rebuild did not complete — run `cd web && npm run build` and reload."
                        )
                      : tr(
                          lang,
                          "代码已同步完成。",
                          "Repository updated cleanly."
                        )}
              </div>
              {applyResult.build_error && (
                <div className="updates-apply-err">{applyResult.build_error}</div>
              )}
            </div>
          ) : checking ? (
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
                <div className="updates-ahead-actions">
                  {canApplyUpdate && (onApplyUpdateWithTouchId || onApplyUpdateWithPassword) && (
                    <>
                      {canUseTouchId && onApplyUpdateWithTouchId ? (
                        <button
                          type="button"
                          className="updates-apply-btn"
                          disabled={applying}
                          onClick={() => void handleTouchIdApply()}
                        >
                          {tr(lang, "Touch ID 一键更新", "Touch ID Update")}
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="updates-apply-btn"
                          disabled={applying}
                          onClick={() => {
                            if (!authConfigured) {
                              onClose();
                              onOpenSecurity?.();
                              return;
                            }
                            openInlinePasswordBox(null);
                          }}
                        >
                          {authConfigured
                            ? tr(lang, "验证并更新", "Verify & Update")
                            : tr(lang, "先设置密码", "Set password")}
                        </button>
                      )}
                      {canUseTouchId && onApplyUpdateWithPassword && (
                        <button
                          type="button"
                          className="updates-copy-btn"
                          disabled={applying}
                          onClick={() => openInlinePasswordBox(null)}
                        >
                          {tr(lang, "密码更新", "Password")}
                        </button>
                      )}
                    </>
                  )}
                  <button
                    type="button"
                    className="updates-copy-btn"
                    onClick={() => void copyUpdatePrompt()}
                  >
                    {copiedPrompt
                      ? tr(lang, "✓ 已复制指令", "✓ Copied prompt")
                      : tr(lang, "复制更新指令给 Agent", "Copy agent prompt")}
                  </button>
                </div>
              </div>
              {pwBoxOpen && (
                <form className="updates-pw-form" onSubmit={(e) => void handlePasswordApplySubmit(e)}>
                  {pwNote && <div className="updates-ahead-hint">{pwNote}</div>}
                  <div className="updates-pw-row">
                    <input
                      type="text"
                      name="username"
                      autoComplete="username"
                      value={humanName}
                      readOnly
                      hidden
                    />
                    <input
                      ref={pwInputRef}
                      type="password"
                      name="password"
                      autoComplete="current-password"
                      className="input-sm updates-pw-input"
                      placeholder={tr(
                        lang,
                        `输入 ${humanName} 密码确认执行快进更新`,
                        `Enter ${humanName} password to apply fast-forward update`
                      )}
                      value={pwInput}
                      onChange={(e) => {
                        setPwInput(e.target.value);
                        if (applyError) setApplyError(null);
                      }}
                      required
                    />
                    <button
                      type="submit"
                      className="updates-apply-btn"
                      disabled={applying || !pwInput}
                    >
                      {tr(lang, "确认更新", "Apply")}
                    </button>
                    <button
                      type="button"
                      className="btn-ghost-xs"
                      onClick={() => {
                        setPwBoxOpen(false);
                        setPwInput("");
                        setPwNote(null);
                        setApplyError(null);
                      }}
                    >
                      {tr(lang, "取消", "Cancel")}
                    </button>
                  </div>
                </form>
              )}
              {applyError && <div className="updates-apply-err">{applyError}</div>}
              <div className="updates-ahead-hint">
                {!canApplyUpdate && blockReason
                  ? blockReason
                  : tr(
                      lang,
                      "仅在干净的发布分支严格快进更新，不后台静默拉取；如含后端改动，更新后按提示重启服务即可。",
                      "Runs a strict fast-forward only on a clean release branch (never pulls silently)."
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
