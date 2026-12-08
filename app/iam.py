"""Principal authentication for the S2-IAM stand-in.

The API never trusts a bare `X-Role`/`X-Org-Id` pair: those headers can be typed by anyone
who can reach the port, which would be privilege escalation (a sales rep could claim
`sys_admin`). By default the principal must be **signed by the identity gateway**:

    X-Principal:     base64url(JSON claims)   {"org_id": "...", "role": "site_lead",
                                               "user": "...", "site_id": "..." | null,
                                               "iat": 1765000000, "exp": 1765000300}
    X-IAM-Signature: hex HMAC-SHA256(IAM_SHARED_SECRET, X-Principal)

The signature and the expiry are verified on every request, and `X-Role` is ignored, so a
client cannot promote itself. When S2-IAM is delivered, the gateway either keeps minting
this header or `get_principal` is swapped for the IAM SDK call — the rest of the API is
unchanged.

`AUTH_MODE=stub` (plain headers) exists only for local development and the test suite; the
process refuses to start with it when `APP_ENV=production`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import time
from typing import Any

from app.config import SettingsError
from app.schemas import Principal

AUTH_MODES = ("hmac", "stub")
MIN_SECRET_LENGTH = 16


class AuthError(Exception):
    """401 for a missing/invalid identity, 403 for a role the API does not know."""

    def __init__(self, detail: str, status_code: int = 401) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def resolve_auth_config(override_mode: str | None = None) -> tuple[str, str | None]:
    mode = (override_mode or os.environ.get("AUTH_MODE", "hmac")).strip().lower()
    if mode not in AUTH_MODES:
        raise SettingsError(f"AUTH_MODE 必须是 {AUTH_MODES} 之一，收到 {mode!r}")
    if mode == "stub" and os.environ.get("APP_ENV", "").strip().lower() == "production":
        raise SettingsError(
            "AUTH_MODE=stub 不允许在生产环境启动：明文 X-Role 可被伪造，请使用 AUTH_MODE=hmac"
        )
    secret = os.environ.get("IAM_SHARED_SECRET")
    if mode == "hmac":
        if not secret or len(secret) < MIN_SECRET_LENGTH:
            raise SettingsError(
                f"IAM_SHARED_SECRET 未设置或过短（至少 {MIN_SECRET_LENGTH} 个字符）；"
                "身份必须由网关签名，不能信任客户端自报的角色"
            )
        return mode, secret
    return mode, None


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def sign_principal(claims: dict[str, Any], secret: str) -> tuple[str, str]:
    """Mint (X-Principal, X-IAM-Signature) the way the gateway does. Used by tests/demo."""
    payload = _b64encode(
        json.dumps(claims, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
    )
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return payload, signature


def _canonical(claims: dict[str, Any]) -> Principal:
    org_id, role = claims.get("org_id"), claims.get("role")
    user = claims.get("user") or "unknown"
    site_id = claims.get("site_id") or None
    if not isinstance(org_id, str) or not org_id.strip():
        raise AuthError("身份负载缺少 org_id")
    if not isinstance(role, str) or not role.strip():
        raise AuthError("身份负载缺少 role")
    if not isinstance(user, str):
        raise AuthError("身份负载的 user 不合法")
    if site_id is not None and not isinstance(site_id, str):
        raise AuthError("身份负载的 site_id 不合法")
    return Principal(org_id=org_id.strip(), role=role.strip(), user=user.strip() or "unknown",
                     site_id=site_id)


def verify_principal(
    principal_header: str | None,
    signature: str | None,
    secret: str,
    *,
    now: float | None = None,
    max_ttl_seconds: int = 3600,
) -> Principal:
    if not principal_header or not signature:
        raise AuthError("缺少身份：需要网关签发的 X-Principal 与 X-IAM-Signature")
    expected = hmac.new(secret.encode(), principal_header.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.strip().lower()):
        raise AuthError("身份签名无效")
    try:
        claims = json.loads(_b64decode(principal_header))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise AuthError("身份负载不是合法的 base64 JSON") from exc
    if not isinstance(claims, dict):
        raise AuthError("身份负载必须是 JSON 对象")

    current = int(now if now is not None else time.time())
    expires = claims.get("exp")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        raise AuthError("身份缺少过期时间 exp")
    if int(expires) < current:
        raise AuthError("身份已过期")
    if int(expires) - current > max_ttl_seconds:
        raise AuthError("身份有效期过长，请由网关重新签发")

    principal = _canonical(claims)
    from app.price_rules import READ_ROLES

    if principal.role not in READ_ROLES:
        raise AuthError(f"角色 {principal.role!r} 无权访问价格规则集", status_code=403)
    return principal
