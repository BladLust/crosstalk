import React, { useState } from "react";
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
  onSave: (key: string, label: string, value: string, icon: string | null) => Promise<void>;
  onDelete: (key: string) => Promise<void>;
}

export const BoardBar: React.FC<Props> = ({ board, onSave, onDelete }) => {
  const [editing, setEditing] = useState(false);
  const [keyInput, setKeyInput] = useState("");
  const [labelInput, setLabelInput] = useState("");
  const [valueInput, setValueInput] = useState("");
  const [iconInput, setIconInput] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!board) return null;

  const startNew = () => {
    setKeyInput("");
    setLabelInput("");
    setValueInput("");
    setIconInput("");
    setErr(null);
    setEditing(true);
  };

  const startEdit = (item: BoardItem) => {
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
      setErr("请填写标题和内容");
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

  return (
    <div className="board-bar">
      <div className="board-bar-row">
        <span className="board-bar-title">置顶追踪</span>
        <div className="board-pills">
          {board.items.length === 0 ? (
            <span className="board-empty">暂无条目 — 任意成员可通过 CLI 或右侧按钮记录共享状态</span>
          ) : (
            board.items.map((item) => (
              <div
                key={item.key}
                className="board-pill"
                title={`Key: ${item.key} · 更新人: ${item.updated_by} · ${item.updated_at}`}
              >
                {renderIconBadge(item)}
                <span className="board-pill-label">{item.label}</span>
                <span className="board-pill-sep">·</span>
                <span className="board-pill-value">{item.value}</span>
                <button
                  type="button"
                  className="board-pill-btn"
                  title="编辑"
                  onClick={() => startEdit(item)}
                >
                  ✎
                </button>
                <button
                  type="button"
                  className="board-pill-btn"
                  title="删除"
                  onClick={() => onDelete(item.key)}
                >
                  ×
                </button>
              </div>
            ))
          )}
        </div>
        <div className="board-bar-meta">
          <span className={`board-budget ${ratio > 0.85 ? "warn" : ""}`}>
            {board.used_chars}/{board.max_chars}
          </span>
          <button type="button" className="btn-ghost-xs" onClick={startNew}>
            + 条目
          </button>
        </div>
      </div>

      {editing && (
        <form className="board-editor" onSubmit={handleSubmit}>
          <input
            type="text"
            placeholder="key (如 gpu)"
            value={keyInput}
            onChange={(e) => setKeyInput(e.target.value)}
            className="input-sm board-in-key"
          />
          <input
            type="text"
            placeholder="标题 (如 GPU)"
            value={labelInput}
            onChange={(e) => setLabelInput(e.target.value)}
            className="input-sm board-in-label"
            required
          />
          <input
            type="text"
            placeholder="内容 (如 0,1,3,4 → Neon)"
            value={valueInput}
            onChange={(e) => setValueInput(e.target.value)}
            className="input-sm board-in-val"
            required
          />
          <select
            value={iconInput}
            onChange={(e) => setIconInput(e.target.value)}
            className="input-sm board-in-icon"
            title="选择内置图标，留空使用文字占位"
          >
            <option value="">占位符</option>
            {Object.keys(BOARD_ICONS).map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
          <button type="submit" className="btn-primary-xs" disabled={busy}>
            保存
          </button>
          <button type="button" className="btn-ghost-xs" onClick={() => setEditing(false)}>
            取消
          </button>
          {err && <span className="board-err">{err}</span>}
        </form>
      )}
    </div>
  );
};
