"""Identity must not be spoofable: signed principals only, expiry, and a hard startup guard.

There is no plain-header mode to test any more: `X-Role`/`X-Org-Id` are not read by the API,
and `AUTH_MODE` accepts only `hmac`. The tests below pin that down.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.config import SettingsError
from app.iam import AuthError, resolve_auth_config, sign_principal, verify_principal
from app.main import create_app
from tests.conftest import DETAILS, IAM_SECRET, signed_headers

BASE = "/api/sales/price-rule-sets"

# Exactly what a hostile client would try after the old plain-header mode was removed.
PLAIN_HEADERS = {
    "X-Role": "sys_admin",
    "X-User": "intruder",
    "X-Org-Id": "org-1",
    "X-Site-Id": "site-1",
}


def _create_body() -> dict:
    return {"site_id": "site-1", "effective_from": "2030-01-01", "details": DETAILS}


def test_signed_principal_can_read(client: TestClient) -> None:
    response = client.get(BASE, headers=signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 300}))
    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_plain_role_headers_are_not_auth(client: TestClient) -> None:
    """Typing X-Role: sys_admin must not get in — the header is not read at all."""
    response = client.get(BASE, headers=PLAIN_HEADERS)
    assert response.status_code == 401
    assert "身份" in response.json()["detail"]


def test_plain_headers_cannot_write_either(client: TestClient) -> None:
    assert client.post(BASE, json=_create_body(), headers=PLAIN_HEADERS).status_code == 401


def test_forged_signature_is_401(client: TestClient) -> None:
    headers = signed_headers()
    headers["X-IAM-Signature"] = "0" * 64
    assert client.get(BASE, headers=headers).status_code == 401


def test_tampered_payload_is_401(client: TestClient) -> None:
    """Self-promotion: swap the signed claims for a sys_admin payload."""
    good = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 300})
    evil_payload, _ = sign_principal(
        {"org_id": "org-1", "role": "sys_admin", "user": "rep-1", "exp": int(time.time()) + 300},
        IAM_SECRET,
    )
    headers = {"X-Principal": evil_payload, "X-IAM-Signature": good["X-IAM-Signature"]}
    assert client.get(BASE, headers=headers).status_code == 401


def test_expired_principal_is_401(client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) - 1})
    assert client.get(BASE, headers=headers).status_code == 401


def test_overlong_ttl_is_401(client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 7200})
    assert client.get(BASE, headers=headers).status_code == 401


def test_unknown_role_is_403(client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "intern", "user": "x", "exp": int(time.time()) + 300})
    assert client.get(BASE, headers=headers).status_code == 403


def test_signed_sales_rep_cannot_write(client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 300})
    response = client.post(BASE, json=_create_body(), headers=headers)
    assert response.status_code == 403


def test_signed_site_scope_is_enforced(client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "site_lead", "user": "lead-1", "site_id": "site-1",
         "exp": int(time.time()) + 300})
    assert client.post(BASE, json=_create_body(), headers=headers).status_code == 201
    other = {**_create_body(), "site_id": "site-2"}
    assert client.post(BASE, json=other, headers=headers).status_code == 404


def test_verify_principal_round_trip() -> None:
    payload, signature = sign_principal(
        {"org_id": "org-9", "role": "sys_admin", "user": "admin",
         "iat": 1_999_998_000, "exp": 2_000_000_000},
        IAM_SECRET,
    )
    principal = verify_principal(payload, signature, IAM_SECRET, now=1_999_999_000)
    assert (principal.org_id, principal.role, principal.user) == ("org-9", "sys_admin", "admin")


def test_missing_issued_at_is_401(client: TestClient) -> None:
    """A gateway that mints a token without iat proves nothing about its lifetime."""
    claims = {"org_id": "org-1", "role": "sales_rep", "user": "rep-1",
              "exp": int(time.time()) + 300}
    payload = base64.urlsafe_b64encode(
        json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
    ).rstrip(b"=").decode()
    signature = hmac.new(IAM_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    headers = {"X-Principal": payload, "X-IAM-Signature": signature}
    assert client.get(BASE, headers=headers).status_code == 401


def test_token_lifetime_is_bounded_from_issuance(client: TestClient) -> None:
    """exp - iat above one hour is refused even when exp alone looks acceptable."""
    issued = int(time.time())
    headers = signed_headers({"org_id": "org-1", "role": "sales_rep", "user": "rep-1",
                              "iat": issued - 7_200, "exp": issued + 60})
    assert client.get(BASE, headers=headers).status_code == 401


def test_future_issued_at_is_401(client: TestClient) -> None:
    headers = signed_headers({"org_id": "org-1", "role": "sales_rep", "user": "rep-1",
                              "iat": int(time.time()) + 600, "exp": int(time.time()) + 900})
    assert client.get(BASE, headers=headers).status_code == 401


def test_missing_signature_is_auth_error() -> None:
    with pytest.raises(AuthError) as info:
        verify_principal("payload", None, IAM_SECRET)
    assert info.value.status_code == 401


def test_resolve_auth_config_returns_the_secret() -> None:
    assert resolve_auth_config() == IAM_SECRET


@pytest.mark.parametrize("mode", ["stub", "none", "plain"])
def test_only_hmac_is_an_accepted_auth_mode(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The plain-header mode is gone: asking for it is a configuration error, not a fallback."""
    monkeypatch.setenv("AUTH_MODE", mode)
    application = create_app()
    with pytest.raises(SettingsError), TestClient(application):
        pass


def test_missing_secret_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IAM_SHARED_SECRET", raising=False)
    application = create_app()
    with pytest.raises(SettingsError), TestClient(application):
        pass


def test_short_secret_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IAM_SHARED_SECRET", "too-short")
    application = create_app()
    with pytest.raises(SettingsError), TestClient(application):
        pass
