import React, { useEffect, useRef } from "react";
import { tr, useLanguage } from "../i18n";
import type { ChatMessage, RoomMember } from "../types";
import { isEscapeDismissKey } from "./PasswordPromptModal";

export function pruneRemovedMemberPendingAcks(
  list: ChatMessage[],
  removedConvIds: ReadonlySet<string>
): ChatMessage[] {
  if (removedConvIds.size === 0 || list.length === 0) return list;
  let changed = false;
  const next = list.map((m) => {
    if (!m.acks || m.acks.length === 0) return m;
    const filtered = m.acks.filter(
      (a) => !(a.status === "pending" && removedConvIds.has(a.target_conv_id))
    );
    if (filtered.length === m.acks.length) return m;
    changed = true;
    return { ...m, acks: filtered };
  });
  return changed ? next : list;
}

interface Props {
  room: string;
  member: RoomMember | null;
  busy: boolean;
  error: string | null;
  onConfirm: () => void;
  onClose: () => void;
}

export const KickMemberModal: React.FC<Props> = ({
  room,
  member,
  busy,
  error,
  onConfirm,
  onClose,
}) => {
  const lang = useLanguage();
  const panelRef = useRef<HTMLDivElement | null>(null);
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const isVisible = Boolean(member && room);

  useEffect(() => {
    if (!isVisible) return;

    // Focus the safe Cancel button by default so accidental Enter never kicks a member.
    const raf = requestAnimationFrame(() => cancelBtnRef.current?.focus());

    const onWindowKeyDown = (e: KeyboardEvent) => {
      if (isEscapeDismissKey(e)) {
        e.preventDefault();
        e.stopPropagation();
        if (!busy) onCloseRef.current();
        return;
      }
      if (e.key === "Tab" && panelRef.current) {
        const panel = panelRef.current;
        const focusables = Array.from(
          panel.querySelectorAll<HTMLElement>(
            'button:not([disabled]), [tabindex]:not([tabindex="-1"])'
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

    window.addEventListener("keydown", onWindowKeyDown, true);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("keydown", onWindowKeyDown, true);
    };
  }, [isVisible, busy]);

  if (!isVisible || !member) return null;

  const title = tr(lang, `将 @${member.handle} 移出 #${room}`, `Remove @${member.handle} from #${room}`);
  const platformLabel = member.platform === "antigravity" ? "agy" : member.platform;

  return (
    <div className="modal-backdrop" onClick={() => { if (!busy) onClose(); }}>
      <div
        ref={panelRef}
        className="modal-panel modal-sm kick-member-modal"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>{title}</h2>
          <button
            type="button"
            className="btn-ghost-xs"
            disabled={busy}
            onClick={onClose}
          >
            {tr(lang, "关闭", "Close")}
          </button>
        </div>

        <div className="kick-member-summary">
          <div className="kick-member-head">
            <strong>@{member.handle}</strong>
            <span className="platform-tag">{platformLabel}</span>
            {member.host_id && member.host_id !== "local" && (
              <span className="host-tag">{member.host_id}</span>
            )}
          </div>
          <code className="kick-member-id" title={member.conv_id}>
            {member.conv_id}
          </code>
        </div>

        <p className="muted-sm">
          {tr(
            lang,
            "移出后会清理该成员在本房间的待确认 @提醒 与活动闹钟；历史聊天记录会完整保留，后续仍可重新邀请入群。",
            "Pending @mentions and active alarms for this agent in this room will be cleared. Past messages remain untouched, and the agent can rejoin anytime."
          )}
        </p>

        {error && <div className="alert-err">{error}</div>}

        <div className="row-gap end">
          <button
            ref={cancelBtnRef}
            type="button"
            className="btn-ghost-xs"
            disabled={busy}
            onClick={onClose}
          >
            {tr(lang, "取消", "Cancel")}
          </button>
          <button
            type="button"
            className="btn-danger"
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? tr(lang, "移出中…", "Removing…") : tr(lang, "确认移出", "Remove from room")}
          </button>
        </div>
      </div>
    </div>
  );
};
