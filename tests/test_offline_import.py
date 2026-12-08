"""The validation module must import and work with no database and no identity secret.

This is what makes `docs/offline_soltest.py` genuinely offline: the import graph of
`app.price_rules` (models/schemas only) never opens a connection or reads a secret, and the
file itself runs as a plain script with one command — no pytest, no fixtures.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CODE = r"""
import datetime as dt

from app.price_rules import validate

doc = {
    "products": [
        {"product_type": t, "list_price_cents": 100000, "floor_price_cents": 90000}
        for t in ("workstation", "private_office", "meeting_room", "event_space")
    ],
    "term_discounts": [{"min_term_months": 12, "bps": 0}, {"min_term_months": 24, "bps": 500}],
}
today = dt.date(2026, 12, 10)
assert validate(doc, today, today) == []
doc["term_discounts"].append({"min_term_months": 36, "bps": 100})
assert any(e["path"] == "term_discounts" for e in validate(doc, today, today))
print("offline-ok")
"""


def _env_without(*names: str) -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in names}


def test_import_and_validate_without_database_or_secret() -> None:
    result = subprocess.run(
        [sys.executable, "-c", CODE],
        cwd=ROOT,
        env=_env_without("DATABASE_URL", "IAM_SHARED_SECRET", "AUTH_MODE", "APP_ENV"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "offline-ok" in result.stdout


def test_offline_check_runs_as_a_plain_script() -> None:
    """`python docs/offline_soltest.py` — no pytest, no database, from any directory."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "docs" / "offline_soltest.py")],
        cwd="/",
        env=_env_without("DATABASE_URL", "IAM_SHARED_SECRET"),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "7/7 checks passed" in result.stdout
