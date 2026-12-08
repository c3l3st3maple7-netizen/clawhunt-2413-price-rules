"""Offline check of the six publish rules. No database, no secret, no pytest.

    python docs/offline_soltest.py      # prints: 7/7 checks passed   (exit code 0)

Runs from any directory inside the repository. Each check mutates a fresh copy of one
publishable document and asserts the error path the 422 body would report. Rules 1-6 each
have a case; the seventh check is the untouched document, which must be publishable.
"""

import datetime as dt
import sys
from pathlib import Path

for folder in Path(__file__).resolve().parents:
    if (folder / "app" / "price_rules.py").exists():
        sys.path.insert(0, str(folder))
        break
else:
    raise SystemExit("app/price_rules.py not found - run this file inside the repository")

from app.price_rules import validate

TODAY = dt.date(2026, 12, 10)


def document():
    """One publishable document: four product types, monotonic discounts, future date."""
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


def drop_meeting_room(doc):
    doc["products"].pop(2)


def floor_above_list(doc):
    doc["products"][0]["floor_price_cents"] = 999999


def bps_out_of_range(doc):
    doc["term_discounts"][0]["bps"] = 10001


def discount_not_monotonic(doc):
    doc["term_discounts"][1]["bps"] = -1


def max_free_below_free(doc):
    doc["products"][1]["max_free_days"] = 1


def keep(doc):
    """Rule 5 is about the date, not the document: the mutation is the 'today' shift below."""


# (rule, expected error path, mutation, how many days the business date is moved forward)
CASES = [
    ("rule 1 missing product type", "products.meeting_room.list_price_cents", drop_meeting_room, 0),
    ("rule 2 floor above list price", "products.workstation.floor_price_cents", floor_above_list, 0),
    ("rule 3 bps out of range", "term_discounts.0.bps", bps_out_of_range, 0),
    ("rule 4 discount not monotonic", "term_discounts", discount_not_monotonic, 0),
    ("rule 5 effective_from before today", "effective_from", keep, 1),
    ("rule 6 max_free_days below free_days", "products.private_office.max_free_days",
     max_free_below_free, 0),
]


def main():
    failures = []
    for label, expected, mutate, today_shift in CASES:
        doc = document()
        mutate(doc)
        today = TODAY + dt.timedelta(days=today_shift)
        paths = set()
        for issue in validate(doc, TODAY, today):
            paths.add(issue["path"])
        if expected not in paths:
            failures.append(label + ": expected path " + expected + ", got " + str(sorted(paths)))
    if validate(document(), TODAY, TODAY) != []:
        failures.append("valid document: expected no errors")
    for failure in failures:
        print("FAIL " + failure)
    total = len(CASES) + 1
    print(str(total - len(failures)) + "/" + str(total) + " checks passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
