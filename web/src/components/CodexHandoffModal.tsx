import React, { useEffect, useId, useRef, useState } from "react";
import { tr, useLanguage, type Language } from "../i18n";
import type { CodexControl, RoomMember } from "../types";
import { isEscapeDismissKey } from "./PasswordPromptModal";

const CODEX_UUID_RE = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export interface CodexStatusLine {
  text: string;
  tone: "active" | "warn" | "desktop" | "muted";
}

export function isLocalCodexMember(member: RoomMember | null | undefined): boolean {
  return Boolean(
    member &&
      member.platform === "codex" &&
      member.host_id === "local" &&
      member.codex_control
  );
}

export function codexDesktopThreadUrl(convId: string | null | undefined): string | null {
  if (!convId) return null;
  const clean = convId.trim();
  if (!CODEX_UUID_RE.test(clean)) return null;
  return `codex://threads/${clean}`;
}

export function canInterruptCodexTurn(control: CodexControl | null | undefined): boolean {
  return Boolean(
    control &&
      control.holds_lock &&
      control.runtime_state === "running" &&
      control.turn_id &&
      control.turn_id.trim().length > 0
  );
}

export function deriveCodexStatusLine(
  member: Pick<RoomMember, "codex_wake" | "codex_control">,
  lang: Language
): CodexStatusLine | null {
  const ctrl = member.codex_control;
  if (ctrl) {
    if (ctrl.holds_lock) {
      if (ctrl.runtime_state === "interrupting") {
        return {
          text: tr(lang, "正在中断本轮并释放写锁…", "Interrupting turn & releasing lock…"),
          tone: "warn",
        };
      }
      if (ctrl.mode === "desktop") {
        return {
          text: tr(
            lang,
            "已切桌面优先 · 等待本轮结束释放写锁…",
            "Desktop mode · waiting for turn to release lock…"
          ),
          tone: "warn",
        };
      }
      if (ctrl.runtime_state === "starting") {
        return {
          text: tr(lang, "后台启动中（占写锁）", "Starting in background (holds lock)"),
          tone: "active",
        };
      }
      return {
        text: tr(lang, "后台执行中（占写锁）", "Running in background (holds lock)"),
        tone: "active",
      };
    }

    if (ctrl.mode === "desktop") {
      if (
        member.codex_wake &&
        member.codex_wake !== "consumed" &&
        member.codex_wake !== "busy"
      ) {
        return {
          text: tr(
            lang,
            "桌面优先 · 有新提醒待在 Desktop 打开",
            "Desktop mode · reminder queued for Desktop"
          ),
          tone: "desktop",
        };
      }
      return {
        text: tr(lang, "桌面优先 · 已暂停后台接手", "Desktop mode · auto-resume paused"),
        tone: "desktop",
      };
    }
  }

  if (member.codex_wake && member.codex_wake !== "consumed") {
    const labels: Record<Exclude<NonNullable<RoomMember["codex_wake"]>, "consumed">, string> = {
      queued: tr(lang, "提醒已排队", "Reminder queued"),
      retry: tr(lang, "唤醒未确认，将重试", "Wake unconfirmed · retry scheduled"),
      busy: tr(lang, "等待现有客户端处理", "Waiting for existing client"),
      blocked: tr(lang, "队列已变化，请打开会话", "Queue changed · open thread"),
      stalled: tr(lang, "唤醒未确认，请打开会话", "Wake unconfirmed · open thread"),
    };
    return { text: labels[member.codex_wake], tone: "muted" };
  }

  return null;
}

export function formatCodexInterruptError(reason: string | undefined, lang: Language): string {
  switch (reason) {
    case "turn_mismatch":
      return tr(
        lang,
        "当前轮次已变化或已结束，未执行中断（请查看最新状态）。",
        "The active turn changed or already finished; nothing was interrupted."
      );
    case "not_running":
      return tr(
        lang,
        "后台当前没有正在执行的轮次，写锁可能已释放。",
        "No background turn is currently running; the lock may already be released."
      );
    case "timeout":
      return tr(
        lang,
        "中断请求已发出，但后台进程尚未确认退出；写锁未确认释放前请先等待。",
        "Interrupt was sent, but the background process has not exited yet; wait before opening Desktop."
      );
    case "interrupt_failed":
      return tr(
        lang,
        "中断请求失败，后台进程仍在运行；请稍后重试或等待本轮结束。",
        "Interrupt request failed while the background process is still active; retry or wait for completion."
      );
    default:
      return tr(lang, "中断未能确认释放写锁，请稍后查看状态。", "Could not confirm lock release; check status shortly.");
  }
}

