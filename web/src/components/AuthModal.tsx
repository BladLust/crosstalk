import React, { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { tr, useLanguage } from "../i18n";
import type { AuthStatus } from "../types";
import {
  isWebAuthnSupported,
  prepareCreationOptions,
  serializeRegistrationCredential,
} from "../webauthn";
import { isEscapeDismissKey } from "./PasswordPromptModal";

interface Props {
  open: boolean;
  authStatus: AuthStatus | null;
  onClose: () => void;
  onUpdated: () => Promise<void>;
}

export const AuthModal: React.FC<Props> = ({ open, authStatus, onClose, onUpdated }) => {
  const lang = useLanguage();
  const [setupPw1, setSetupPw1] = useState("");
  const [setupPw2, setSetupPw2] = useState("");
  const [regPw, setRegPw] = useState("");
  const [regLabel, setRegLabel] = useState("Mac Touch ID");
  const [preparedReg, setPreparedReg] = useState<{
    challengeId: string;
    publicKey: PublicKeyCredentialCreationOptions;
  } | null>(null);

  const [curPw, setCurPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [delPw, setDelPw] = useState("");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const isVisible = open && Boolean(authStatus);

  useEffect(() => {
    if (!isVisible) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (isEscapeDismissKey(e)) {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [isVisible]);

  if (!isVisible || !authStatus) return null;
  const humanName = authStatus.human_handle || "Human";

  const isLocalhost = window.location.hostname === "localhost";
  const webauthnOk = isWebAuthnSupported() && isLocalhost;

  const handleSetupPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrMsg(null);
    setStatusMsg(null);
    if (setupPw1.length < 4) {
      setErrMsg(tr(lang, "密码至少 4 位", "Password must be at least 4 characters"));
      return;
    }
    if (setupPw1 !== setupPw2) {
      setErrMsg(tr(lang, "两次输入不一致", "Passwords do not match"));
      return;
    }
    setBusy(true);
    try {
      await api.setupPassword(setupPw1);
      setRegPw(setupPw1);
      setSetupPw1("");
      setSetupPw2("");
      setStatusMsg(
        tr(
          lang,
          `${humanName} 密码已初始化！现在可以在下方绑定 Apple Touch ID。`,
          `${humanName} password set! You can now register Apple Touch ID below.`
        )
      );
      await onUpdated();
    } catch (ex) {
      setErrMsg(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  /**
   * Step 1 for Safari WebAuthn registration: verify password and pre-decode creation options
   * so Step 2 click invokes navigator.credentials.create() synchronously with ZERO await before it.
   */
  const handlePrepareTouchId = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrMsg(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      const resp = await api.webauthnRegisterOptions(regPw, regLabel.trim() || "Mac Touch ID");
      const publicKey = prepareCreationOptions(resp.options);
      setPreparedReg({ challengeId: resp.challenge_id, publicKey });
      setStatusMsg(
        tr(
          lang,
          "验证通过！请点击下方「立即按 Touch ID 绑定」完成指纹登记。",
          "Verified! Click 'Register Touch ID now' below to enroll."
        )
      );
    } catch (ex) {
      setErrMsg(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  /**
   * Step 2 for Safari WebAuthn registration: synchronous user gesture entry.
   */
  const handleExecuteTouchIdRegister = async () => {
    if (!preparedReg) return;
    setErrMsg(null);
    setStatusMsg(null);
    const { challengeId, publicKey } = preparedReg;
    try {
      // Called directly in click handler with ZERO prior await for Safari user-activation compliance
      const cred = (await navigator.credentials.create({ publicKey })) as PublicKeyCredential | null;
      if (!cred) {
        setErrMsg(tr(lang, "已取消 Touch ID 绑定", "Touch ID registration cancelled"));
        return;
      }
      setBusy(true);
      const serialized = serializeRegistrationCredential(cred);
      await api.webauthnRegisterVerify(challengeId, serialized);
      setPreparedReg(null);
      setRegPw("");
      setStatusMsg(
        tr(
          lang,
          "Touch ID 绑定成功！之后发送消息只需轻触指纹，全程零 Cookie。",
          "Touch ID registered! You can now verify messages with Touch ID (zero cookies)."
        )
      );
      await onUpdated();
    } catch (ex) {
      setPreparedReg(null);
      setErrMsg(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteCred = async (credId: string) => {
    setErrMsg(null);
    setStatusMsg(null);
    if (!delPw) {
      setErrMsg(tr(lang, "请先在下方输入当前密码以移除凭证", "Enter your current password below to remove this credential"));
      return;
    }
    setBusy(true);
    try {
      await api.webauthnDeleteCredential(credId, delPw);
      setDelPw("");
      setStatusMsg(tr(lang, "已移除该 Touch ID 凭证", "Touch ID credential removed"));
      await onUpdated();
    } catch (ex) {
      setErrMsg(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrMsg(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      await api.changePassword(curPw, newPw);
      setCurPw("");
      setNewPw("");
      setStatusMsg(tr(lang, "密码已修改", "Password updated"));
    } catch (ex) {
      setErrMsg(ex instanceof Error ? ex.message : String(ex));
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
        aria-label={tr(lang, `${humanName} 身份安全设置`, `${humanName} Security`)}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <div>
            <h2>{tr(lang, `${humanName} 身份安全设置`, `${humanName} Security`)}</h2>
            <p className="modal-sub">
              {tr(
                lang,
                "零 Cookie 架构 · 仅在发送消息时逐条验证 Touch ID 或密码",
                "Zero-cookie architecture · Touch ID or password verified per message"
              )}
            </p>
          </div>
          <button type="button" className="btn-ghost-xs" onClick={onClose}>
            {tr(lang, "关闭", "Close")}
          </button>
        </div>

        {statusMsg && <div className="alert-ok">{statusMsg}</div>}
        {errMsg && <div className="alert-err">{errMsg}</div>}

        {!authStatus.password_configured ? (
          <form className="auth-section" onSubmit={handleSetupPassword}>
            <h3>{tr(lang, `第一步：设置 ${humanName} 密码`, `Step 1: Set ${humanName} Password`)}</h3>
            <p className="muted-sm">
              {tr(
                lang,
                "密码仅存加盐 scrypt 哈希，任何 Agent 无法接触明文。",
                "Stored only as a salted scrypt hash; agents cannot access it."
              )}
            </p>
            <input
              type="password"
              autoComplete="new-password"
              placeholder={tr(lang, "设置密码（至少 4 位）", "Password (min 4 characters)")}
              value={setupPw1}
              onChange={(e) => setSetupPw1(e.target.value)}
              className="input-md"
              required
            />
            <input
              type="password"
              autoComplete="new-password"
              placeholder={tr(lang, "再次确认密码", "Confirm password")}
              value={setupPw2}
              onChange={(e) => setSetupPw2(e.target.value)}
              className="input-md"
              required
            />
            <button type="submit" className="btn-primary" disabled={busy}>
              {tr(lang, "初始化密码", "Set Password")}
            </button>
          </form>
        ) : (
          <>
            <div className="auth-section">
              <h3>{tr(lang, "Apple Touch ID 指纹发送（WebAuthn）", "Apple Touch ID (WebAuthn)")}</h3>
              {!isLocalhost && (
                <div className="alert-err">
                  {tr(lang, "当前访问地址不是 ", "Current host is not ")}
                  <code>localhost</code>
                  {tr(lang, "，Safari 要求通过 ", "; Safari requires ")}
                  <a href={`http://localhost:${window.location.port || "42917"}`}>
                    http://localhost:{window.location.port || "42917"}
                  </a>
                  {tr(lang, " 使用 Touch ID。", " for Touch ID.")}
                </div>
              )}

              {authStatus.credentials.length > 0 && (
                <div className="cred-list">
                  {authStatus.credentials.map((c) => (
                    <div key={c.credential_id} className="cred-row">
                      <div>
                        <div className="cred-label">{c.label}</div>
                        <div className="cred-meta">
                          ID: {c.credential_id.slice(0, 12)}… · {tr(lang, "上次使用: ", "Last used: ")}
                          {c.last_used_at ? new Date(c.last_used_at).toLocaleString() : tr(lang, "尚未使用", "Never")}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-danger-xs"
                        onClick={() => handleDeleteCred(c.credential_id)}
                        disabled={busy}
                      >
                        {tr(lang, "移除", "Remove")}
                      </button>
                    </div>
                  ))}
                  <input
                    type="password"
                    placeholder={tr(lang, "如需移除上方凭证，先在此输入当前密码", "Enter current password to remove a credential")}
                    value={delPw}
                    onChange={(e) => setDelPw(e.target.value)}
                    className="input-sm"
                  />
                </div>
              )}

              {!preparedReg ? (
                <form className="inline-stack" onSubmit={handlePrepareTouchId}>
                  <input
                    type="text"
                    placeholder={tr(lang, "设备名称（如 Mac Touch ID）", "Device name (e.g. Mac Touch ID)")}
                    value={regLabel}
                    onChange={(e) => setRegLabel(e.target.value)}
                    className="input-md"
                  />
                  <input
                    type="password"
                    autoComplete="current-password"
                    placeholder={tr(lang, `输入当前 ${humanName} 密码以授权绑定指纹`, `Current ${humanName} password to authorize Touch ID`)}
                    value={regPw}
                    onChange={(e) => setRegPw(e.target.value)}
                    className="input-md"
                    required
                  />
                  <button
                    type="submit"
                    className="btn-primary"
                    disabled={busy || !webauthnOk}
                  >
                    {tr(lang, "1. 验证密码并准备 Touch ID", "1. Verify password & prepare Touch ID")}
                  </button>
                </form>
              ) : (
                <div className="touchid-ready-box">
                  <p className="muted-sm">
                    {tr(lang, "已就绪，点击下方按钮立即呼出 Safari Touch ID 弹窗：", "Ready — click below to open Safari Touch ID prompt:")}
                  </p>
                  <div className="row-gap">
                    <button
                      type="button"
                      className="btn-touchid"
                      onClick={handleExecuteTouchIdRegister}
                      disabled={busy}
                    >
                      {tr(lang, "2. 立即按 Touch ID 绑定", "2. Register Touch ID now")}
                    </button>
                    <button
                      type="button"
                      className="btn-ghost-xs"
                      onClick={() => setPreparedReg(null)}
                    >
                      {tr(lang, "取消", "Cancel")}
                    </button>
                  </div>
                </div>
              )}
            </div>

            <form className="auth-section" onSubmit={handleChangePassword}>
              <h3>{tr(lang, "修改密码", "Change Password")}</h3>
              <input
                type="password"
                autoComplete="current-password"
                placeholder={tr(lang, "当前密码", "Current password")}
                value={curPw}
                onChange={(e) => setCurPw(e.target.value)}
                className="input-md"
                required
              />
              <input
                type="password"
                autoComplete="new-password"
                placeholder={tr(lang, "新密码（至少 4 位）", "New password (min 4 characters)")}
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                className="input-md"
                required
              />
              <button type="submit" className="btn-secondary" disabled={busy}>
                {tr(lang, "更新密码", "Update Password")}
              </button>
            </form>
          </>
        )}
      </div>
    </div>
  );
};
