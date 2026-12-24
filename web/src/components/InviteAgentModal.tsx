import React, { useEffect, useMemo, useRef, useState } from "react";
import { tr, useLanguage } from "../i18n";
import {
  buildAgentInvitePrompt,
  INVITE_HARNESS_OPTIONS,
  validateInviteHandle,
  type InviteHarness,
} from "../invitePrompt";
import { isEscapeDismissKey } from "./PasswordPromptModal";

interface Props {
  open: boolean;
  room: string;
  collabDir: string | null;
  existingHandles: string[];
  humanName: string;
  triggerRef?: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
}

export const InviteAgentModal: React.FC<Props> = ({
  open,
  room,
  collabDir,
  existingHandles,
  humanName,
  triggerRef,
  onClose,
}) => {
  const lang = useLanguage();
  const [agentName, setAgentName] = useState("");
  const [harness, setHarness] = useState<InviteHarness>("codex");
  const [copied, setCopied] = useState(false);

  const panelRef = useRef<HTMLFormElement | null>(null);
  const nameInputRef = useRef<HTMLInputElement | null>(null);
  const copiedTimerRef = useRef<number | null>(null);
  const prevOpenRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;

    if (open) {
      if (!wasOpen) {
        setAgentName("");
        setCopied(false);
      }
      const focusInput = () => {
        const el = nameInputRef.current;
        if (el && el.isConnected && document.activeElement !== el) {
          el.focus();
        }
      };
      focusInput();
      const raf = requestAnimationFrame(focusInput);

      const onWindowKeyDown = (e: KeyboardEvent) => {
        if (isEscapeDismissKey(e)) {
          e.preventDefault();
          e.stopPropagation();
          nameInputRef.current?.blur();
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
    }

    if (wasOpen && !open) {
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
        copiedTimerRef.current = null;
      }
      const trigger = triggerRef?.current;
      if (trigger && trigger.isConnected) {
        requestAnimationFrame(() => trigger.focus());
      }
    }
  }, [open, triggerRef]);

  useEffect(() => {
    return () => {
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
    };
  }, []);

  const validation = useMemo(
    () => validateInviteHandle(agentName, existingHandles, humanName, lang),
    [agentName, existingHandles, humanName, lang]
  );

  const promptText = useMemo(
    () =>
      buildAgentInvitePrompt({
        room,
        collabDir,
        handle: validation.normalized,
        harness,
        existingHandles,
        lang,
      }),
    [room, collabDir, validation.normalized, harness, existingHandles, lang]
  );

  if (!open || !room) return null;

  const title = tr(lang, `邀请新 Agent 加入 #${room}`, `Invite Agent to #${room}`);

  const handleCopySubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (validation.error) return;
    try {
      await navigator.clipboard.writeText(promptText);
      setCopied(true);
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
      copiedTimerRef.current = window.setTimeout(() => {
        setCopied(false);
        copiedTimerRef.current = null;
      }, 2000);
    } catch {
      window.prompt(
        tr(
          lang,
          "复制以下邀请提示词并粘贴到目标 Agent 原生会话：",
          "Copy this invite prompt into the target agent's native session:"
        ),
        promptText
      );
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form
        ref={panelRef}
        className="modal-panel invite-modal"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => void handleCopySubmit(e)}
      >
        <div className="modal-header">
          <div>
            <h2>{title}</h2>
            <p className="modal-sub">
              {tr(
                lang,
                "填写新 Agent 代号并选择平台，复制提示词后粘贴到对应 App 会话即可入群。",
                "Enter a handle and choose the agent harness, then paste the copied prompt into its native session."
              )}
            </p>
          </div>
          <button type="button" className="btn-ghost-xs" onClick={onClose}>
            {tr(lang, "关闭", "Close")}
          </button>
        </div>

        <div className="invite-field">
          <label className="invite-label" htmlFor="invite-agent-name">
            {tr(lang, "Agent 代号", "Agent Handle")}
          </label>
          <div className="invite-handle-input-wrap">
            <span className="invite-handle-prefix" aria-hidden="true">
              @
            </span>
            <input
              id="invite-agent-name"
              ref={nameInputRef}
              type="text"
              className="input-md invite-handle-input"
              placeholder={tr(lang, "例如 Opus、Neon、Astra（留空则用占位符）", "e.g. Opus, Neon, Astra (optional)")}
              value={agentName}
              onChange={(e) => {
                setAgentName(e.target.value);
                if (copied) setCopied(false);
              }}
              autoFocus
              autoComplete="off"
              spellCheck={false}
            />
          </div>
          {validation.error && <div className="invite-feedback is-error">{validation.error}</div>}
          {!validation.error && validation.warning && (
            <div className="invite-feedback is-warn">{validation.warning}</div>
          )}
        </div>

        <div className="invite-field">
          <span className="invite-label" id="invite-harness-label">
            {tr(lang, "运行平台（Harness）", "Agent Harness")}
          </span>
          <div
            className="invite-harness-grid"
            role="radiogroup"
            aria-labelledby="invite-harness-label"
          >
            {INVITE_HARNESS_OPTIONS.map((opt) => {
              const active = harness === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  className={`invite-harness-btn ${active ? "active" : ""}`}
                  onClick={() => {
                    setHarness(opt.id);
                    if (copied) setCopied(false);
                  }}
                >
                  <span className="invite-harness-name">
                    {lang === "en" ? opt.labelEn : opt.labelZh}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="invite-field">
          <span className="invite-label">{tr(lang, "邀请提示词预览", "Prompt Preview")}</span>
          <pre className="invite-prompt-preview">{promptText}</pre>
        </div>

        <div className="invite-modal-footer">
          <span className="muted-xs">
            {copied
              ? tr(lang, "✓ 已复制到剪贴板，去目标会话粘贴即可", "✓ Copied — paste into the target session")
              : tr(lang, "按 Enter 复制 · 按 Esc 关闭", "Enter to copy · Esc to close")}
          </span>
          <div className="row-gap">
            <button type="button" className="btn-ghost-xs" onClick={onClose}>
              {tr(lang, "取消", "Cancel")}
            </button>
            <button
              type="submit"
              className={copied ? "btn-primary invite-copy-ok" : "btn-primary"}
              disabled={Boolean(validation.error)}
            >
              {copied
                ? tr(lang, "✓ 已复制提示词", "✓ Copied")
                : tr(lang, "复制邀请提示词", "Copy Invite Prompt")}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
};
