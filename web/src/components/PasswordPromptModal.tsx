import React, { useEffect, useRef } from "react";
import { tr, useLanguage } from "../i18n";

export function isEscapeDismissKey(e: {
  key?: string;
  code?: string;
  isComposing?: boolean;
  keyCode?: number;
}): boolean {
  if (e.isComposing || e.keyCode === 229) return false;
  return e.key === "Escape" || e.key === "Esc" || e.code === "Escape";
}

interface Props {
  open: boolean;
  humanName: string;
  note: string | null;
  password: string;
  sending: boolean;
  error?: string | null;
  onPasswordChange: (value: string) => void;
  onSubmit: (e: React.FormEvent) => void;
  onClose: () => void;
}

export const PasswordPromptModal: React.FC<Props> = ({
  open,
  humanName,
  note,
  password,
  sending,
  error,
  onPasswordChange,
  onSubmit,
  onClose,
}) => {
  const lang = useLanguage();
  const panelRef = useRef<HTMLFormElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;

    const focusInput = () => {
      const input = inputRef.current;
      if (input && input.isConnected && document.activeElement !== input) {
        input.focus();
      }
    };
    focusInput();
    const raf = requestAnimationFrame(focusInput);

    // Capture-phase window listener guarantees Escape always closes the modal
    // even while focus is inside the password input bar or on any child control.
    const onWindowKeyDown = (e: KeyboardEvent) => {
      if (isEscapeDismissKey(e)) {
        e.preventDefault();
        e.stopPropagation();
        inputRef.current?.blur();
        onCloseRef.current();
        return;
      }
      if (e.key === "Tab" && panelRef.current) {
        const panel = panelRef.current;
        const focusables = Array.from(
          panel.querySelectorAll<HTMLElement>(
            'button:not([disabled]), input:not([disabled]):not([hidden]), [tabindex]:not([tabindex="-1"])'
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
  }, [open]);

  if (!open) return null;

  const title = tr(lang, `验证 ${humanName} 密码发送`, `Verify ${humanName} Password`);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form
        ref={panelRef}
        className="modal-panel modal-sm"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          if (
            isEscapeDismissKey({
              key: e.key,
              code: e.code,
              isComposing: e.nativeEvent.isComposing,
              keyCode: e.keyCode,
            })
          ) {
            e.preventDefault();
            e.stopPropagation();
            inputRef.current?.blur();
            onCloseRef.current();
          }
        }}
        onSubmit={onSubmit}
      >
        <div className="modal-header">
          <h2>{title}</h2>
          <button type="button" className="btn-ghost-xs" onClick={onClose}>
            {tr(lang, "取消", "Cancel")}
          </button>
        </div>
        <p className="muted-sm">
          {note ||
            tr(
              lang,
              "本次验证仅用于发送当前消息，不保存任何 Cookie。",
              "Used only for this message; no cookies are saved."
            )}
        </p>
        {error && <div className="alert-err">{error}</div>}
        <input
          type="text"
          name="username"
          autoComplete="username"
          value={humanName}
          readOnly
          hidden
        />
        <input
          ref={inputRef}
          type="password"
          name="password"
          autoComplete="current-password"
          placeholder={tr(
            lang,
            `输入 ${humanName} 密码（支持钥匙串指纹填充）`,
            `Enter ${humanName} password (Keychain supported)`
          )}
          value={password}
          onChange={(e) => onPasswordChange(e.target.value)}
          className="input-md"
          autoFocus
          required
        />
        <div className="row-gap end">
          <button type="submit" className="btn-primary" disabled={sending || !password}>
            {sending ? tr(lang, "验证中…", "Verifying…") : tr(lang, "确认发送", "Send")}
          </button>
        </div>
      </form>
    </div>
  );
};
