"""Identity must not be spoofable: signed principals, expiry, and the production guard."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.config import SettingsError
from app.iam import AuthError, sign_principal, verify_principal
from app.main import create_app
from tests.conftest import DETAILS, IAM_SECRET, READ_HEADERS, signed_headers

BASE = "/api/sales/price-rule-sets"


def _create_body() -> dict:
    return {"site_id": "site-1", "effective_from": "2030-01-01", "details": DETAILS}


def test_signed_principal_can_read(secure_client: TestClient) -> None:
    response = secure_client.get(BASE, headers=signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 300}))
    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_plain_role_headers_are_ignored_in_hmac_mode(secure_client: TestClient) -> None:
    """A client typing X-Role: sys_admin must not get in."""
    response = secure_client.get(BASE, headers=READ_HEADERS)
    assert response.status_code == 401
    assert "签名" in response.json()["detail"] or "身份" in response.json()["detail"]


def test_forged_signature_is_401(secure_client: TestClient) -> None:
    headers = signed_headers()
    headers["X-IAM-Signature"] = "0" * 64
    assert secure_client.get(BASE, headers=headers).status_code == 401


def test_tampered_payload_is_401(secure_client: TestClient) -> None:
    """Self-promotion: swap the signed claims for a sys_admin payload."""
    good = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 300})
    evil_payload, _ = sign_principal(
        {"org_id": "org-1", "role": "sys_admin", "user": "rep-1", "exp": int(time.time()) + 300},
        IAM_SECRET,
    )
    headers = {"X-Principal": evil_payload, "X-IAM-Signature": good["X-IAM-Signature"]}
    assert secure_client.get(BASE, headers=headers).status_code == 401


def test_expired_principal_is_401(secure_client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) - 1})
    assert secure_client.get(BASE, headers=headers).status_code == 401


def test_overlong_ttl_is_401(secure_client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 7200})
    assert secure_client.get(BASE, headers=headers).status_code == 401


def test_unknown_role_is_403(secure_client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "intern", "user": "x", "exp": int(time.time()) + 300})
    assert secure_client.get(BASE, headers=headers).status_code == 403


def test_signed_sales_rep_cannot_write(secure_client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "sales_rep", "user": "rep-1", "exp": int(time.time()) + 300})
    response = secure_client.post(BASE, json=_create_body(), headers=headers)
    assert response.status_code == 403


def test_signed_site_scope_is_enforced(secure_client: TestClient) -> None:
    headers = signed_headers(
        {"org_id": "org-1", "role": "site_lead", "user": "lead-1", "site_id": "site-1",
         "exp": int(time.time()) + 300})
    assert secure_client.post(BASE, json=_create_body(), headers=headers).status_code == 201
    other = {**_create_body(), "site_id": "site-2"}
    assert secure_client.post(BASE, json=other, headers=headers).status_code == 404


def test_verify_principal_round_trip() -> None:
    payload, signature = sign_principal(
        {"org_id": "org-9", "role": "sys_admin", "user": "admin", "exp": 2_000_000_000},
        IAM_SECRET,
    )
    principal = verify_principal(payload, signature, IAM_SECRET, now=1_999_999_000)
    assert (principal.org_id, principal.role, principal.user) == ("org-9", "sys_admin", "admin")


def test_missing_signature_is_auth_error() -> None:
    with pytest.raises(AuthError) as info:
        verify_principal("payload", None, IAM_SECRET)
    assert info.value.status_code == 401


def test_stub_mode_is_refused_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "stub")
    application = create_app(auth_mode="stub")
    with pytest.raises(SettingsError), TestClient(application):
        pass


def test_hmac_mode_without_a_secret_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IAM_SHARED_SECRET", raising=False)
    application = create_app(auth_mode="hmac")
    with pytest.raises(SettingsError), TestClient(application):
        pass
