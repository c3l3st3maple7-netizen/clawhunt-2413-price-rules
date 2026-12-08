"""Offline check of the six publish rules. No database, no secret, no pytest.

    python docs/offline_soltest.py      # prints one line: 7/7 checks passed   (exit code 0)

A version is a date (`effective_from`, a database column) plus a `details` document, exactly
like the table row. The function under test has three required parameters:

    def validate(details, effective_from, today)

so this script passes all three by keyword; `effective_from` is NOT a key inside `details`,
and `today` is the business date (the publish endpoint passes APP_TIMEZONE's today, this
script passes a fixed date so the result never depends on the machine clock).

Six cases, one per rule, plus the untouched version which must be publishable: 7 checks.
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

BUSINESS_DATE = dt.date(2026, 12, 10)
PRODUCT_TYPES = ("workstation", "private_office", "meeting_room", "event_space")


def version():
    """One publishable version: future effective date plus a complete details document."""
    catalog = [
        ("workstation", 200000, 180000, 0, 7),
        ("private_office", 2000000, 1800000, 7, 14),
        ("meeting_room", 50000, 40000, 0, 0),
        ("event_space", 500000, 450000, 0, 3),
    ]
    return {
        "effective_from": BUSINESS_DATE,
        "details": {
            "products": [
                {"product_type": name, "list_price_cents": list_price,
                 "floor_price_cents": floor_price, "free_days": free_days,
                 "max_free_days": max_free_days}
                for name, list_price, floor_price, free_days, max_free_days in catalog
            ],
            "term_discounts": [
                {"min_term_months": 12, "bps": 0},
                {"min_term_months": 24, "bps": 500},
            ],
            "payment_adjustments": [{"cycle": "monthly", "bps": 0}],
            "quantity_discounts": [],
            "deposit_months": 2,
        },
    }


def rule1_every_product_type_is_required():
    """Leaving out any one product type must report that type's missing-price path."""
    problems = []
    for missing in PRODUCT_TYPES:
        version_row = version()
        version_row["details"]["products"] = [
            product for product in version_row["details"]["products"]
            if product["product_type"] != missing
        ]
        errors = validate(details=version_row["details"],
                          effective_from=version_row["effective_from"],
                          today=BUSINESS_DATE)
        expected_path = "products." + missing + ".list_price_cents"
        if expected_path not in {error["path"] for error in errors}:
            problems.append("rule 1: " + missing + " was not reported")
    return problems


def floor_above_list(version_row):
    version_row["details"]["products"][0]["floor_price_cents"] = 999999


def bps_out_of_range(version_row):
    version_row["details"]["term_discounts"][1]["bps"] = 10001


def discount_not_monotonic(version_row):
    version_row["details"]["term_discounts"][1]["bps"] = -1


def max_free_below_free(version_row):
    version_row["details"]["products"][1]["max_free_days"] = 1


def keep(version_row):
    """Rule 5 is about the business date, not the document: the case moves the date instead."""


def run_case(rule, expected_path, mutate, days_moved):
    version_row = version()
    mutate(version_row)
    business_date = BUSINESS_DATE + dt.timedelta(days=days_moved)
    errors = validate(details=version_row["details"],
                      effective_from=version_row["effective_from"],
                      today=business_date)
    paths = set()
    for error in errors:
        paths.add(error["path"])
    if expected_path in paths:
        return None
    return rule + ": expected path " + expected_path + ", got " + str(sorted(paths))


CASES = [
    ("rule 2 floor above list price", "products.workstation.floor_price_cents", floor_above_list, 0),
    ("rule 3 bps out of range", "term_discounts.1.bps", bps_out_of_range, 0),
    ("rule 4 discount not monotonic", "term_discounts", discount_not_monotonic, 0),
    ("rule 5 effective_from before today", "effective_from", keep, 1),
    ("rule 6 max_free_days below free_days", "products.private_office.max_free_days",
     max_free_below_free, 0),
]


def main():
    failures = rule1_every_product_type_is_required()
    for rule, expected_path, mutate, days_moved in CASES:
        failure = run_case(rule, expected_path, mutate, days_moved)
        if failure is not None:
            failures.append(failure)
    untouched = version()
    errors = validate(details=untouched["details"],
                      effective_from=untouched["effective_from"],
                      today=BUSINESS_DATE)
    if errors:
        failures.append("untouched version: expected no errors, got " + str(errors))
    for failure in failures:
        print("FAIL " + failure)
    total = len(CASES) + 2      # rule 1 (all four product types) + rules 2-6 + untouched version
    print(str(total - len(failures)) + "/" + str(total) + " checks passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
