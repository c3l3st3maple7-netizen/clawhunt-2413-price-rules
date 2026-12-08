"""The validation module must import and work with no database and no identity secret.

This is what makes `docs/offline_soltest.py` genuinely offline: the import graph of
`app.price_rules` (models/schemas only) never opens a connection or reads a secret.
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


def test_import_and_validate_without_database_or_secret() -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DATABASE_URL", "IAM_SHARED_SECRET", "AUTH_MODE", "APP_ENV"}
    }
    result = subprocess.run(
        [sys.executable, "-c", CODE],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "offline-ok" in result.stdout


def test_offline_rule_check_file_passes_without_a_database() -> None:
    env = {key: value for key, value in os.environ.items() if key != "DATABASE_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", "-p", "no:cacheprovider",
         "docs/offline_soltest.py"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "7 passed" in result.stdout
