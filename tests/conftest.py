"""PostgreSQL fixtures: the schema comes from Alembic, never from create_all."""

from __future__ import annotations

import copy
import datetime as dt
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55533/qa"
)
os.environ.setdefault("APP_TIMEZONE", "Asia/Shanghai")
os.environ.setdefault("IAM_SHARED_SECRET", "test-secret-0123456789")

IAM_SECRET = os.environ["IAM_SHARED_SECRET"]

from app.main import create_app  # noqa: E402

TODAY = dt.date(2026, 12, 5)

WRITE_HEADERS = {"X-Role": "site_lead", "X-User": "lead-1", "X-Org-Id": "org-1"}
READ_HEADERS = {"X-Role": "sales_rep", "X-User": "rep-1", "X-Org-Id": "org-1"}
ADMIN_HEADERS = {"X-Role": "sys_admin", "X-User": "admin-1", "X-Org-Id": "org-1"}

DETAILS: dict[str, Any] = {
    "products": [
        {"product_type": "workstation", "list_price_cents": 200_000,
         "floor_price_cents": 180_000, "free_days": 0, "max_free_days": 7},
        {"product_type": "private_office", "list_price_cents": 2_000_000,
         "floor_price_cents": 1_800_000, "free_days": 7, "max_free_days": 14},
        {"product_type": "meeting_room", "list_price_cents": 50_000,
         "floor_price_cents": 40_000, "free_days": 0, "max_free_days": 0},
        {"product_type": "event_space", "list_price_cents": 500_000,
         "floor_price_cents": 450_000, "free_days": 0, "max_free_days": 3},
    ],
    "term_discounts": [
        {"min_term_months": 12, "bps": 0},
        {"min_term_months": 24, "bps": 500},
        {"min_term_months": 36, "bps": 1000},
    ],
    "payment_adjustments": [
        {"cycle": "monthly", "bps": 0},
        {"cycle": "quarterly", "bps": -200},
        {"cycle": "annual", "bps": -500},
    ],
    "quantity_discounts": [{"min_units": 10, "bps": 200}, {"min_units": 30, "bps": 500}],
    "deposit_months": 2,
}


def alembic_config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    # Explicit attribute wins over DATABASE_URL in migrations/env.py (needed by the
    # round-trip test, which migrates a scratch database in the same process).
    cfg.attributes["database_url"] = url
    return cfg


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    url = os.environ["DATABASE_URL"]
    eng = create_engine(url, pool_pre_ping=True)
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    command.upgrade(alembic_config(url), "head")
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def clean(engine: Engine) -> Iterator[None]:
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE sales_price_rule_sets"))
    yield


@pytest.fixture()
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as sess:
        yield sess


@pytest.fixture()
def client(engine: Engine) -> Iterator[TestClient]:
    """Plain-header mode: local development / the bulk of the API tests."""
    application = create_app(os.environ["DATABASE_URL"], auth_mode="stub")
    with TestClient(application) as test_client:
        yield test_client


@pytest.fixture()
def secure_client(engine: Engine) -> Iterator[TestClient]:
    """Default (production) mode: only gateway-signed principals are accepted."""
    application = create_app(os.environ["DATABASE_URL"], auth_mode="hmac")
    with TestClient(application) as test_client:
        yield test_client


def signed_headers(claims: dict[str, Any] | None = None) -> dict[str, str]:
    import time

    from app.iam import sign_principal

    payload, signature = sign_principal(
        claims or {"org_id": "org-1", "role": "site_lead", "user": "lead-1",
                  "exp": int(time.time()) + 300},
        IAM_SECRET,
    )
    return {"X-Principal": payload, "X-IAM-Signature": signature}


@pytest.fixture()
def details() -> dict[str, Any]:
    return copy.deepcopy(DETAILS)
