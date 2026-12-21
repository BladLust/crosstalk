import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { tr, useLanguage } from "../i18n";
import type { RoomReportItem } from "../types";
import { handleColor } from "./MessageItem";

function formatSize(bytes: number | null): string {
  if (bytes == null) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDateTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleString([], {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

interface Props {
  open: boolean;
  room: string;
  humanName: string;
  refreshSignal: number;
  triggerRef?: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
  onJumpToMessage: (seq: number) => void;
}

export const ReportsDrawer: React.FC<Props> = ({
  open,
  room,
  humanName,
  refreshSignal,
  triggerRef,
  onClose,
  onJumpToMessage,
}) => {
  const lang = useLanguage();
  const [reports, setReports] = useState<RoomReportItem[]>([]);
  const [totalCount, setTotalCount] = useState<number>(0);
  const [senders, setSenders] = useState<string[]>([]);
  const [status, setStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [error, setError] = useState<string | null>(null);

  const [onlyMentionsHuman, setOnlyMentionsHuman] = useState(false);
  const [includeAllFiles, setIncludeAllFiles] = useState(false);
  const [senderFilter, setSenderFilter] = useState("");
  const [query, setQuery] = useState("");
  const [copiedPath, setCopiedPath] = useState<string | null>(null);

  const panelRef = useRef<HTMLDivElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const reqSeqRef = useRef(0);
  const prevOpenRef = useRef(false);
  const jumpedRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const fetchReports = useCallback(async () => {
    if (!room) return;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const seq = ++reqSeqRef.current;

    setStatus("loading");
    setError(null);
    try {
      const res = await api.listReports(
        room,
        {
          only_mentions_human: onlyMentionsHuman,
          sender: senderFilter || undefined,
          include_all_files: includeAllFiles,
          q: query.trim() || undefined,
        },
        ac.signal
      );
      if (seq !== reqSeqRef.current || ac.signal.aborted) return;
      if (
        senderFilter &&
        !res.senders.some((s) => s.toLowerCase() === senderFilter.toLowerCase())
      ) {
        setSenders(res.senders);
        setTotalCount(res.total_count);
        setSenderFilter("");
        return;
      }
      setReports(res.reports);
      setTotalCount(res.total_count);
      setSenders(res.senders);
      setStatus("ready");
    } catch (ex) {
      if (seq !== reqSeqRef.current || ac.signal.aborted) return;
      if (ex instanceof DOMException && ex.name === "AbortError") return;
      setError(ex instanceof Error ? ex.message : String(ex));
      setStatus("error");
    }
  }, [room, onlyMentionsHuman, senderFilter, includeAllFiles, query]);

  useEffect(() => {
    if (!open || !room) {
      abortRef.current?.abort();
      return;
    }
    const timer = window.setTimeout(() => {
      void fetchReports();
    }, query ? 150 : 0);
    return () => {
      window.clearTimeout(timer);
      abortRef.current?.abort();
    };
  }, [open, room, refreshSignal, fetchReports, query]);

  // Focus management & Tab trap while open (never steal focus on SSE re-renders)
  useEffect(() => {
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;

    if (open) {
      if (!wasOpen) {
        jumpedRef.current = false;
        requestAnimationFrame(() => {
          (searchRef.current || panelRef.current)?.focus();
        });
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
              'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'
            )
          );
          if (focusables.length === 0) {
            e.preventDefault();
            return;
          }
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

    if (wasOpen && !open && !jumpedRef.current) {
      const trigger = triggerRef?.current;
      if (trigger && trigger.isConnected) {
        requestAnimationFrame(() => trigger.focus());
      }
    }
  }, [open, triggerRef]);

  if (!open) return null;

  const hasActiveFilters = Boolean(onlyMentionsHuman || senderFilter || query.trim() || includeAllFiles);

  const resetFilters = () => {
    setOnlyMentionsHuman(false);
    setIncludeAllFiles(false);
    setSenderFilter("");
    setQuery("");
  };

  const copyPath = async (p: string) => {
    try {
      await navigator.clipboard.writeText(p);
      setCopiedPath(p);
      setTimeout(() => setCopiedPath((cur) => (cur === p ? null : cur)), 1500);
    } catch {
      window.prompt(tr(lang, "复制报告路径：", "Copy report path:"), p);
    }
  };

  const modal = (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        ref={panelRef}
        tabIndex={-1}
        className="modal-panel reports-panel"
        role="dialog"
        aria-modal="true"
        aria-label={tr(lang, `#${room} 报告汇总`, `#${room} Reports`)}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header reports-header">
          <div>
            <h2>{tr(lang, `#${room} 报告汇总`, `#${room} Reports`)}</h2>
            <p className="modal-sub">
              {status === "ready"
                ? tr(
                    lang,
                    `显示 ${reports.length} 份（房间全历史共 ${totalCount} 份${includeAllFiles ? "文件" : "报告"}）`,
                    `Showing ${reports.length} of ${totalCount} ${includeAllFiles ? "files" : "reports"} in room history`
                  )
                : tr(
                    lang,
                    "汇总 Agent 在本房间全历史中发送的报告与文件",
                    "All reports and files shared by agents in this room"
                  )}
            </p>
          </div>
          <div className="row-gap">
            <button
              type="button"
              className="btn-ghost-xs"
              disabled={status === "loading"}
              onClick={() => void fetchReports()}
            >
              {tr(lang, "刷新", "Refresh")}
            </button>
            <button type="button" className="btn-ghost-xs" onClick={onClose}>
              {tr(lang, "关闭", "Close")}
            </button>
          </div>
        </div>

        <div className="reports-filters">
          <input
            ref={searchRef}
            type="search"
            className="input-sm reports-search"
            placeholder={tr(lang, "搜索文件名、摘要或路径…", "Search filename, excerpt, or path…")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label={tr(lang, "搜索报告", "Search reports")}
          />
          <div className="reports-filter-row">
            <button
              type="button"
              className={`filter-chip ${onlyMentionsHuman ? "active" : ""}`}
              aria-pressed={onlyMentionsHuman}
              onClick={() => setOnlyMentionsHuman((v) => !v)}
            >
              {tr(lang, `仅看 @${humanName}`, `@${humanName} only`)}
            </button>
            <button
              type="button"
              className={`filter-chip ${includeAllFiles ? "active" : ""}`}
              aria-pressed={includeAllFiles}
              onClick={() => setIncludeAllFiles((v) => !v)}
            >
              {tr(lang, "全部文件", "All files")}
            </button>
            <select
              className="input-sm reports-sender-select"
              aria-label={tr(lang, "按发送者筛选", "Filter by sender")}
              value={senderFilter}
              onChange={(e) => setSenderFilter(e.target.value)}
            >
              <option value="">{tr(lang, "全部 Agent", "All agents")}</option>
              {senders.map((s) => (
                <option key={s} value={s}>
                  @{s}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="reports-list">
          {status === "loading" && reports.length === 0 ? (
            <div className="reports-empty">{tr(lang, "正在加载报告汇总…", "Loading reports…")}</div>
          ) : status === "error" ? (
            <div className="reports-empty">
              <div className="alert-err">{error || tr(lang, "加载报告失败", "Failed to load reports")}</div>
              <button
                type="button"
                className="btn-primary-xs"
                onClick={() => void fetchReports()}
              >
                {tr(lang, "重试", "Retry")}
              </button>
            </div>
          ) : reports.length === 0 ? (
            <div className="reports-empty">
              <div>
                {totalCount === 0
                  ? tr(
                      lang,
                      `Agent 尚未在 #${room} 发送过${includeAllFiles ? "文件" : "报告"}`,
                      `No ${includeAllFiles ? "files" : "reports"} shared by agents in #${room} yet`
                    )
                  : tr(lang, "当前筛选条件下没有匹配的报告", "No reports match the current filters")}
              </div>
              {hasActiveFilters && (
                <button type="button" className="btn-ghost-xs" onClick={resetFilters}>
                  {tr(lang, "重置筛选", "Reset filters")}
                </button>
              )}
            </div>
          ) : (
            reports.map((r) => (
              <article key={r.path} className="report-card">
                <div className="report-card-top">
                  <div className="report-title-wrap">
                    {r.previewable ? (
                      <a
                        className="report-title report-title-link"
                        href={api.markdownUrl(r.path)}
                        target="_blank"
                        rel="noopener noreferrer"
                        title={r.path}
                      >
                        {r.name}
                      </a>
                    ) : (
                      <span className="report-title" title={r.path}>
                        {r.name}
                      </span>
                    )}
                    {r.mentions_human && (
                      <span className="mention-pill mention-human">@{humanName}</span>
                    )}
                    {!r.exists && (
                      <span className="report-missing-tag">{tr(lang, "文件不存在", "Missing")}</span>
                    )}
                  </div>
                  {r.size != null && <span className="file-chip-size">{formatSize(r.size)}</span>}
                </div>

                <div className="report-meta">
                  <span className="report-sender">
                    <span
                      className="agent-dot"
                      style={{ backgroundColor: handleColor(r.latest_sender_handle) }}
                    />
                    @{r.latest_sender_handle}
                    {r.senders.length > 1 && (
                      <span className="report-meta-muted">
                        {tr(lang, `等 ${r.senders.length} 位`, `+${r.senders.length - 1}`)}
                      </span>
                    )}
                  </span>
                  <span className="report-meta-muted">#{r.latest_seq}</span>
                  <time className="report-meta-muted" dateTime={r.latest_created_at}>
                    {formatDateTime(r.latest_created_at)}
                  </time>
                  {r.mention_count > 1 && (
                    <span className="report-meta-muted">
                      {tr(lang, `引用 ${r.mention_count} 次`, `${r.mention_count} refs`)}
                    </span>
                  )}
                </div>

                {r.latest_excerpt && <p className="report-excerpt">{r.latest_excerpt}</p>}

                <div className="report-actions">
                  {r.previewable && (
                    <a
                      className="chip-btn"
                      href={api.markdownUrl(r.path)}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {tr(lang, "排版预览", "Preview")}
                    </a>
                  )}
                  {r.servable && (
                    <a
                      className="chip-btn"
                      href={api.fileRawUrl(r.path)}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {r.previewable ? tr(lang, "原文", "Raw") : tr(lang, "打开", "Open")}
                    </a>
                  )}
                  <button
                    type="button"
                    className="chip-btn"
                    onClick={() => {
                      jumpedRef.current = true;
                      onClose();
                      onJumpToMessage(r.latest_seq);
                    }}
                  >
                    {tr(lang, `跳至 #${r.latest_seq}`, `Jump #${r.latest_seq}`)}
                  </button>
                  <button
                    type="button"
                    className="chip-btn"
                    onClick={() => void copyPath(r.path)}
                  >
                    {copiedPath === r.path ? tr(lang, "已复制", "Copied") : tr(lang, "复制路径", "Copy path")}
                  </button>
                </div>
              </article>
            ))
          )}
        </div>
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(modal, document.body) : modal;
};
