"""Offline check of the six publish rules — one command, no database, no secret.

    python docs/offline_soltest.py      # prints "7/7 checks passed", exit code 0

Only the pure `validate()` is imported; importing it opens no connection and reads no
environment variable. Each check mutates a fresh copy of one publishable document and
asserts that the failing path is exactly what the 422 body would report.
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

# Works from any directory inside the repository: walk up until app/price_rules.py is found.
for candidate in Path(__file__).resolve().parents:
    if (candidate / "app" / "price_rules.py").exists():
        sys.path.insert(0, str(candidate))
        break
else:
    raise SystemExit("app/price_rules.py not found — run this file inside the repository")

from app.price_rules import validate  # noqa: E402  (path set above so the file runs anywhere)

TODAY = dt.date(2026, 12, 10)


def document() -> dict:
    """A publishable document (four product types, monotonic discounts, future date)."""
    return {
        "products": [
            {"product_type": "workstation", "list_price_cents": 200000,
             "floor_price_cents": 180000, "free_days": 0, "max_free_days": 7},
            {"product_type": "private_office", "list_price_cents": 2000000,
             "floor_price_cents": 1800000, "free_days": 7, "max_free_days": 14},
            {"product_type": "meeting_room", "list_price_cents": 50000,
             "floor_price_cents": 40000, "free_days": 0, "max_free_days": 0},
            {"product_type": "event_space", "list_price_cents": 500000,
             "floor_price_cents": 450000, "free_days": 0, "max_free_days": 3},
        ],
        "term_discounts": [
            {"min_term_months": 12, "bps": 0},
            {"min_term_months": 24, "bps": 500},
        ],
        "payment_adjustments": [{"cycle": "monthly", "bps": 0}],
        "quantity_discounts": [],
        "deposit_months": 2,
    }


def drop_meeting_room(doc: dict) -> None:
    doc["products"].pop(2)


def floor_above_list(doc: dict) -> None:
    doc["products"][0]["floor_price_cents"] = 999999


def bps_out_of_range(doc: dict) -> None:
    doc["term_discounts"][0]["bps"] = 10001


def discount_not_monotonic(doc: dict) -> None:
    doc["term_discounts"][1]["bps"] = -1


def max_free_below_free(doc: dict) -> None:
    doc["products"][1]["max_free_days"] = 1


CASES = [
    ("rule 1 missing product type", "products.meeting_room.list_price_cents", drop_meeting_room),
    ("rule 2 floor above list price", "products.workstation.floor_price_cents", floor_above_list),
    ("rule 3 bps out of range", "term_discounts.0.bps", bps_out_of_range),
    ("rule 4 discount not monotonic", "term_discounts", discount_not_monotonic),
    ("rule 6 max_free_days below free_days", "products.private_office.max_free_days",
     max_free_below_free),
]


def main() -> int:
    failures: list[str] = []
    for label, expected_path, mutate in CASES:
        doc = document()
        mutate(doc)
        paths = {issue["path"] for issue in validate(doc, TODAY, TODAY)}
        if expected_path not in paths:
            failures.append(f"{label}: expected path {expected_path!r}, got {sorted(paths)}")

    past_paths = {issue["path"] for issue in validate(document(), TODAY - dt.timedelta(days=1), TODAY)}
    if past_paths != {"effective_from"}:
        failures.append(f"rule 5 past effective date: expected ['effective_from'], got {sorted(past_paths)}")

    if validate(document(), TODAY, TODAY):
        failures.append(f"valid document: expected no errors, got {validate(document(), TODAY, TODAY)}")

    for failure in failures:
        print(f"FAIL {failure}")
    total = len(CASES) + 2
    print(f"{total - len(failures)}/{total} checks passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
