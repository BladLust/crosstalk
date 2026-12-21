import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { tr, useLanguage } from "../i18n";
import type { BoardItem, BoardState } from "../types";

/**
 * Extensible custom icon registry for Pinned Board items.
 * New items without a matched icon automatically render a crisp text placeholder badge.
 * The human user can @ChatMod anytime to add new custom icons right here!
 */
export const BOARD_ICONS: Record<string, { svg: React.ReactNode; color: string }> = {
  gpu: {
    color: "#10b981",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
        <rect x="2" y="4" width="12" height="8" rx="1.5" />
        <circle cx="6" cy="8" r="1.7" />
        <circle cx="10.5" cy="8" r="1.7" />
        <path d="M4 2.5v1.5M8 2.5v1.5M12 2.5v1.5M4 12v1.5M8 12v1.5M12 12v1.5" />
      </svg>
    ),
  },
  branch: {
    color: "#6366f1",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
        <circle cx="4.5" cy="3.5" r="1.5" />
        <circle cx="4.5" cy="12.5" r="1.5" />
        <circle cx="11.5" cy="6" r="1.5" />
        <path d="M4.5 5v6M11.5 7.5c0 2.5-7 1.5-7 3.5" />
      </svg>
    ),
  },
  flame: {
    color: "#f97316",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M8.5 2C9 4.5 12 6 12 9.5a4 4 0 1 1-8 0c0-2 1.2-3.5 2.5-4.5 0 1.2.6 2 1.5 2 .6 0 .5-2.5.5-5Z" />
      </svg>
    ),
  },
  pin: {
    color: "#0ea5e9",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M5 2.5h6l-1 4 2 2v1H4v-1l2-2-1-4ZM8 9.5V14" />
      </svg>
    ),
  },
  check: {
    color: "#22c55e",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.8">
        <path d="M3 8.5l3.2 3.2L13 4.8" />
      </svg>
    ),
  },
  warning: {
    color: "#eab308",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M8 2.2 14 13H2L8 2.2ZM8 6.5v3M8 11.3v.2" />
      </svg>
    ),
  },
  rocket: {
    color: "#ec4899",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M9.5 6.5 6 10l-2-.5-.5-2 3.5-3.5C8.8 2.2 11.5 2 13.5 2.5c.5 2 .3 4.7-1.5 6.5L9.5 6.5Z" />
        <path d="M3 13l2-2" />
      </svg>
    ),
  },
  clock: {
    color: "#8b5cf6",
    svg: (
      <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
        <circle cx="8" cy="8" r="5.5" />
        <path d="M8 5v3.2l2.2 1.3" />
      </svg>
    ),
  },
};

function renderIconBadge(item: BoardItem) {
  const iconKey = (item.icon || "").trim().toLowerCase();
  if (iconKey && BOARD_ICONS[iconKey]) {
    const entry = BOARD_ICONS[iconKey];
    return (
      <span className="board-icon-custom" style={{ color: entry.color }}>
        {entry.svg}
      </span>
    );
  }
  // Clean default text placeholder for any newly invented agent item
  const placeholder = (item.icon || item.label || item.key).trim().slice(0, 2).toUpperCase();
  return <span className="board-icon-placeholder">{placeholder}</span>;
}

interface Props {
  board: BoardState | null;
  isMobile?: boolean;
  onSave: (key: string, label: string, value: string, icon: string | null) => Promise<void>;
  onDelete: (key: string) => Promise<void>;
}

