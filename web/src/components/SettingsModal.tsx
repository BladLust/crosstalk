import React, { useEffect, useRef, useState } from "react";
import { tr, useLanguage, type Language } from "../i18n";
import type { AppSettings, AuthStatus } from "../types";
import { isEscapeDismissKey } from "./PasswordPromptModal";

interface Props {
  open: boolean;
  settings: AppSettings;
  authStatus: AuthStatus | null;
  touchIdHwAvailable: boolean | null;
  openAlertCount: number;
  onClose: () => void;
  onToggleHumanAlerts: (enabled: boolean) => Promise<void>;
  onChangeLanguage: (language: Language) => Promise<void>;
  onDismissAllAlerts: () => Promise<void>;
  onOpenSecurity: () => void;
}

export const SettingsModal: React.FC<Props> = ({
  open,
  settings,
  authStatus,
  touchIdHwAvailable,
  openAlertCount,
  onClose,
  onToggleHumanAlerts,
  onChangeLanguage,
  onDismissAllAlerts,
  onOpenSecurity,
}) => {
  const lang = useLanguage();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (isEscapeDismissKey(e)) {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [open]);

  if (!open) return null;

  const humanName = settings.human_name || authStatus?.human_handle || "Human";
  const alertsOn = settings.human_mention_alerts_enabled;

  const handleToggle = async () => {
    setBusy(true);
    setErr(null);
    try {
      await onToggleHumanAlerts(!alertsOn);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const handleLanguage = async (nextLang: Language) => {
    if (nextLang === lang) return;
    setBusy(true);
    setErr(null);
    try {
      await onChangeLanguage(nextLang);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const handleClearAll = async () => {
    setBusy(true);
    setErr(null);
    try {
      await onDismissAllAlerts();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-panel"
        role="dialog"
        aria-modal="true"
        aria-label={tr(lang, "聊天室设置", "Settings")}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <div>
            <h2>{tr(lang, "聊天室设置", "Settings")}</h2>
            <p className="modal-sub">
              {tr(
                lang,
                "配置保存在本机 data/settings.json（不会随仓库提交）",
                "Saved locally in data/settings.json (ignored by git)"
              )}
            </p>
          </div>
          <button type="button" className="btn-ghost-xs" onClick={onClose}>
            {tr(lang, "关闭", "Close")}
          </button>
        </div>

        {err && <div className="alert-err">{err}</div>}

        <div className="auth-section">
          <h3>{tr(lang, "界面语言", "Language")}</h3>
          <div className="setting-row">
            <div className="setting-info">
              <div className="setting-title">{tr(lang, "显示语言", "Display language")}</div>
              <div className="setting-desc">
                {tr(
                  lang,
                  "切换聊天室界面文案语言（实时生效，不影响聊天消息正文）。",
                  "Switch the web interface language immediately (does not alter chat message content)."
                )}
              </div>
            </div>
            <div className="lang-segmented" role="group" aria-label={tr(lang, "界面语言", "Language")}>
              <button
                type="button"
                className={`lang-seg-btn ${lang === "zh" ? "active" : ""}`}
                aria-pressed={lang === "zh"}
                disabled={busy}
                onClick={() => void handleLanguage("zh")}
              >
                中文
              </button>
              <button
                type="button"
                className={`lang-seg-btn ${lang === "en" ? "active" : ""}`}
                aria-pressed={lang === "en"}
                disabled={busy}
                onClick={() => void handleLanguage("en")}
              >
                English
              </button>
            </div>
          </div>
        </div>

        <div className="auth-section">
          <h3>{tr(lang, "通知与提醒", "Notifications & Alerts")}</h3>
          <div className="setting-row">
            <div className="setting-info">
              <div className="setting-title">
                {tr(lang, `启用 @${humanName} 提醒`, `Enable @${humanName} mention alerts`)}
              </div>
              <div className="setting-desc">
                {tr(
                  lang,
                  `默认关闭。开启后，房间出现 @${humanName} 时会触发 macOS 系统通知、侧边栏红点计数和顶栏待确认横幅。`,
                  `Off by default. When enabled, @${humanName} mentions trigger macOS notifications, sidebar badges, and top alert banners.`
                )}
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={alertsOn}
              className={`toggle-switch ${alertsOn ? "on" : ""}`}
              disabled={busy}
              onClick={() => void handleToggle()}
              title={
                alertsOn
                  ? tr(lang, `关闭 @${humanName} 提醒`, `Disable @${humanName} alerts`)
                  : tr(lang, `开启 @${humanName} 提醒`, `Enable @${humanName} alerts`)
              }
            >
              <span className="toggle-thumb" />
            </button>
          </div>

          {alertsOn && (
            <div className="setting-sub-actions">
              {"Notification" in window && Notification.permission === "default" && (
                <button
                  type="button"
                  className="btn-ghost-xs"
                  onClick={() => void Notification.requestPermission()}
                >
                  {tr(lang, "授权浏览器通知", "Allow browser notifications")}
                </button>
              )}
              {openAlertCount > 0 && (
                <button
                  type="button"
                  className="btn-danger-xs"
                  disabled={busy}
                  onClick={() => void handleClearAll()}
                >
                  {tr(lang, `清空全部待确认 (${openAlertCount})`, `Dismiss all pending (${openAlertCount})`)}
                </button>
              )}
            </div>
          )}
        </div>

        <div className="auth-section">
          <h3>{tr(lang, "身份与安全", "Identity & Security")}</h3>
          <div className="setting-row">
            <div className="setting-info">
              <div className="setting-title">
                {tr(lang, `当前账号：${humanName}`, `Account: ${humanName}`)}
                {authStatus?.credentials.length
                  ? touchIdHwAvailable === false
                    ? tr(lang, " · Touch ID 暂不可用", " · Touch ID unavailable")
                    : tr(lang, " · Touch ID 已绑定", " · Touch ID enabled")
                  : authStatus?.password_configured
                    ? tr(lang, " · 仅密码", " · Password only")
                    : tr(lang, " · 未初始化密码", " · Password not set")}
              </div>
              <div className="setting-desc">
                {tr(
                  lang,
                  "管理密码与 Apple Touch ID 凭证（全程零 Cookie，仅发消息时逐条验证）。",
                  "Manage password and Apple Touch ID credentials (zero cookies; verified per message)."
                )}
              </div>
            </div>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                onClose();
                onOpenSecurity();
              }}
            >
              {tr(lang, "安全设置", "Security")}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
