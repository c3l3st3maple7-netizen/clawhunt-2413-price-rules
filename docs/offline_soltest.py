"""Offline check of the six publish rules: no database, no secret, no pytest.

    python docs/offline_soltest.py     ->  7/7 checks passed   (exit code 0)

Each check builds a fresh publishable version and asserts the error path that the 422 body
would report. validate(details, effective_from, today) takes three arguments: the details
document, the effective date (a database column, not a key inside details) and the business
date. All three are passed by keyword, with a fixed date, so the result never depends on the
machine clock.
"""

from datetime import date, timedelta
import sys
from pathlib import Path

for folder in Path(__file__).resolve().parents:
    if (folder / "app" / "price_rules.py").exists():
        sys.path.insert(0, str(folder))
        break
else:
    raise SystemExit("run this file inside the repository")

from app.price_rules import validate

TODAY = date(2026, 12, 10)
TYPES = ("workstation", "private_office", "meeting_room", "event_space")


def details():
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
        "term_discounts": [{"min_term_months": 12, "bps": 0}, {"min_term_months": 24, "bps": 500}],
        "payment_adjustments": [{"cycle": "monthly", "bps": 0}],
        "quantity_discounts": [],
        "deposit_months": 2,
    }


def paths(document, business_date):
    errors = validate(details=document, effective_from=TODAY, today=business_date)
    return {error["path"] for error in errors}


def rule1():
    """Every product type must be present: drop each one in turn."""
    missed = []
    for name in TYPES:
        document = details()
        document["products"] = [
            item for item in document["products"] if item["product_type"] != name
        ]
        expected = "products." + name + ".list_price_cents"
        if expected not in paths(document, TODAY):
            missed.append(expected)
    return missed


def rule2():
    document = details()
    document["products"][0]["floor_price_cents"] = 999999
    expected = "products.workstation.floor_price_cents"
    return [] if expected in paths(document, TODAY) else [expected]


def rule3():
    document = details()
    document["term_discounts"][1]["bps"] = 10001
    expected = "term_discounts.1.bps"
    return [] if expected in paths(document, TODAY) else [expected]


def rule4():
    """Both brackets stay inside 0..10000, so only the monotonicity rule can fire."""
    document = details()
    document["term_discounts"] = [
        {"min_term_months": 12, "bps": 500},
        {"min_term_months": 24, "bps": 100},
    ]
    found = paths(document, TODAY)
    return [] if found == {"term_discounts"} else [str(sorted(found))]


def rule5():
    expected = "effective_from"
    if expected in paths(details(), TODAY + timedelta(days=1)):
        return []
    return [expected]


def rule6():
    document = details()
    document["products"][1]["max_free_days"] = 1
    expected = "products.private_office.max_free_days"
    return [] if expected in paths(document, TODAY) else [expected]


def untouched_version():
    """The untouched version must produce no error at all."""
    return sorted(paths(details(), TODAY))


CHECKS = [
    ("rule 1 product types", rule1),
    ("rule 2 prices", rule2),
    ("rule 3 bps range", rule3),
    ("rule 4 monotonic discount", rule4),
    ("rule 5 effective date", rule5),
    ("rule 6 free days", rule6),
    ("valid document", untouched_version),
]

failures = []
passed = 0
for label, check in CHECKS:
    missed = check()
    if missed:
        failures.append(label + ": " + ", ".join(missed))
    else:
        passed += 1
for failure in failures:
    print("FAIL " + failure)
print(str(passed) + "/" + str(len(CHECKS)) + " checks passed")
raise SystemExit(0 if not failures else 1)