export const BoardBar: React.FC<Props> = ({ board, isMobile = false, onSave, onDelete }) => {
  const lang = useLanguage();
  const [editing, setEditing] = useState(false);
  const [mobileExpanded, setMobileExpanded] = useState(false);
  const triggerBtnRef = useRef<HTMLButtonElement | null>(null);
  const modalPanelRef = useRef<HTMLDivElement | null>(null);
  const keyInputRef = useRef<HTMLInputElement | null>(null);
  const prevEditingRef = useRef(false);

  useEffect(() => {
    const wasEditing = prevEditingRef.current;
    prevEditingRef.current = editing;

    if (editing && isMobile) {
      requestAnimationFrame(() => {
        (keyInputRef.current || modalPanelRef.current)?.focus();
      });
      const onKeyDown = (e: KeyboardEvent) => {
        if (e.key === "Escape") {
          e.preventDefault();
          setEditing(false);
          return;
        }
        if (e.key === "Tab" && modalPanelRef.current) {
          const panel = modalPanelRef.current;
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

    if (wasEditing && !editing && isMobile) {
      const trigger = triggerBtnRef.current;
      if (trigger && trigger.isConnected) {
        requestAnimationFrame(() => trigger.focus());
      }
    }
  }, [editing, isMobile]);
  const [keyInput, setKeyInput] = useState("");
  const [labelInput, setLabelInput] = useState("");
  const [valueInput, setValueInput] = useState("");
  const [iconInput, setIconInput] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!board) return null;

  const startNew = (trigger?: HTMLButtonElement | null) => {
    if (trigger) triggerBtnRef.current = trigger;
    setKeyInput("");
    setLabelInput("");
    setValueInput("");
    setIconInput("");
    setErr(null);
    setEditing(true);
  };

  const startEdit = (item: BoardItem, trigger?: HTMLButtonElement | null) => {
    if (trigger) triggerBtnRef.current = trigger;
    setKeyInput(item.key);
    setLabelInput(item.label);
    setValueInput(item.value);
    setIconInput(item.icon || "");
    setErr(null);
    setEditing(true);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanKey =
      keyInput.trim() ||
      labelInput
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-|-$/g, "") ||
      `item-${Date.now().toString(36)}`;
    if (!labelInput.trim() || !valueInput.trim()) {
      setErr(tr(lang, "请填写标题和内容", "Please fill in label and value"));
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      await onSave(cleanKey, labelInput.trim(), valueInput.trim(), iconInput.trim() || null);
      setEditing(false);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const ratio = board.max_chars > 0 ? board.used_chars / board.max_chars : 0;
  const collapsed = isMobile && !mobileExpanded;
  const editorForm = (
    <form className="board-editor" onSubmit={handleSubmit}>
      <input
        ref={keyInputRef}
        type="text"
        placeholder={tr(lang, "key (如 gpu)", "key (e.g. gpu)")}
        value={keyInput}
        onChange={(e) => setKeyInput(e.target.value)}
        className="input-sm board-in-key"
      />
      <input
        type="text"
        placeholder={tr(lang, "标题 (如 GPU)", "Label (e.g. GPU)")}
        value={labelInput}
        onChange={(e) => setLabelInput(e.target.value)}
        className="input-sm board-in-label"
        required
      />
      <input
        type="text"
        placeholder={tr(lang, "内容 (如 0,1,3,4 → Neon)", "Value (e.g. 0,1 → Neon)")}
        value={valueInput}
        onChange={(e) => setValueInput(e.target.value)}
        className="input-sm board-in-val"
        required
      />
      <select
        value={iconInput}
        onChange={(e) => setIconInput(e.target.value)}
        className="input-sm board-in-icon"
        title={tr(lang, "选择内置图标，留空使用文字占位", "Choose an icon or leave empty for text badge")}
      >
        <option value="">{tr(lang, "占位符", "Badge")}</option>
        {Object.keys(BOARD_ICONS).map((k) => (
          <option key={k} value={k}>
            {k}
          </option>
        ))}
      </select>
      <div className="board-editor-actions">
        <button type="submit" className="btn-primary-xs" disabled={busy}>
          {tr(lang, "保存", "Save")}
        </button>
        <button type="button" className="btn-ghost-xs" onClick={() => setEditing(false)}>
          {tr(lang, "取消", "Cancel")}
        </button>
      </div>
      {err && <span className="board-err">{err}</span>}
    </form>
  );

  return (
    <div className={`board-bar ${collapsed ? "is-collapsed" : ""}`}>
      <div className="board-bar-row">
        {isMobile ? (
          <button
            type="button"
            className="board-collapse-toggle"
            aria-expanded={!collapsed}
            onClick={() => setMobileExpanded((v) => !v)}
          >
            <span className="board-bar-title">{tr(lang, "置顶追踪", "Pinned")}</span>
            <span className="board-count-badge">{board.items.length}</span>
            <span className="board-chevron" aria-hidden="true">
              {collapsed ? "▾" : "▴"}
            </span>
          </button>
        ) : (
          <span className="board-bar-title">{tr(lang, "置顶追踪", "Pinned")}</span>
        )}
        {!collapsed && (
          <div className="board-pills">
            {board.items.length === 0 ? (
              <span className="board-empty">
                {tr(
                  lang,
                  "暂无条目 — 任意成员可通过 CLI 或右侧按钮记录共享状态",
                  "No pinned items — add shared facts via CLI or the button on the right"
                )}
              </span>
            ) : (
              board.items.map((item) => (
                <div
                  key={item.key}
                  className="board-pill"
                  title={tr(
                    lang,
                    `Key: ${item.key} · 更新人: ${item.updated_by} · ${item.updated_at}`,
                    `Key: ${item.key} · Updated by ${item.updated_by} · ${item.updated_at}`
                  )}
                >
                  {renderIconBadge(item)}
                  <span className="board-pill-label">{item.label}</span>
                  <span className="board-pill-sep">·</span>
                  <span className="board-pill-value">{item.value}</span>
                  <button
                    type="button"
                    className="board-pill-btn"
                    title={tr(lang, "编辑", "Edit")}
                    onClick={(e) => startEdit(item, e.currentTarget)}
                  >
                    ✎
                  </button>
                  <button
                    type="button"
                    className="board-pill-btn"
                    title={tr(lang, "删除", "Delete")}
                    onClick={() => onDelete(item.key)}
                  >
                    ×
                  </button>
                </div>
              ))
            )}
          </div>
        )}
        <div className="board-bar-meta">
          <span className={`board-budget ${ratio > 0.85 ? "warn" : ""}`}>
            {board.used_chars}/{board.max_chars}
          </span>
          <button
            type="button"
            className="btn-ghost-xs"
            onClick={(e) => startNew(e.currentTarget)}
          >
            {tr(lang, "+ 条目", "+ Item")}
          </button>
        </div>
      </div>

      {editing &&
        (isMobile
          ? (() => {
              const modal = (
                <div className="modal-backdrop" onClick={() => setEditing(false)}>
                  <div
                    ref={modalPanelRef}
                    tabIndex={-1}
                    className="modal-panel modal-sm"
                    role="dialog"
                    aria-modal="true"
                    aria-label={tr(lang, "编辑置顶追踪条目", "Edit pinned board item")}
                    onClick={(e) => e.stopPropagation()}
                  >
                    <div className="modal-header">
                      <h2>
                        {keyInput
                          ? tr(lang, "编辑置顶条目", "Edit Pinned Item")
                          : tr(lang, "新增置顶条目", "Add Pinned Item")}
                      </h2>
                      <button
                        type="button"
                        className="btn-ghost-xs"
                        onClick={() => setEditing(false)}
                      >
                        {tr(lang, "关闭", "Close")}
                      </button>
                    </div>
                    {editorForm}
                  </div>
                </div>
              );
              return typeof document !== "undefined" ? createPortal(modal, document.body) : modal;
            })()
          : editorForm)}
    </div>
  );
};
