"""Offline check of the six publish rules (pure validate(), no database).

    python -m pytest -q docs/offline_soltest.py   # 7 passed
"""
from __future__ import annotations

import copy
import datetime as dt

import pytest
from app.price_rules import validate
D = {"products": [
  {"product_type": "workstation", "list_price_cents": 200000, "floor_price_cents": 180000, "free_days": 0, "max_free_days": 7},
  {"product_type": "private_office", "list_price_cents": 2000000, "floor_price_cents": 1800000, "free_days": 7, "max_free_days": 14},
  {"product_type": "meeting_room", "list_price_cents": 50000, "floor_price_cents": 40000, "free_days": 0, "max_free_days": 0},
  {"product_type": "event_space", "list_price_cents": 500000, "floor_price_cents": 450000, "free_days": 0, "max_free_days": 3}],
 "term_discounts": [{"min_term_months": 12, "bps": 0}, {"min_term_months": 24, "bps": 500}],
 "payment_adjustments": [{"cycle": "monthly", "bps": 0}], "quantity_discounts": []}
T = dt.date(2026, 12, 10)
CASES = [
 ("products.meeting_room.list_price_cents", lambda d: d["products"].pop(2)),                    # 规则 1
 ("products.workstation.floor_price_cents", lambda d: d["products"][0].update(floor_price_cents=999999)),  # 规则 2
 ("term_discounts.0.bps", lambda d: d["term_discounts"][0].update(bps=10001)),                  # 规则 3
 ("term_discounts", lambda d: d["term_discounts"][1].update(bps=-1)),                           # 规则 4（24 个月低于 12 个月）
 ("products.private_office.max_free_days", lambda d: d["products"][1].update(max_free_days=1))] # 规则 6
@pytest.mark.parametrize("path,mutate", CASES)
def test_rule(path, mutate):
    doc = copy.deepcopy(D); mutate(doc)
    assert path in {e["path"] for e in validate(doc, T, T)}
def test_rule5():
    assert {e["path"] for e in validate(copy.deepcopy(D), T - dt.timedelta(days=1), T)} == {"effective_from"}
def test_valid_document():
    assert validate(copy.deepcopy(D), T, T) == []
