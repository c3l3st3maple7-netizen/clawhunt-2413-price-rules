"""End-to-end demo: draft → publish → new version → diff, over the real HTTP endpoints.

Requires DATABASE_URL pointing at a PostgreSQL 16 database; the script applies the
migrations first so a fresh database works. Everything it prints is fictional data.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import time
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.config import app_timezone
from app.iam import sign_principal
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
BASE = "/api/sales/price-rule-sets"
os.environ.setdefault("IAM_SHARED_SECRET", "demo-only-secret-change-me")
IAM_SECRET = os.environ["IAM_SHARED_SECRET"]


def _headers(role: str, user: str, site_id: str | None = None) -> dict[str, str]:
    claims: dict[str, Any] = {"org_id": "org-demo", "role": role, "user": user,
                             "exp": int(time.time()) + 900}
    if site_id:
        claims["site_id"] = site_id
    payload, signature = sign_principal(claims, IAM_SECRET)
    return {"X-Principal": payload, "X-IAM-Signature": signature}


HEADERS = _headers("site_lead", "demo-lead")
READ = _headers("sales_rep", "demo-rep")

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


def show(title: str, payload: Any) -> None:
    print(f"--- {title}")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> None:
    url = os.environ["DATABASE_URL"]
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(cfg, "head")

    today = dt.datetime.now(app_timezone()).date()
    application = create_app(url)
    with TestClient(application) as client:
        spoof = client.get(BASE, headers={"X-Role": "sys_admin", "X-Org-Id": "org-demo"})
        show(f"未签名身份被拒，X-Role 不被信任 ({spoof.status_code})", spoof.json())

        v1_response = client.post(
            BASE,
            json={"site_id": "site-1", "effective_from": str(today + dt.timedelta(days=3)),
                  "details": DETAILS, "note": "2027 年度基准价"},
            headers=HEADERS,
        )
        v1_response.raise_for_status()
        v1 = v1_response.json()
        show("新建草稿 v1 (201)",
             {"id": v1["id"], "version_no": v1["version_no"], "status": v1["status"]})

        published = client.post(f"{BASE}/{v1['id']}/publish", headers=HEADERS)
        published.raise_for_status()
        show("发布 v1 (200)",
             {"status": published.json()["status"], "published_by": published.json()["published_by"],
              "published_at": published.json()["published_at"]})

        changed = copy.deepcopy(DETAILS)
        changed["products"][0]["list_price_cents"] = 210_000
        changed["products"][1]["floor_price_cents"] = 1_700_000
        changed["deposit_months"] = 3
        v2_response = client.post(
            BASE,
            json={"site_id": "site-1", "effective_from": str(today + dt.timedelta(days=20)),
                  "details": changed, "note": "工位涨价 5%"},
            headers=HEADERS,
        )
        v2_response.raise_for_status()
        v2 = v2_response.json()
        client.post(f"{BASE}/{v2['id']}/publish", headers=HEADERS).raise_for_status()

        listed = client.get(BASE, headers=READ).json()
        show("列表：v1 已归档、v2 生效",
             [{"version_no": item["version_no"], "status": item["status"],
               "effective_from": item["effective_from"]} for item in listed["items"]])

        broken = copy.deepcopy(DETAILS)
        broken["products"][0]["floor_price_cents"] = 999_999
        draft = client.post(
            BASE,
            json={"site_id": "site-1", "effective_from": str(today + dt.timedelta(days=30)),
                  "details": broken},
            headers=HEADERS,
        ).json()
        rejected = client.post(f"{BASE}/{draft['id']}/publish", headers=HEADERS)
        show(f"发布前校验：底价高于挂牌价 ({rejected.status_code})", rejected.json())

        deleted = client.delete(f"{BASE}/{draft['id']}", headers=HEADERS)
        print(f"--- 删除草稿: {deleted.status_code}; 列表 total: "
              f"{client.get(BASE, headers=READ).json()['total']}")

        diff = client.get(f"{BASE}/diff", headers=READ, params={"from": v1["id"], "to": v2["id"]})
        show("版本对比 v1 → v2 (200)", diff.json())


if __name__ == "__main__":
    main()
