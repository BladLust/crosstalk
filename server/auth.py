from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from typing import Any

from fastapi import HTTPException
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    options_to_json_dict,
)
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    PublicKeyCredentialHint,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from . import config
from .db import utc_now_iso

_CHALLENGE_LOCK = threading.RLock()
_REG_CHALLENGES: dict[str, dict[str, Any]] = {}
_AUTH_CHALLENGES: dict[str, dict[str, Any]] = {}
_MAX_CHALLENGES = 128

RP_NAME = "Agent Chatroom"
# Derived from the configured name so an existing Touch ID binding keeps matching.
HUMAN_USER_ID = f"agent-chatroom-{config.HUMAN_HANDLE.lower()}-v1".encode()


def _prune_challenges(store: dict[str, dict[str, Any]]) -> None:
    now = time.time()
    expired = [k for k, v in store.items() if v["expires_at"] <= now]
    for k in expired:
        store.pop(k, None)
    if len(store) > _MAX_CHALLENGES:
        oldest = sorted(store.items(), key=lambda kv: kv[1]["expires_at"])
        for k, _ in oldest[: len(store) - _MAX_CHALLENGES]:
            store.pop(k, None)


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    salt_bytes = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt_bytes,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return base64.b64encode(dk).decode("ascii"), base64.b64encode(salt_bytes).decode("ascii")


