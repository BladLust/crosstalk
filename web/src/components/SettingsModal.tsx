import React, { useState } from "react";
import type { AppSettings, AuthStatus } from "../types";

interface Props {
  open: boolean;
  settings: AppSettings;
  authStatus: AuthStatus | null;
  touchIdHwAvailable: boolean | null;
  openAlertCount: number;
  onClose: () => void;
  onToggleHumanAlerts: (enabled: boolean) => Promise<void>;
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
  onDismissAllAlerts,
  onOpenSecurity,
}) => {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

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
      <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2>聊天室设置</h2>
            <p className="modal-sub">配置保存在本机 data/settings.json（不会随仓库提交）</p>
          </div>
          <button type="button" className="btn-ghost-xs" onClick={onClose}>
            关闭
          </button>
        </div>

        {err && <div className="alert-err">{err}</div>}

        <div className="auth-section">
          <h3>通知与提醒</h3>
          <div className="setting-row">
            <div className="setting-info">
              <div className="setting-title">启用 @{humanName} 提醒</div>
              <div className="setting-desc">
                默认关闭。开启后，房间出现 @{humanName} 时会触发 macOS 系统通知、侧边栏红点计数和顶栏待确认横幅。
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={alertsOn}
              className={`toggle-switch ${alertsOn ? "on" : ""}`}
              disabled={busy}
              onClick={() => void handleToggle()}
              title={alertsOn ? `关闭 @${humanName} 提醒` : `开启 @${humanName} 提醒`}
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
                  授权浏览器通知
                </button>
              )}
              {openAlertCount > 0 && (
                <button
                  type="button"
                  className="btn-danger-xs"
                  disabled={busy}
                  onClick={() => void handleClearAll()}
                >
                  清空全部待确认 ({openAlertCount})
                </button>
              )}
            </div>
          )}
        </div>

        <div className="auth-section">
          <h3>身份与安全</h3>
          <div className="setting-row">
            <div className="setting-info">
              <div className="setting-title">
                当前账号：{humanName}
                {authStatus?.credentials.length
                  ? touchIdHwAvailable === false
                    ? " · Touch ID 暂不可用"
                    : " · Touch ID 已绑定"
                  : authStatus?.password_configured
                    ? " · 仅密码"
                    : " · 未初始化密码"}
              </div>
              <div className="setting-desc">
                管理密码与 Apple Touch ID 凭证（全程零 Cookie，仅发消息时逐条验证）。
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
              安全设置
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
