import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { tr, useLanguage } from "../i18n";
import {
  buildCalendarMonthGrid,
  formatMonthTitle,
  getLocalTodayIso,
  parseIsoDate,
  shiftYearMonth,
  splitHighlightSegments,
  weekdayLabels,
} from "../searchHelpers";
import type { RoomCalendarDay, RoomReportItem, RoomSearchResultItem } from "../types";
import { handleColor } from "./MessageItem";

export type SearchTab = "chat" | "file" | "date";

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
      year: "numeric",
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
  initialTab?: SearchTab;
  room: string;
  humanName: string;
  refreshSignal: number;
  triggerRef?: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
  onJumpToMessage: (seq: number) => void;
}

export const SearchDrawer: React.FC<Props> = ({
  open,
  initialTab = "chat",
  room,
  humanName,
  refreshSignal,
  triggerRef,
  onClose,
  onJumpToMessage,
}) => {
  const lang = useLanguage();
  const [activeTab, setActiveTab] = useState<SearchTab>(initialTab);

  // Chat tab state
  const [chatQuery, setChatQuery] = useState("");
  const [chatSender, setChatSender] = useState("");
  const [chatSenders, setChatSenders] = useState<string[]>([]);
  const [chatResults, setChatResults] = useState<RoomSearchResultItem[]>([]);
  const [chatTotal, setChatTotal] = useState(0);
  const [chatStatus, setChatStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [chatError, setChatError] = useState<string | null>(null);

  // File / reports tab state (defaults to showing all reports like 报告汇总)
  const [reports, setReports] = useState<RoomReportItem[]>([]);
  const [reportsTotalCount, setReportsTotalCount] = useState<number>(0);
  const [reportSenders, setReportSenders] = useState<string[]>([]);
  const [reportsStatus, setReportsStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [reportsError, setReportsError] = useState<string | null>(null);
  const [onlyMentionsHuman, setOnlyMentionsHuman] = useState(false);
  const [includeAllFiles, setIncludeAllFiles] = useState(false);
  const [reportSenderFilter, setReportSenderFilter] = useState("");
  const [fileQuery, setFileQuery] = useState("");
  const [copiedPath, setCopiedPath] = useState<string | null>(null);

  // Date / calendar tab state
  const nowDate = useMemo(() => new Date(), []);
  const todayIso = useMemo(() => getLocalTodayIso(nowDate), [nowDate]);
  const [calDays, setCalDays] = useState<RoomCalendarDay[]>([]);
  const [calTotalMsgs, setCalTotalMsgs] = useState(0);
  const [calLastDate, setCalLastDate] = useState<string | null>(null);
  const [calStatus, setCalStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [calError, setCalError] = useState<string | null>(null);
  const [calView, setCalView] = useState<{ year: number; monthIndex: number }>(() => ({
    year: nowDate.getFullYear(),
    monthIndex: nowDate.getMonth(),
  }));
  const [calUserNavigated, setCalUserNavigated] = useState(false);
  const [hoveredDay, setHoveredDay] = useState<RoomCalendarDay | null>(null);

  const panelRef = useRef<HTMLDivElement | null>(null);
  const chatInputRef = useRef<HTMLInputElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const chatAbortRef = useRef<AbortController | null>(null);
  const chatReqSeqRef = useRef(0);
  const reportsAbortRef = useRef<AbortController | null>(null);
  const reportsReqSeqRef = useRef(0);
  const calAbortRef = useRef<AbortController | null>(null);
  const calReqSeqRef = useRef(0);
  const prevOpenRef = useRef(false);
  const jumpedRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // Sync active tab when modal opens
  useEffect(() => {
    if (open && !prevOpenRef.current) {
      setActiveTab(initialTab);
      setCalUserNavigated(false);
      setHoveredDay(null);
    }
  }, [open, initialTab]);

  // Fetch chat search results dynamically
  const fetchChatSearch = useCallback(async () => {
    if (!room) return;
    chatAbortRef.current?.abort();
    const ac = new AbortController();
    chatAbortRef.current = ac;
    const seq = ++chatReqSeqRef.current;

    setChatStatus("loading");
    setChatError(null);
    try {
      const res = await api.searchRoom(
        room,
        {
          q: chatQuery.trim() || undefined,
          sender: chatSender || undefined,
          limit: 80,
        },
        ac.signal
      );
      if (seq !== chatReqSeqRef.current || ac.signal.aborted) return;
      if (
        chatSender &&
        !res.senders.some((s) => s.toLowerCase() === chatSender.toLowerCase())
      ) {
        setChatSenders(res.senders);
        setChatSender("");
        return;
      }
      setChatSenders(res.senders);
      setChatResults(res.results);
      setChatTotal(res.total_matches);
      setChatStatus("ready");
    } catch (ex) {
      if (seq !== chatReqSeqRef.current || ac.signal.aborted) return;
      if (ex instanceof DOMException && ex.name === "AbortError") return;
      setChatError(ex instanceof Error ? ex.message : String(ex));
      setChatStatus("error");
    }
  }, [room, chatQuery, chatSender]);

  useEffect(() => {
    if (!open || !room || activeTab !== "chat") {
      chatAbortRef.current?.abort();
      return;
    }
    const timer = window.setTimeout(() => {
      void fetchChatSearch();
    }, chatQuery ? 120 : 0);
    return () => {
      window.clearTimeout(timer);
      chatAbortRef.current?.abort();
    };
  }, [open, room, activeTab, refreshSignal, fetchChatSearch, chatQuery]);

  // Fetch file / reports tab
  const fetchReports = useCallback(async () => {
    if (!room) return;
    reportsAbortRef.current?.abort();
    const ac = new AbortController();
    reportsAbortRef.current = ac;
    const seq = ++reportsReqSeqRef.current;

    setReportsStatus("loading");
    setReportsError(null);
    try {
      const res = await api.listReports(
        room,
        {
          only_mentions_human: onlyMentionsHuman,
          sender: reportSenderFilter || undefined,
          include_all_files: includeAllFiles,
          q: fileQuery.trim() || undefined,
        },
        ac.signal
      );
      if (seq !== reportsReqSeqRef.current || ac.signal.aborted) return;
      if (
        reportSenderFilter &&
        !res.senders.some((s) => s.toLowerCase() === reportSenderFilter.toLowerCase())
      ) {
        setReportSenders(res.senders);
        setReportsTotalCount(res.total_count);
        setReportSenderFilter("");
        return;
      }
      setReports(res.reports);
      setReportsTotalCount(res.total_count);
      setReportSenders(res.senders);
      setReportsStatus("ready");
    } catch (ex) {
      if (seq !== reportsReqSeqRef.current || ac.signal.aborted) return;
      if (ex instanceof DOMException && ex.name === "AbortError") return;
      setReportsError(ex instanceof Error ? ex.message : String(ex));
      setReportsStatus("error");
    }
  }, [room, onlyMentionsHuman, reportSenderFilter, includeAllFiles, fileQuery]);

  useEffect(() => {
    if (!open || !room || activeTab !== "file") {
      reportsAbortRef.current?.abort();
      return;
    }
    const timer = window.setTimeout(() => {
      void fetchReports();
    }, fileQuery ? 140 : 0);
    return () => {
      window.clearTimeout(timer);
      reportsAbortRef.current?.abort();
    };
  }, [open, room, activeTab, refreshSignal, fetchReports, fileQuery]);

  // Fetch calendar activity dates
  const fetchCalendar = useCallback(async () => {
    if (!room) return;
    calAbortRef.current?.abort();
    const ac = new AbortController();
    calAbortRef.current = ac;
    const seq = ++calReqSeqRef.current;

    setCalStatus("loading");
    setCalError(null);
    try {
      const tzOffset = new Date().getTimezoneOffset();
      const res = await api.roomCalendar(room, tzOffset, ac.signal);
      if (seq !== calReqSeqRef.current || ac.signal.aborted) return;
      setCalDays(res.days);
      setCalTotalMsgs(res.total_messages);
      setCalLastDate(res.last_date);
      setCalStatus("ready");
      if (!calUserNavigated && res.last_date) {
        const parsed = parseIsoDate(res.last_date);
        if (parsed) {
          setCalView({ year: parsed.year, monthIndex: parsed.monthIndex });
        }
      }
    } catch (ex) {
      if (seq !== calReqSeqRef.current || ac.signal.aborted) return;
      if (ex instanceof DOMException && ex.name === "AbortError") return;
      setCalError(ex instanceof Error ? ex.message : String(ex));
      setCalStatus("error");
    }
  }, [room, calUserNavigated]);

  useEffect(() => {
    if (!open || !room || activeTab !== "date") {
      calAbortRef.current?.abort();
      return;
    }
    void fetchCalendar();
    return () => {
      calAbortRef.current?.abort();
    };
  }, [open, room, activeTab, refreshSignal, fetchCalendar]);

  // Focus input on open or tab change + keyboard Escape / Tab trap
  useEffect(() => {
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;

    if (open) {
      if (!wasOpen) {
        jumpedRef.current = false;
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

  useEffect(() => {
    if (!open) return;
    requestAnimationFrame(() => {
      if (activeTab === "chat") {
        chatInputRef.current?.focus();
      } else if (activeTab === "file") {
        fileInputRef.current?.focus();
      }
    });
  }, [open, activeTab]);

  const activeDayMap = useMemo(() => {
    const map = new Map<string, RoomCalendarDay>();
    for (const d of calDays) {
      map.set(d.date, d);
    }
    return map;
  }, [calDays]);

  const activeMonths = useMemo(() => {
    const seen = new Set<string>();
    const list: Array<{ key: string; year: number; monthIndex: number; days: number }> = [];
    for (const d of calDays) {
      const parsed = parseIsoDate(d.date);
      if (!parsed) continue;
      const key = `${parsed.year}-${String(parsed.monthIndex + 1).padStart(2, "0")}`;
      if (!seen.has(key)) {
        seen.add(key);
        list.push({ key, year: parsed.year, monthIndex: parsed.monthIndex, days: 1 });
      } else {
        const entry = list.find((item) => item.key === key);
        if (entry) entry.days += 1;
      }
    }
    return list;
  }, [calDays]);

  const calCells = useMemo(
    () => buildCalendarMonthGrid(calView.year, calView.monthIndex),
    [calView.year, calView.monthIndex]
  );

  if (!open) return null;

  const jumpToSeq = (seq: number) => {
    jumpedRef.current = true;
    onClose();
    onJumpToMessage(seq);
  };

  const handleRefresh = () => {
    if (activeTab === "chat") void fetchChatSearch();
    else if (activeTab === "file") void fetchReports();
    else void fetchCalendar();
  };

  const isCurrentTabLoading =
    (activeTab === "chat" && chatStatus === "loading") ||
    (activeTab === "file" && reportsStatus === "loading") ||
    (activeTab === "date" && calStatus === "loading");

  const hasFileFilters = Boolean(
    onlyMentionsHuman || reportSenderFilter || fileQuery.trim() || includeAllFiles
  );

  const resetFileFilters = () => {
    setOnlyMentionsHuman(false);
    setIncludeAllFiles(false);
    setReportSenderFilter("");
    setFileQuery("");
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

  const subtitle = (() => {
    if (activeTab === "chat") {
      if (!chatQuery.trim() && !chatSender) {
        return tr(
          lang,
          "按关键词、成员或 #序号 实时检索本房间全部聊天记录",
          "Dynamically search all messages in this room by keyword, sender, or #seq"
        );
      }
      if (chatStatus === "ready") {
        return tr(
          lang,
          `匹配 ${chatTotal} 条消息${chatTotal > chatResults.length ? `（当前显示最近 ${chatResults.length} 条）` : ""}`,
          `${chatTotal} matching message${chatTotal === 1 ? "" : "s"}${chatTotal > chatResults.length ? ` (showing latest ${chatResults.length})` : ""}`
        );
      }
      return tr(lang, "正在检索聊天记录…", "Searching messages…");
    }
    if (activeTab === "file") {
      if (reportsStatus === "ready") {
        return tr(
          lang,
          `显示 ${reports.length} 份（房间全历史共 ${reportsTotalCount} 份${includeAllFiles ? "文件" : "报告"}）`,
          `Showing ${reports.length} of ${reportsTotalCount} ${includeAllFiles ? "files" : "reports"} in room history`
        );
      }
      return tr(
        lang,
        "默认展示本房间全部报告汇总，支持按关键词与成员动态筛选",
        "All reports in this room by default; filter dynamically by keyword or sender"
      );
    }
    if (calStatus === "ready") {
      return tr(
        lang,
        `共 ${calDays.length} 天有活跃对话（累计 ${calTotalMsgs} 条消息），点击亮起日期跳至当日首条`,
        `${calDays.length} active day${calDays.length === 1 ? "" : "s"} (${calTotalMsgs} messages) — click a lit date to jump to its first message`
      );
    }
    return tr(
      lang,
      "按日历浏览本房间活跃聊天日期，点击日期跳至当天首条消息",
      "Browse active chat dates on the calendar and jump to the first message of any day"
    );
  })();

  const currentMonthKey = `${calView.year}-${String(calView.monthIndex + 1).padStart(2, "0")}`;
  const lastDateParsed = parseIsoDate(calLastDate);
  const showJumpLatestMonth = Boolean(
    lastDateParsed &&
      (lastDateParsed.year !== calView.year || lastDateParsed.monthIndex !== calView.monthIndex)
  );

  const modal = (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        ref={panelRef}
        tabIndex={-1}
        className="modal-panel search-panel"
        role="dialog"
        aria-modal="true"
        aria-label={tr(lang, `#${room} 搜索`, `Search #${room}`)}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header search-header">
          <div className="search-title-group">
            <h2 className="search-title-row">
              <svg
                className="search-title-icon"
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
                <circle cx="11" cy="11" r="7" />
                <line x1="21" y1="21" x2="16.65" y2="16.65" />
              </svg>
              <span>{tr(lang, `#${room} 搜索`, `Search #${room}`)}</span>
            </h2>
            <p className="modal-sub">{subtitle}</p>
          </div>
          <div className="row-gap">
            <button
              type="button"
              className="btn-ghost-xs"
              disabled={isCurrentTabLoading}
              onClick={handleRefresh}
            >
              {tr(lang, "刷新", "Refresh")}
            </button>
            <button type="button" className="btn-ghost-xs" onClick={onClose}>
              {tr(lang, "关闭", "Close")}
            </button>
          </div>
        </div>

        {/* Mode Tabs: Chat / File / Date */}
        <div className="search-tabs" role="tablist" aria-label={tr(lang, "搜索维度", "Search category")}>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "chat"}
            className={`search-tab-btn ${activeTab === "chat" ? "active" : ""}`}
            onClick={() => setActiveTab("chat")}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
            </svg>
            <span>{tr(lang, "聊天", "Chat")}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "file"}
            className={`search-tab-btn ${activeTab === "file" ? "active" : ""}`}
            onClick={() => setActiveTab("file")}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
              <polyline points="14 2 14 8 20 8" />
              <line x1="16" y1="13" x2="8" y2="13" />
              <line x1="16" y1="17" x2="8" y2="17" />
            </svg>
            <span>{tr(lang, "文件", "Files")}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "date"}
            className={`search-tab-btn ${activeTab === "date" ? "active" : ""}`}
            onClick={() => setActiveTab("date")}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <rect x="3" y="4" width="18" height="18" rx="2" ry="2" />
              <line x1="16" y1="2" x2="16" y2="6" />
              <line x1="8" y1="2" x2="8" y2="6" />
              <line x1="3" y1="10" x2="21" y2="10" />
            </svg>
            <span>{tr(lang, "日期", "Date")}</span>
          </button>
        </div>

        {/* TAB 1: CHAT SEARCH */}
        {activeTab === "chat" && (
          <>
            <div className="reports-filters search-chat-filters">
              <div className="search-input-row">
                <input
                  ref={chatInputRef}
                  type="search"
                  className="input-sm reports-search"
                  placeholder={tr(
                    lang,
                    "输入关键词实时搜索（支持多词空格组合或 #序号）…",
                    "Type words to search dynamically (space-separated terms or #seq)…"
                  )}
                  value={chatQuery}
                  onChange={(e) => setChatQuery(e.target.value)}
                  aria-label={tr(lang, "搜索聊天消息", "Search chat messages")}
                />
                <select
                  className="input-sm reports-sender-select"
                  aria-label={tr(lang, "按发送者筛选", "Filter by sender")}
                  value={chatSender}
                  onChange={(e) => setChatSender(e.target.value)}
                >
                  <option value="">{tr(lang, "全部成员", "All members")}</option>
                  {chatSenders.map((s) => (
                    <option key={s} value={s}>
                      @{s}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="reports-list search-results-list">
              {!chatQuery.trim() && !chatSender ? (
                <div className="reports-empty search-idle-hint">
                  <div className="search-idle-title">
                    {tr(lang, `在 #${room} 中动态搜索聊天内容`, `Search messages in #${room}`)}
                  </div>
                  <div className="muted-xs">
                    {tr(
                      lang,
                      "输入任意中英文关键词实时匹配；也可直接选择某位成员浏览其发言并一键跳转。",
                      "Start typing any word to match live, or select a member to browse and jump."
                    )}
                  </div>
                </div>
              ) : chatStatus === "loading" && chatResults.length === 0 ? (
                <div className="reports-empty">{tr(lang, "正在搜索…", "Searching…")}</div>
              ) : chatStatus === "error" ? (
                <div className="reports-empty">
                  <div className="alert-err">{chatError || tr(lang, "搜索失败", "Search failed")}</div>
                  <button type="button" className="btn-primary-xs" onClick={() => void fetchChatSearch()}>
                    {tr(lang, "重试", "Retry")}
                  </button>
                </div>
              ) : chatResults.length === 0 ? (
                <div className="reports-empty">
                  <div>{tr(lang, "未找到匹配的聊天记录", "No matching messages found")}</div>
                  {(chatQuery.trim() || chatSender) && (
                    <button
                      type="button"
                      className="btn-ghost-xs"
                      onClick={() => {
                        setChatQuery("");
                        setChatSender("");
                      }}
                    >
                      {tr(lang, "清空条件", "Clear search")}
                    </button>
                  )}
                </div>
              ) : (
                chatResults.map((item) => {
                  const segments = splitHighlightSegments(item.excerpt, item.match_terms);
                  return (
                    <article key={item.seq} className="search-msg-card">
                      <div className="search-msg-top">
                        <div className="report-meta">
                          <span className="report-sender">
                            <span
                              className="agent-dot"
                              style={{
                                backgroundColor: item.verified_human
                                  ? "#10b981"
                                  : handleColor(item.sender_handle),
                              }}
                            />
                            {item.verified_human ? item.sender_handle : `@${item.sender_handle}`}
                          </span>
                          {item.verified_human && (
                            <span className="verified-tag">{tr(lang, "已验证", "Verified")}</span>
                          )}
                          <span className="search-seq-pill">#{item.seq}</span>
                          <time className="report-meta-muted" dateTime={item.created_at}>
                            {formatDateTime(item.created_at)}
                          </time>
                        </div>
                        <button
                          type="button"
                          className="search-jump-btn"
                          onClick={() => jumpToSeq(item.seq)}
                          title={tr(lang, `跳转到消息 #${item.seq}`, `Jump to message #${item.seq}`)}
                        >
                          <span>{tr(lang, `跳至 #${item.seq}`, `Jump #${item.seq}`)}</span>
                          <span className="search-jump-arrow" aria-hidden="true">
                            →
                          </span>
                        </button>
                      </div>

                      {item.excerpt && (
                        <p className="search-msg-excerpt">
                          {segments.map((seg, i) =>
                            seg.match ? (
                              <mark key={i} className="search-hl">
                                {seg.text}
                              </mark>
                            ) : (
                              <React.Fragment key={i}>{seg.text}</React.Fragment>
                            )
                          )}
                        </p>
                      )}

                      {item.file_names.length > 0 && (
                        <div className="search-msg-files">
                          {item.file_names.slice(0, 4).map((fn) => (
                            <span key={fn} className="search-file-tag">
                              {fn}
                            </span>
                          ))}
                        </div>
                      )}
                    </article>
                  );
                })
              )}
            </div>
          </>
        )}

        {/* TAB 2: FILE / REPORTS SEARCH (defaults to all reports like 报告汇总) */}
        {activeTab === "file" && (
          <>
            <div className="reports-filters">
              <input
                ref={fileInputRef}
                type="search"
                className="input-sm reports-search"
                placeholder={tr(lang, "搜索文件名、摘要或路径…", "Search filename, excerpt, or path…")}
                value={fileQuery}
                onChange={(e) => setFileQuery(e.target.value)}
                aria-label={tr(lang, "搜索文件与报告", "Search files and reports")}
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
                  value={reportSenderFilter}
                  onChange={(e) => setReportSenderFilter(e.target.value)}
                >
                  <option value="">{tr(lang, "全部 Agent", "All agents")}</option>
                  {reportSenders.map((s) => (
                    <option key={s} value={s}>
                      @{s}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="reports-list">
              {reportsStatus === "loading" && reports.length === 0 ? (
                <div className="reports-empty">{tr(lang, "正在加载报告汇总…", "Loading reports…")}</div>
              ) : reportsStatus === "error" ? (
                <div className="reports-empty">
                  <div className="alert-err">{reportsError || tr(lang, "加载报告失败", "Failed to load reports")}</div>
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
                    {reportsTotalCount === 0
                      ? tr(
                          lang,
                          `Agent 尚未在 #${room} 发送过${includeAllFiles ? "文件" : "报告"}`,
                          `No ${includeAllFiles ? "files" : "reports"} shared by agents in #${room} yet`
                        )
                      : tr(lang, "当前筛选条件下没有匹配的报告", "No reports match the current filters")}
                  </div>
                  {hasFileFilters && (
                    <button type="button" className="btn-ghost-xs" onClick={resetFileFilters}>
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
                        className="chip-btn chip-btn-jump"
                        onClick={() => jumpToSeq(r.latest_seq)}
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
          </>
        )}

        {/* TAB 3: DATE CALENDAR */}
        {activeTab === "date" && (
          <div className="search-calendar-wrap">
            {calStatus === "loading" && calDays.length === 0 ? (
              <div className="reports-empty">{tr(lang, "正在加载聊天日历…", "Loading chat calendar…")}</div>
            ) : calStatus === "error" ? (
              <div className="reports-empty">
                <div className="alert-err">{calError || tr(lang, "加载日历失败", "Failed to load calendar")}</div>
                <button type="button" className="btn-primary-xs" onClick={() => void fetchCalendar()}>
                  {tr(lang, "重试", "Retry")}
                </button>
              </div>
            ) : (
              <>
                <div className="calendar-card">
                  <div className="calendar-nav">
                    <button
                      type="button"
                      className="calendar-nav-btn"
                      aria-label={tr(lang, "上个月", "Previous month")}
                      onClick={() => {
                        setCalUserNavigated(true);
                        setCalView((v) => shiftYearMonth(v.year, v.monthIndex, -1));
                      }}
                    >
                      ‹
                    </button>
                    <div className="calendar-month-label">
                      {formatMonthTitle(calView.year, calView.monthIndex, lang)}
                    </div>
                    <div className="calendar-nav-right">
                      {showJumpLatestMonth && lastDateParsed && (
                        <button
                          type="button"
                          className="calendar-latest-btn"
                          onClick={() => {
                            setCalUserNavigated(true);
                            setCalView({
                              year: lastDateParsed.year,
                              monthIndex: lastDateParsed.monthIndex,
                            });
                          }}
                        >
                          {tr(lang, "最近活跃", "Latest")}
                        </button>
                      )}
                      <button
                        type="button"
                        className="calendar-nav-btn"
                        aria-label={tr(lang, "下个月", "Next month")}
                        onClick={() => {
                          setCalUserNavigated(true);
                          setCalView((v) => shiftYearMonth(v.year, v.monthIndex, 1));
                        }}
                      >
                        ›
                      </button>
                    </div>
                  </div>

                  <div className="calendar-weekdays" aria-hidden="true">
                    {weekdayLabels(lang).map((wd) => (
                      <span key={wd} className="calendar-weekday">
                        {wd}
                      </span>
                    ))}
                  </div>

                  <div className="calendar-grid" role="grid" aria-label={tr(lang, "活跃日期日历", "Active chat calendar")}>
                    {calCells.map((cell) => {
                      const info = activeDayMap.get(cell.dateStr) || null;
                      const isActive = Boolean(info);
                      const isToday = cell.dateStr === todayIso;
                      const tooltip = info
                        ? tr(
                            lang,
                            `${cell.dateStr} · ${info.count} 条消息 · 点击跳至首条 #${info.first_seq}`,
                            `${cell.dateStr} · ${info.count} msg${info.count === 1 ? "" : "s"} · Jump to first (#${info.first_seq})`
                          )
                        : tr(lang, `${cell.dateStr} · 当日无聊天记录`, `${cell.dateStr} · No messages`);
                      return (
                        <button
                          key={cell.dateStr}
                          type="button"
                          disabled={!isActive}
                          data-date={cell.dateStr}
                          data-active={isActive ? "true" : "false"}
                          className={[
                            "calendar-day",
                            cell.inMonth ? "in-month" : "out-month",
                            isActive ? "is-active" : "is-inactive",
                            isToday ? "is-today" : "",
                          ]
                            .filter(Boolean)
                            .join(" ")}
                          title={tooltip}
                          aria-label={tooltip}
                          onMouseEnter={() => setHoveredDay(info)}
                          onMouseLeave={() => setHoveredDay((cur) => (cur?.date === info?.date ? null : cur))}
                          onFocus={() => setHoveredDay(info)}
                          onBlur={() => setHoveredDay((cur) => (cur?.date === info?.date ? null : cur))}
                          onClick={() => {
                            if (info) jumpToSeq(info.first_seq);
                          }}
                        >
                          <span className="calendar-day-num">{cell.day}</span>
                          <span className="calendar-day-dot" aria-hidden="true" />
                        </button>
                      );
                    })}
                  </div>

                  <div className="calendar-footer">
                    {hoveredDay ? (
                      <span className="calendar-hover-status is-highlighted">
                        {tr(
                          lang,
                          `${hoveredDay.date} · 共 ${hoveredDay.count} 条消息 · 点击跳至当日首条 #${hoveredDay.first_seq}`,
                          `${hoveredDay.date} · ${hoveredDay.count} message${hoveredDay.count === 1 ? "" : "s"} · Click to jump to #${hoveredDay.first_seq}`
                        )}
                      </span>
                    ) : calDays.length === 0 ? (
                      <span className="calendar-hover-status">
                        {tr(lang, `#${room} 暂无聊天记录`, `No messages in #${room} yet`)}
                      </span>
                    ) : (
                      <span className="calendar-hover-status">
                        <span className="calendar-legend-swatch is-active" aria-hidden="true" />
                        {tr(lang, "亮起 = 有聊天（点击跳至当日首条）", "Lit = active chat (click to jump to first msg)")}
                        <span className="calendar-legend-sep">·</span>
                        <span className="calendar-legend-swatch is-inactive" aria-hidden="true" />
                        {tr(lang, "灰暗 = 无消息", "Greyed = no chat")}
                      </span>
                    )}
                  </div>
                </div>

                {activeMonths.length > 1 && (
                  <div className="calendar-months-strip">
                    <span className="calendar-months-label">{tr(lang, "活跃月份", "Active months")}</span>
                    <div className="calendar-months-pills">
                      {activeMonths.map((m) => (
                        <button
                          key={m.key}
                          type="button"
                          className={`filter-chip ${m.key === currentMonthKey ? "active" : ""}`}
                          onClick={() => {
                            setCalUserNavigated(true);
                            setCalView({ year: m.year, monthIndex: m.monthIndex });
                          }}
                        >
                          {m.key} ({m.days})
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(modal, document.body) : modal;
};