def has_password(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM auth_config WHERE id = 1").fetchone()
    return row is not None


def verify_password(conn: sqlite3.Connection, password: str) -> bool:
    if not password:
        return False
    row = conn.execute("SELECT password_hash, salt FROM auth_config WHERE id = 1").fetchone()
    if row is None:
        return False
    salt_bytes = base64.b64decode(row["salt"])
    expected_hash = row["password_hash"]
    computed_hash, _ = hash_password(password, salt=salt_bytes)
    return hmac.compare_digest(expected_hash, computed_hash)


def set_initial_password(conn: sqlite3.Connection, password: str) -> None:
    if len(password) < 4:
        raise HTTPException(status_code=400, detail="密码长度至少 4 位")
    if has_password(conn):
        raise HTTPException(status_code=409, detail="密码已初始化，请使用修改密码接口")
    pw_hash, salt = hash_password(password)
    conn.execute(
        "INSERT INTO auth_config (id, password_hash, salt, updated_at) VALUES (1, ?, ?, ?)",
        (pw_hash, salt, utc_now_iso()),
    )


def change_password(conn: sqlite3.Connection, current_password: str, new_password: str) -> None:
    if not verify_password(conn, current_password):
        raise HTTPException(status_code=401, detail="当前密码错误")
    if len(new_password) < 4:
        raise HTTPException(status_code=400, detail="新密码长度至少 4 位")
    pw_hash, salt = hash_password(new_password)
    conn.execute(
        "UPDATE auth_config SET password_hash = ?, salt = ?, updated_at = ? WHERE id = 1",
        (pw_hash, salt, utc_now_iso()),
    )


def list_credentials(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT credential_id, label, sign_count, transports_json, created_at, last_used_at
        FROM webauthn_credentials
        ORDER BY created_at ASC
        """
    ).fetchall()
    return [
        {
            "credential_id": r["credential_id"],
            "label": r["label"],
            "sign_count": r["sign_count"],
            "transports": json.loads(r["transports_json"] or '["internal"]'),
            "created_at": r["created_at"],
            "last_used_at": r["last_used_at"],
        }
        for r in rows
    ]


def _resolve_rp_and_origin(origin_header: str | None, host_header: str | None) -> tuple[str, str]:
    """
    Determine WebAuthn RP ID and expected Origin.
    WebAuthn requires a domain hostname (e.g. 'localhost'), not raw IP '127.0.0.1'.
    """
    if origin_header:
        origin = origin_header.rstrip("/")
        # Parse host out of origin
        without_scheme = origin.split("://", 1)[-1]
        hostname = without_scheme.split(":", 1)[0].lower()
    elif host_header:
        hostname = host_header.split(":", 1)[0].lower()
        origin = f"http://{host_header}"
    else:
        hostname = "localhost"
        origin = f"http://localhost:{config.DEFAULT_PORT}"

    if hostname in ("127.0.0.1", "::1", "[::1]"):
        raise HTTPException(
            status_code=400,
            detail=f"WebAuthn Touch ID 必须通过 http://localhost:{config.DEFAULT_PORT} 访问，不能使用 IP 地址",
        )
    return hostname, origin


def create_registration_options(
    conn: sqlite3.Connection,
    password: str,
    label: str,
    origin_header: str | None,
    host_header: str | None,
) -> dict[str, Any]:
    if not has_password(conn):
        raise HTTPException(status_code=400, detail=f"请先设置 {config.HUMAN_HANDLE} 账号密码后再绑定 Touch ID")
    if not verify_password(conn, password):
        raise HTTPException(status_code=401, detail="密码验证失败")

    rp_id, origin = _resolve_rp_and_origin(origin_header, host_header)
    existing = list_credentials(conn)
    exclude_creds = [
        PublicKeyCredentialDescriptor(id=base64url_to_bytes(c["credential_id"]))
        for c in existing
    ]

    opts = generate_registration_options(
        rp_id=rp_id,
        rp_name=RP_NAME,
        user_id=HUMAN_USER_ID,
        user_name=config.HUMAN_HANDLE,
        user_display_name=config.HUMAN_HANDLE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            user_verification=UserVerificationRequirement.REQUIRED,
            resident_key=ResidentKeyRequirement.PREFERRED,
        ),
        exclude_credentials=exclude_creds or None,
        hints=[PublicKeyCredentialHint.CLIENT_DEVICE],
        timeout=60000,
    )

    challenge_id = secrets.token_urlsafe(24)
    with _CHALLENGE_LOCK:
        _prune_challenges(_REG_CHALLENGES)
        _REG_CHALLENGES[challenge_id] = {
            "challenge": opts.challenge,
            "label": (label or "Mac Touch ID").strip()[:64],
            "rp_id": rp_id,
            "origin": origin,
            "expires_at": time.time() + config.CHALLENGE_TTL_SECONDS,
        }

    return {
        "challenge_id": challenge_id,
        "options": options_to_json_dict(opts),
        "expires_in": config.CHALLENGE_TTL_SECONDS,
    }


def verify_and_store_registration(
    conn: sqlite3.Connection,
    challenge_id: str,
    credential: dict[str, Any],
) -> dict[str, Any]:
    with _CHALLENGE_LOCK:
        _prune_challenges(_REG_CHALLENGES)
        entry = _REG_CHALLENGES.pop(challenge_id, None)
    if entry is None or entry["expires_at"] <= time.time():
        raise HTTPException(status_code=400, detail="Touch ID 注册 challenge 已失效，请重试")

    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=entry["challenge"],
            expected_rp_id=entry["rp_id"],
            expected_origin=entry["origin"],
            require_user_presence=True,
            require_user_verification=True,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Touch ID 注册校验失败: {exc}") from exc

    cred_id_str = bytes_to_base64url(verified.credential_id)
    now = utc_now_iso()
    conn.execute(
        """
        INSERT OR REPLACE INTO webauthn_credentials
            (credential_id, public_key, sign_count, label, transports_json, created_at, last_used_at)
        VALUES (?, ?, ?, ?, ?, ?, NULL)
        """,
        (
            cred_id_str,
            verified.credential_public_key,
            verified.sign_count,
            entry["label"],
            json.dumps(["internal"]),
            now,
        ),
    )
    return {
        "credential_id": cred_id_str,
        "label": entry["label"],
        "created_at": now,
    }


def delete_credential(conn: sqlite3.Connection, credential_id: str, password: str) -> None:
    if not verify_password(conn, password):
        raise HTTPException(status_code=401, detail="密码验证失败")
    cur = conn.execute(
        "DELETE FROM webauthn_credentials WHERE credential_id = ?",
        (credential_id,),
    )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="未找到该 Touch ID 凭证")


def create_auth_challenge(
    conn: sqlite3.Connection,
    origin_header: str | None,
    host_header: str | None,
) -> dict[str, Any] | None:
    creds = list_credentials(conn)
    if not creds:
        return None
    rp_id, origin = _resolve_rp_and_origin(origin_header, host_header)
    allow_creds = [
        PublicKeyCredentialDescriptor(
            id=base64url_to_bytes(c["credential_id"]),
            transports=[AuthenticatorTransport.INTERNAL],
        )
        for c in creds
    ]
    opts = generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=allow_creds,
        user_verification=UserVerificationRequirement.REQUIRED,
        timeout=60000,
    )
    challenge_id = secrets.token_urlsafe(24)
    with _CHALLENGE_LOCK:
        _prune_challenges(_AUTH_CHALLENGES)
        _AUTH_CHALLENGES[challenge_id] = {
            "challenge": opts.challenge,
            "rp_id": rp_id,
            "origin": origin,
            "expires_at": time.time() + config.CHALLENGE_TTL_SECONDS,
        }
    return {
        "challenge_id": challenge_id,
        "options": options_to_json_dict(opts),
        "expires_in": config.CHALLENGE_TTL_SECONDS,
    }


def verify_human_send_auth(
    conn: sqlite3.Connection,
    auth_payload: dict[str, Any] | None,
) -> str:
    """
    Zero-cookie per-message verification for the human user.
    Accepts either:
      - {"method": "webauthn", "challenge_id": "...", "credential": {...}}
      - {"method": "password", "password": "..."}
    Returns verified method name ("webauthn" or "password") or raises HTTP 401/400.
    """
    if not has_password(conn):
        raise HTTPException(status_code=400, detail=f"请先设置 {config.HUMAN_HANDLE} 密码后再发送消息")
    if not auth_payload or not isinstance(auth_payload, dict):
        raise HTTPException(status_code=401, detail="发送消息必须提供 Touch ID 或密码验证")

    method = (auth_payload.get("method") or "").lower()
    if method == "password":
        if not verify_password(conn, str(auth_payload.get("password") or "")):
            raise HTTPException(status_code=401, detail="密码错误")
        return "password"

    if method == "webauthn":
        challenge_id = str(auth_payload.get("challenge_id") or "")
        credential = auth_payload.get("credential")
        if not challenge_id or not isinstance(credential, dict):
            raise HTTPException(status_code=401, detail="缺少 Touch ID 签名参数")
        with _CHALLENGE_LOCK:
            _prune_challenges(_AUTH_CHALLENGES)
            entry = _AUTH_CHALLENGES.pop(challenge_id, None)
        if entry is None or entry["expires_at"] <= time.time():
            raise HTTPException(status_code=401, detail="Touch ID challenge 已过期或已使用，请重试")

        cred_id = str(credential.get("id") or credential.get("rawId") or "")
        row = conn.execute(
            "SELECT credential_id, public_key, sign_count FROM webauthn_credentials WHERE credential_id = ?",
            (cred_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="未识别的 Touch ID 凭证")

        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=entry["challenge"],
                expected_rp_id=entry["rp_id"],
                expected_origin=entry["origin"],
                credential_public_key=bytes(row["public_key"]),
                credential_current_sign_count=int(row["sign_count"]),
                require_user_verification=True,
            )
        except Exception as exc:
            raise HTTPException(status_code=401, detail=f"Touch ID 验证失败: {exc}") from exc

        conn.execute(
            "UPDATE webauthn_credentials SET sign_count = ?, last_used_at = ? WHERE credential_id = ?",
            (verified.new_sign_count, utc_now_iso(), cred_id),
        )
        return "webauthn"

    raise HTTPException(status_code=401, detail="不支持的验证方式，请使用 Touch ID 或密码")
