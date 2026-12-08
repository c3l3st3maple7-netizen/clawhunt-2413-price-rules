"""Offline check of the six publish rules: no database, no secret, no pytest.

    python docs/offline_soltest.py

Prints one line, "7/7 checks passed", and exits 0. Each check builds a fresh copy of one
publishable version and asserts the error path the 422 body would report.

The function under test is validate(details, effective_from, today): three required
arguments. effective_from is the database column (not a key inside details) and today is the
business date; both are passed by keyword here, with a fixed date, so the result is the same
on any machine and any day.
"""

import datetime as dt
import sys
from pathlib import Path

for folder in Path(__file__).resolve().parents:
    if (folder / "app" / "price_rules.py").exists():
        sys.path.insert(0, str(folder))
        break
else:
    raise SystemExit("run this file inside the repository")

from app.price_rules import validate

TODAY = dt.date(2026, 12, 10)

PRODUCT_ROWS = [
    ["workstation", 200000, 180000, 0, 7],
    ["private_office", 2000000, 1800000, 7, 14],
    ["meeting_room", 50000, 40000, 0, 0],
    ["event_space", 500000, 450000, 0, 3],
]


def product(row):
    return {
        "product_type": row[0],
        "list_price_cents": row[1],
        "floor_price_cents": row[2],
        "free_days": row[3],
        "max_free_days": row[4],
    }


def details(rows=None):
    return {
        "products": [product(row) for row in (rows if rows is not None else PRODUCT_ROWS)],
        "term_discounts": [
            {"min_term_months": 12, "bps": 0},
            {"min_term_months": 24, "bps": 500},
        ],
        "payment_adjustments": [{"cycle": "monthly", "bps": 0}],
        "quantity_discounts": [],
        "deposit_months": 2,
    }


def errors_of(document, business_date):
    result = validate(details=document, effective_from=TODAY, today=business_date)
    return [item["path"] for item in result]


def check_rule1(failures):
    """Rule 1: every one of the four product types must be present."""
    for row in PRODUCT_ROWS:
        remaining = [other for other in PRODUCT_ROWS if other[0] != row[0]]
        paths = errors_of(details(remaining), TODAY)
        expected = "products." + row[0] + ".list_price_cents"
        if expected not in paths:
            failures.append("rule 1: " + expected + " was not reported")


def check_rule2(failures):
    """Rule 2: floor price may not exceed the list price."""
    document = details()
    document["products"][0]["floor_price_cents"] = 999999
    expected = "products.workstation.floor_price_cents"
    if expected not in errors_of(document, TODAY):
        failures.append("rule 2: " + expected + " was not reported")


def check_rule3(failures):
    """Rule 3: every bps value must be inside its range."""
    document = details()
    document["term_discounts"][1]["bps"] = 10001
    expected = "term_discounts.1.bps"
    if expected not in errors_of(document, TODAY):
        failures.append("rule 3: " + expected + " was not reported")


def check_rule4(failures):
    """Rule 4: the term discount must not fall as min_term_months grows."""
    document = details()
    document["term_discounts"][1]["bps"] = -1
    expected = "term_discounts"
    if expected not in errors_of(document, TODAY):
        failures.append("rule 4: " + expected + " was not reported")


def check_rule5(failures):
    """Rule 5: the effective date may not be before the business date."""
    expected = "effective_from"
    if expected not in errors_of(details(), TODAY + dt.timedelta(days=1)):
        failures.append("rule 5: " + expected + " was not reported")


def check_rule6(failures):
    """Rule 6: max_free_days may not be smaller than free_days."""
    document = details()
    document["products"][1]["max_free_days"] = 1
    expected = "products.private_office.max_free_days"
    if expected not in errors_of(document, TODAY):
        failures.append("rule 6: " + expected + " was not reported")


def check_untouched_version(failures):
    """The untouched version must have no errors at all."""
    if errors_of(details(), TODAY):
        failures.append("untouched version: expected no errors")


CHECKS = [
    check_rule1,
    check_rule2,
    check_rule3,
    check_rule4,
    check_rule5,
    check_rule6,
    check_untouched_version,
]


def main():
    failures = []
    for check in CHECKS:
        check(failures)
    for failure in failures:
        print("FAIL " + failure)
    print(str(len(CHECKS) - len(failures)) + "/" + str(len(CHECKS)) + " checks passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
