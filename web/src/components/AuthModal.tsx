import React, { useState } from "react";
import { api } from "../api";
import type { AuthStatus } from "../types";
import {
  isWebAuthnSupported,
  prepareCreationOptions,
  serializeRegistrationCredential,
} from "../webauthn";

interface Props {
  open: boolean;
  authStatus: AuthStatus | null;
  onClose: () => void;
  onUpdated: () => Promise<void>;
}

export const AuthModal: React.FC<Props> = ({ open, authStatus, onClose, onUpdated }) => {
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

  if (!open || !authStatus) return null;
  const humanName = authStatus.human_handle || "Human";

  const isLocalhost = window.location.hostname === "localhost";
  const webauthnOk = isWebAuthnSupported() && isLocalhost;

  const handleSetupPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrMsg(null);
    setStatusMsg(null);
    if (setupPw1.length < 4) {
      setErrMsg("密码至少 4 位");
      return;
    }
    if (setupPw1 !== setupPw2) {
      setErrMsg("两次输入不一致");
      return;
    }
    setBusy(true);
    try {
      await api.setupPassword(setupPw1);
      setRegPw(setupPw1);
      setSetupPw1("");
      setSetupPw2("");
      setStatusMsg(`${humanName} 密码已初始化！现在可以在下方绑定 Apple Touch ID。`);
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
      setStatusMsg("验证通过！请点击下方「立即按 Touch ID 绑定」完成指纹登记。");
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
        setErrMsg("已取消 Touch ID 绑定");
        return;
      }
      setBusy(true);
      const serialized = serializeRegistrationCredential(cred);
      await api.webauthnRegisterVerify(challengeId, serialized);
      setPreparedReg(null);
      setRegPw("");
      setStatusMsg("Touch ID 绑定成功！之后发送消息只需轻触指纹，全程零 Cookie。");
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
      setErrMsg("请先在下方输入当前密码以移除凭证");
      return;
    }
    setBusy(true);
    try {
      await api.webauthnDeleteCredential(credId, delPw);
      setDelPw("");
      setStatusMsg("已移除该 Touch ID 凭证");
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
      setStatusMsg("密码已修改");
    } catch (ex) {
      setErrMsg(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2>{humanName} 身份安全设置</h2>
            <p className="modal-sub">
              零 Cookie 架构 · 仅在发送消息时逐条验证 Touch ID 或密码
            </p>
          </div>
          <button type="button" className="btn-ghost-xs" onClick={onClose}>
            关闭
          </button>
        </div>

        {statusMsg && <div className="alert-ok">{statusMsg}</div>}
        {errMsg && <div className="alert-err">{errMsg}</div>}

        {!authStatus.password_configured ? (
          <form className="auth-section" onSubmit={handleSetupPassword}>
            <h3>第一步：设置 {humanName} 密码</h3>
            <p className="muted-sm">密码仅存加盐 scrypt 哈希，任何 Agent 无法接触明文。</p>
            <input
              type="password"
              autoComplete="new-password"
              placeholder="设置密码（至少 4 位）"
              value={setupPw1}
              onChange={(e) => setSetupPw1(e.target.value)}
              className="input-md"
              required
            />
            <input
              type="password"
              autoComplete="new-password"
              placeholder="再次确认密码"
              value={setupPw2}
              onChange={(e) => setSetupPw2(e.target.value)}
              className="input-md"
              required
            />
            <button type="submit" className="btn-primary" disabled={busy}>
              初始化密码
            </button>
          </form>
        ) : (
          <>
            <div className="auth-section">
              <h3>Apple Touch ID 指纹发送（WebAuthn）</h3>
              {!isLocalhost && (
                <div className="alert-err">
                  当前访问地址不是 <code>localhost</code>，Safari 要求通过{" "}
                  <a href={`http://localhost:${window.location.port || "42917"}`}>
                    http://localhost:{window.location.port || "42917"}
                  </a>{" "}
                  使用 Touch ID。
                </div>
              )}

              {authStatus.credentials.length > 0 && (
                <div className="cred-list">
                  {authStatus.credentials.map((c) => (
                    <div key={c.credential_id} className="cred-row">
                      <div>
                        <div className="cred-label">{c.label}</div>
                        <div className="cred-meta">
                          ID: {c.credential_id.slice(0, 12)}… · 上次使用:{" "}
                          {c.last_used_at ? new Date(c.last_used_at).toLocaleString() : "尚未使用"}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-danger-xs"
                        onClick={() => handleDeleteCred(c.credential_id)}
                        disabled={busy}
                      >
                        移除
                      </button>
                    </div>
                  ))}
                  <input
                    type="password"
                    placeholder="如需移除上方凭证，先在此输入当前密码"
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
                    placeholder="设备名称（如 Mac Touch ID）"
                    value={regLabel}
                    onChange={(e) => setRegLabel(e.target.value)}
                    className="input-md"
                  />
                  <input
                    type="password"
                    autoComplete="current-password"
                    placeholder={`输入当前 ${humanName} 密码以授权绑定指纹`}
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
                    1. 验证密码并准备 Touch ID
                  </button>
                </form>
              ) : (
                <div className="touchid-ready-box">
                  <p className="muted-sm">已就绪，点击下方按钮立即呼出 Safari Touch ID 弹窗：</p>
                  <div className="row-gap">
                    <button
                      type="button"
                      className="btn-touchid"
                      onClick={handleExecuteTouchIdRegister}
                      disabled={busy}
                    >
                      2. 立即按 Touch ID 绑定
                    </button>
                    <button
                      type="button"
                      className="btn-ghost-xs"
                      onClick={() => setPreparedReg(null)}
                    >
                      取消
                    </button>
                  </div>
                </div>
              )}
            </div>

            <form className="auth-section" onSubmit={handleChangePassword}>
              <h3>修改密码</h3>
              <input
                type="password"
                autoComplete="current-password"
                placeholder="当前密码"
                value={curPw}
                onChange={(e) => setCurPw(e.target.value)}
                className="input-md"
                required
              />
              <input
                type="password"
                autoComplete="new-password"
                placeholder="新密码（至少 4 位）"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                className="input-md"
                required
              />
              <button type="submit" className="btn-secondary" disabled={busy}>
                更新密码
              </button>
            </form>
          </>
        )}
      </div>
    </div>
  );
};