interface InfoTipProps {
  mode: CodexControl["mode"];
}

export const CodexModeInfoTip: React.FC<InfoTipProps> = ({ mode }) => {
  const lang = useLanguage();
  const tipId = useId();
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number; placeAbove: boolean } | null>(null);

  const updatePos = () => {
    const el = btnRef.current;
    if (!el || typeof window === "undefined") return;
    const rect = el.getBoundingClientRect();
    const tipWidth = 264;
    const pad = 10;
    const left = Math.max(
      pad,
      Math.min(rect.left + rect.width / 2 - tipWidth / 2, window.innerWidth - tipWidth - pad)
    );
    const spaceBelow = window.innerHeight - rect.bottom;
    const placeAbove = spaceBelow < 165 && rect.top > 165;
    setPos({
      top: placeAbove ? rect.top - 8 : rect.bottom + 8,
      left,
      placeAbove,
    });
  };

  useEffect(() => {
    if (!open) return;
    updatePos();
    const close = () => setOpen(false);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  const ariaLabel = tr(
    lang,
    "了解后台自动接手与切回桌面的区别",
    "About background auto-resume and desktop mode"
  );

  return (
    <span
      className="codex-info-wrap"
      title=""
      onMouseEnter={() => {
        updatePos();
        setOpen(true);
      }}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        ref={btnRef}
        type="button"
        className="codex-info-btn"
        title=""
        aria-label={ariaLabel}
        aria-describedby={open ? tipId : undefined}
        onFocus={() => {
          updatePos();
          setOpen(true);
        }}
        onBlur={() => setOpen(false)}
        onClick={(e) => {
          e.stopPropagation();
          updatePos();
          setOpen((v) => !v);
        }}
      >
        i
      </button>
      {open && (
        <span
          id={tipId}
          role="tooltip"
          className={`codex-info-popover${pos?.placeAbove ? " is-above" : ""}`}
          style={
            pos
              ? {
                  top: `${pos.top}px`,
                  left: `${pos.left}px`,
                }
              : undefined
          }
        >
          <strong>
            {mode === "desktop"
              ? tr(lang, "当前：桌面优先模式", "Current: Desktop mode")
              : tr(lang, "当前：后台自动接手（默认）", "Current: Background mode (default)")}
          </strong>
          <span>
            {tr(
              lang,
              "• 默认后台：无人值守时 3 分钟后由 Crosstalk 自动接手跑完本轮并释放写锁（空闲不常驻占锁）。",
              "• Background (default): Crosstalk auto-resumes idle mentions after 3 min and releases the writer lock when done (no idle lock)."
            )}
          </span>
          <span>
            {tr(
              lang,
              "• 切回桌面：暂停该会话的自动接手与排期重试（新点名仍入队），避免和 Codex Desktop 抢写锁；用完点「恢复后台」。",
              "• Switch to Desktop: pauses auto-resume & retries for this thread (new mentions still queue) so Codex Desktop isn't locked; click 'Resume background' when done."
            )}
          </span>
        </span>
      )}
    </span>
  );
};

interface ModalProps {
  member: RoomMember | null;
  interrupting: boolean;
  error: string | null;
  onInterrupt: (convId: string, turnId: string) => void;
  onClose: () => void;
}

export const CodexHandoffModal: React.FC<ModalProps> = ({
  member,
  interrupting,
  error,
  onInterrupt,
  onClose,
}) => {
  const lang = useLanguage();
  const panelRef = useRef<HTMLDivElement | null>(null);
  const safeBtnRef = useRef<HTMLButtonElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [confirmInterrupt, setConfirmInterrupt] = useState(false);

  const ctrl = member?.codex_control || null;
  const isVisible = Boolean(member && ctrl);
  const holdsLock = Boolean(ctrl?.holds_lock);
  const canInterrupt = canInterruptCodexTurn(ctrl);
  const desktopUrl = codexDesktopThreadUrl(member?.conv_id);
  const busy = interrupting || ctrl?.runtime_state === "interrupting";

  // Reset two-step confirmation if member changes or turn releases
  useEffect(() => {
    setConfirmInterrupt(false);
  }, [member?.conv_id, ctrl?.turn_id, holdsLock]);

  useEffect(() => {
    if (!isVisible) return;
    const raf = requestAnimationFrame(() => safeBtnRef.current?.focus());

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
            'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])'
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

  if (!isVisible || !member || !ctrl) return null;

  const title = holdsLock
    ? tr(lang, `切回桌面：@${member.handle} 正在后台执行`, `Switch to Desktop: @${member.handle} is running`)
    : tr(lang, `@${member.handle} 写锁已释放`, `@${member.handle} lock released`);

  return (
    <div className="modal-backdrop" onClick={() => { if (!busy) onClose(); }}>
      <div
        ref={panelRef}
        className="modal-panel modal-sm codex-handoff-modal"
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
            <span className="platform-tag">codex</span>
            <span className={`codex-modal-badge ${holdsLock ? "is-busy" : "is-free"}`}>
              {holdsLock
                ? ctrl.runtime_state === "interrupting"
                  ? tr(lang, "正在中断并释放写锁", "Interrupting & releasing")
                  : tr(lang, "后台持有写锁", "Lock held in background")
                : tr(lang, "写锁已释放", "Lock released")}
            </span>
          </div>
          <code className="kick-member-id" title={member.conv_id}>
            {member.conv_id}
          </code>
        </div>

        {holdsLock ? (
          <>
            <p className="muted-sm">
              {tr(
                lang,
                "已暂停该会话的后台自动接手与排期重试（新点名仍会正常入队）。当前临时后台进程正在跑这一轮，结束退出后写锁会自动释放；推荐等待本轮无损完成，或在急需接管时二次确认中断本轮。",
                "Automatic background takeover and scheduled retries are now paused (new mentions still queue). A temporary background process is running the current turn and holds the thread writer lock. Waiting for completion is lossless; interrupt only if you need Desktop immediately."
              )}
            </p>

            {confirmInterrupt && canInterrupt && ctrl.turn_id && (
              <div className="codex-interrupt-confirm">
                <p>
                  {tr(
                    lang,
                    "确认中断本轮？这会向当前后台轮次发送中断请求（不会影响其他会话），并等待临时进程确认退出释放写锁。",
                    "Confirm interrupting this turn? This sends turn/interrupt to the active background turn and waits until the temporary process exits and releases the writer lock."
                  )}
                </p>
                <div className="row-gap end">
                  <button
                    type="button"
                    className="btn-ghost-xs"
                    disabled={busy}
                    onClick={() => setConfirmInterrupt(false)}
                  >
                    {tr(lang, "返回", "Back")}
                  </button>
                  <button
                    type="button"
                    className="btn-danger"
                    disabled={busy}
                    onClick={() => onInterrupt(member.conv_id, ctrl.turn_id!)}
                  >
                    {busy
                      ? tr(lang, "中断并等待释放中…", "Interrupting…")
                      : tr(lang, "确认中断本轮", "Confirm interrupt")}
                  </button>
                </div>
              </div>
            )}

            {error && <div className="alert-err">{error}</div>}

            <div className="codex-modal-actions">
              {!confirmInterrupt && (
                <button
                  type="button"
                  className="btn-ghost-xs codex-interrupt-trigger"
                  disabled={busy || !canInterrupt}
                  title={
                    !canInterrupt && !busy
                      ? tr(
                          lang,
                          "正在启动轮次，尚未拿到可中断的 turn ID，请稍候…",
                          "Starting turn; waiting for an interruptible turn ID…"
                        )
                      : undefined
                  }
                  onClick={() => setConfirmInterrupt(true)}
                >
                  {busy
                    ? tr(lang, "正在中断本轮…", "Interrupting turn…")
                    : tr(lang, "中断本轮…", "Interrupt turn…")}
                </button>
              )}
              <button
                ref={safeBtnRef}
                type="button"
                className="btn-primary"
                disabled={busy}
                onClick={onClose}
              >
                {tr(lang, "等待本轮完成", "Wait for turn to finish")}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="muted-sm">
              {tr(
                lang,
                "临时后台进程已确认退出，写锁已释放。现在可以在 Codex Desktop 中打开该会话（若 Desktop 刚提示锁定，点 Retry 即可继续）；本地用完后再点侧栏「恢复后台」。",
                "The temporary background process has exited and released the writer lock. You can open this thread in Codex Desktop now (or click Retry if it was open), then click 'Resume background' in the sidebar when finished."
              )}
            </p>
            <div className="row-gap end">
              <button
                ref={safeBtnRef}
                type="button"
                className="btn-ghost-xs"
                onClick={onClose}
              >
                {tr(lang, "完成", "Done")}
              </button>
              {desktopUrl && (
                <a className="btn-primary codex-desktop-cta" href={desktopUrl}>
                  {tr(lang, "在 Codex Desktop 打开", "Open in Codex Desktop")}
                </a>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
};
