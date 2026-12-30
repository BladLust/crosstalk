import React, { useMemo, useState } from "react";
import { api } from "../api";
import { tr, useLanguage } from "../i18n";
import type { ChatMessage, FileRef } from "../types";
import { MessageMarkdown } from "./MessageMarkdown";

// Set by App from /api/auth/status so the human user's @mention keeps its highlight.
let humanHandleLower = "human";
export function setHumanHandle(name: string): void {
  humanHandleLower = name.toLowerCase();
}

const AGENT_COLORS = ["#6366f1", "#0ea5e9", "#f59e0b", "#ec4899", "#8b5cf6", "#14b8a6", "#f43f5e"];

export function handleColor(handle: string): string {
  let hash = 0;
  for (let i = 0; i < handle.length; i++) {
    hash = (hash * 31 + handle.charCodeAt(i)) >>> 0;
  }
  return AGENT_COLORS[hash % AGENT_COLORS.length];
}

function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return iso;
  }
}

function formatSize(bytes: number | null): string {
  if (bytes == null) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const FileChip: React.FC<{ fileRef: FileRef }> = ({ fileRef }) => {
  const lang = useLanguage();
  const [copied, setCopied] = useState(false);
  const [actionErr, setActionErr] = useState<string | null>(null);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(fileRef.path);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      window.prompt(tr(lang, "复制文件路径：", "Copy file path:"), fileRef.path);
    }
  };

  const runAction = async (fn: () => Promise<unknown>) => {
    setActionErr(null);
    try {
      await fn();
    } catch (ex) {
      const msg = ex instanceof Error ? ex.message : String(ex);
      setActionErr(msg);
      setTimeout(() => setActionErr(null), 4000);
    }
  };

  const isProtected = Boolean(fileRef.protected);
  const preview = !isProtected && fileRef.exists && !fileRef.is_dir && /\.(md|markdown)$/i.test(fileRef.name);

  return (
    <div className={`file-chip ${isProtected ? "file-chip-protected" : ""}`} title={fileRef.path}>
      <span className="file-chip-icon" aria-hidden="true">
        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5">
          <path d="M4 1.8h5.2L12.5 5v9.2H4V1.8Z" />
          <path d="M9 1.8V5.2h3.5" />
        </svg>
      </span>
      {preview ? (
        <a className="file-chip-name" href={api.markdownUrl(fileRef.path)}
           target="_blank" rel="noopener noreferrer" title={tr(lang, "在新标签页预览 Markdown", "Preview Markdown in new tab")}>
          {fileRef.name}
        </a>
      ) : <span className="file-chip-name">{fileRef.name}</span>}
      {isProtected && (
        <span className="file-protected-tag" title={tr(lang, "受保护的系统或凭证目录，聊天室接口禁止读取", "Protected system or credential directory; blocked by server")}>
          {tr(lang, "受保护", "Protected")}
        </span>
      )}
      {fileRef.size != null && !isProtected && (
        <span className="file-chip-size">{formatSize(fileRef.size)}</span>
      )}
      <div className="file-chip-actions">
        <button type="button" className="chip-btn" onClick={handleCopy} title={tr(lang, "一键复制本地路径", "Copy local path")}>
          {copied ? tr(lang, "已复制", "Copied") : tr(lang, "复制地址", "Copy path")}
        </button>
        {!isProtected && fileRef.exists && !fileRef.is_dir && (
          <>
            <button
              type="button"
              className="chip-btn"
              onClick={() => void runAction(() => api.fileOpenWith(fileRef.path))}
              title={tr(lang, "调起 macOS 应用选择窗口打开", "Open with macOS app picker")}
            >
              {tr(lang, "选择应用", "Open with")}
            </button>
            <a
              href={api.fileRawUrl(fileRef.path)}
              target="_blank"
              rel="noopener noreferrer"
              className="chip-btn"
              title={
                preview
                  ? tr(lang, "在新标签页查看 Markdown 原文", "View raw Markdown in new tab")
                  : tr(lang, "在新标签页打开", "Open in new tab")
              }
            >
              {preview ? tr(lang, "原文", "Raw") : tr(lang, "新标签", "Open")}
            </a>
          </>
        )}
        {!isProtected && fileRef.exists && (
          <button
            type="button"
            className="chip-btn"
            onClick={() => void runAction(() => api.fileReveal(fileRef.path))}
            title={tr(lang, "在 Finder 中显示", "Reveal in Finder")}
          >
            Finder
          </button>
        )}
      </div>
      {actionErr && <span className="file-chip-err">{actionErr}</span>}
    </div>
  );
};

interface Props {
  msg: ChatMessage;
  highlighted?: boolean;
  pinned?: boolean;
  pinBusy?: boolean;
  onTogglePin?: (msg: ChatMessage) => void;
}

export const MessageItem: React.FC<Props> = React.memo(({ msg, highlighted, pinned, pinBusy, onTogglePin }) => {
  const lang = useLanguage();
  const [copiedMedia, setCopiedMedia] = useState<string | null>(null);
  const isHuman = msg.verified_human || msg.sender_role === "human";
  const isAlarm = Boolean(msg.mentions?.alarm_id && !msg.sender_conv_id && !isHuman);
  const resolvedSet = useMemo(
    () => new Set((msg.mentions?.resolved || []).map((h) => h.toLowerCase())),
    [msg.mentions?.resolved]
  );

  const copyPath = async (p: string) => {
    try {
      await navigator.clipboard.writeText(p);
      setCopiedMedia(p);
      setTimeout(() => setCopiedMedia(null), 1500);
    } catch {
      window.prompt(tr(lang, "复制路径：", "Copy path:"), p);
    }
  };

  return (
    <article
      id={`msg-${msg.seq}`}
      className={`msg-card ${isHuman ? "msg-human" : "msg-agent"} ${highlighted ? "msg-highlight" : ""}`}
    >
      {/* Server-isolated sender metadata header */}
      <header className="msg-header">
        <div className="msg-sender-group">
          {isAlarm ? (
            <span className="sender-badge agent-badge">{tr(lang, "系统 · 闹钟", "System · Alarm")}</span>
          ) : isHuman ? (
            <span className="sender-badge human-badge" title={tr(lang, "服务端逐条验证的人类账号", "Server-verified human message")}>
              <svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor">
                <path d="M8 1.2 2.5 3.6v4.1c0 3.4 2.3 6.2 5.5 7.1 3.2-.9 5.5-3.7 5.5-7.1V3.6L8 1.2Zm-1 9.5L4.7 8.4l1-1L7 8.7l3.3-3.4 1 1L7 10.7Z" />
              </svg>
              <span>{msg.sender_handle}</span>
              <span className="verified-tag">{tr(lang, "已验证", "Verified")}</span>
            </span>
          ) : (
            <span className="sender-badge agent-badge">
              <span
                className="agent-dot"
                style={{ backgroundColor: handleColor(msg.sender_handle) }}
              />
              <span>@{msg.sender_handle}</span>
              {msg.sender_conv_id && (
                <span className="conv-id-chip" title={`conv_id: ${msg.sender_conv_id}`}>
                  {msg.sender_conv_id.slice(0, 8)}
                </span>
              )}
            </span>
          )}
          {msg.kind === "media" && <span className="kind-pill">{tr(lang, "媒体", "Media")}</span>}
        </div>
        <div className="msg-meta">
          {onTogglePin && (
            <button
              type="button"
              className={`msg-pin-btn${pinned ? " is-pinned" : ""}`}
              disabled={pinBusy}
              aria-pressed={Boolean(pinned)}
              aria-label={
                pinned
                  ? tr(lang, `取消置顶消息 #${msg.seq}`, `Unpin message #${msg.seq}`)
                  : tr(lang, `置顶消息 #${msg.seq} 到顶部提示栏`, `Pin message #${msg.seq} to top bar`)
              }
              title={
                pinned
                  ? tr(lang, "取消置顶", "Unpin message")
                  : tr(lang, "置顶到顶部提示栏", "Pin to top bar")
              }
              onClick={() => onTogglePin(msg)}
            >
              <svg
                viewBox="0 0 16 16"
                width="13"
                height="13"
                fill={pinned ? "currentColor" : "none"}
                stroke="currentColor"
                strokeWidth="1.45"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M9.5 2.5 13.5 6.5 12.3 7.7 11.2 7.2 8.4 10 8.8 11.6 7.7 12.7 3.3 8.3 4.4 7.2 6 7.6 8.8 4.8 8.3 3.7Z" />
                <path d="M5.5 10.5 2.2 13.8" />
              </svg>
            </button>
          )}
          <span className="msg-seq">#{msg.seq}</span>
          <time className="msg-time" dateTime={msg.created_at} title={msg.created_at}>
            {formatTime(msg.created_at)}
          </time>
        </div>
      </header>

      {/* Strictly separated message payload */}
      <div className="msg-body">
        {msg.kind === "media" ? (
          <div className="media-grid">
            {msg.media_items.map((item, idx) => {
              const rawUrl = api.fileRawUrl(item.path);
              return (
                <div key={`${item.path}-${idx}`} className="media-card">
                  {item.media_type === "image" ? (
                    <a href={rawUrl} target="_blank" rel="noopener noreferrer" className="media-img-wrap">
                      <img src={rawUrl} alt={item.filename} loading="lazy" />
                    </a>
                  ) : (
                    <video
                      src={rawUrl}
                      controls
                      playsInline
                      preload="metadata"
                      className="media-video"
                    />
                  )}
                  <div className="media-caption">
                    <span className="media-filename" title={item.path}>
                      {item.filename}
                    </span>
                    <button
                      type="button"
                      className="chip-btn"
                      onClick={() => copyPath(item.path)}
                    >
                      {copiedMedia === item.path ? tr(lang, "已复制", "Copied") : tr(lang, "复制地址", "Copy path")}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <>
            {msg.text_body && (
              <div className={isAlarm ? "msg-text" : "msg-text msg-md"}>
                {isAlarm ? (
                  msg.text_body
                ) : (
                  <MessageMarkdown
                    text={msg.text_body}
                    resolvedMentions={resolvedSet}
                    humanHandleLower={humanHandleLower}
                    fileRefs={msg.file_refs}
                  />
                )}
              </div>
            )}
            {msg.file_refs.length > 0 && (
              <div className="file-chip-list">
                {msg.file_refs.map((fr, idx) => (
                  <FileChip key={`${fr.path}-${idx}`} fileRef={fr} />
                ))}
              </div>
            )}
          </>
        )}
      </div>

      {/* Explicit @mention Ack status strip */}
      {msg.acks.length > 0 && (
        <footer className="msg-acks">
          <span className="acks-label">{tr(lang, "已读确认:", "Acks:")}</span>
          {msg.acks.map((a) => (
            <span
              key={a.target_conv_id}
              className={`ack-pill ${a.status === "acked" ? "acked" : "pending"}`}
              title={
                a.status === "acked"
                  ? tr(lang, `已确认于 ${a.acked_at}`, `Acked at ${a.acked_at}`)
                  : a.delivered_at
                    ? tr(lang, `已投递唤醒 (${a.delivered_at})，待确认`, `Wake delivered (${a.delivered_at}), pending ack`)
                    : tr(lang, "待唤醒与确认", "Pending wake & ack")
              }
            >
              {a.status === "acked" ? "✓" : "⏳"} @{a.target_handle}
            </span>
          ))}
        </footer>
      )}
    </article>
  );
});
