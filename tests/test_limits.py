"""Input bounds: a hostile body must be rejected before it costs CPU or memory.

Covers the three layers — request-body size and JSON nesting (middleware), per-section
entry counts (validation), and the sanitising copy that replaces `copy.deepcopy`.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.limits import (
    MAX_BODY_BYTES,
    MAX_JSON_DEPTH,
    MAX_LIST_ITEMS,
    MAX_SCALAR_CHARS,
    LimitExceeded,
    json_depth_exceeds,
    sanitized_copy,
)
from app.price_rules import validate
from tests.conftest import DETAILS, WRITE_HEADERS

BASE = "/api/sales/price-rule-sets"


def _body(details: Any) -> dict[str, Any]:
    return {"site_id": "site-1", "effective_from": "2030-01-01", "details": details}


def test_oversized_body_is_413(client: TestClient) -> None:
    huge = dict(_body(DETAILS), note="x" * MAX_BODY_BYTES)
    response = client.post(BASE, json=huge, headers=WRITE_HEADERS)
    assert response.status_code == 413
    assert "字节" in response.json()["detail"]


def test_deeply_nested_json_is_422_before_parsing(client: TestClient) -> None:
    depth = MAX_JSON_DEPTH + 4
    raw = ('{"site_id": "site-1", "effective_from": "2030-01-01", "details": '
           + "[" * depth + "]" * depth + "}").encode()
    response = client.post(
        BASE, content=raw, headers={**WRITE_HEADERS, "Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert "嵌套" in response.json()["detail"]


def test_a_real_document_is_far_inside_every_limit() -> None:
    assert json_depth_exceeds(json.dumps(_body(DETAILS)).encode()) is False
    assert sanitized_copy(DETAILS) == DETAILS


def test_depth_scan_ignores_brackets_inside_strings() -> None:
    assert json_depth_exceeds(b'{"note": "[[[[[[[[[[[[[[[[["}') is False


def test_too_many_entries_in_one_section_is_422(client: TestClient) -> None:
    details = copy.deepcopy(DETAILS)
    details["quantity_discounts"] = [
        {"min_units": index + 1, "bps": 0} for index in range(MAX_LIST_ITEMS + 1)
    ]
    response = client.post(BASE, json=_body(details), headers=WRITE_HEADERS)
    assert response.status_code == 422
    assert "上限" in response.json()["errors"][0]["message"]


def test_validation_rejects_an_oversized_section_without_walking_it() -> None:
    details = copy.deepcopy(DETAILS)
    details["term_discounts"] = [{"min_term_months": index + 1, "bps": 0}
                                 for index in range(MAX_LIST_ITEMS + 1)]
    errors = validate(details, dt.date(2026, 12, 10), dt.date(2026, 12, 10))
    assert [error["path"] for error in errors] == ["term_discounts"]


def test_sanitized_copy_is_independent_of_the_source() -> None:
    source = copy.deepcopy(DETAILS)
    copied = sanitized_copy(source)
    source["products"][0]["list_price_cents"] = 1
    assert copied["products"][0]["list_price_cents"] == 200_000


def test_sanitized_copy_rejects_unknown_types() -> None:
    with pytest.raises(LimitExceeded):
        sanitized_copy({"products": [object()]})


def test_sanitized_copy_rejects_too_much_nesting() -> None:
    nested: Any = "leaf"
    for _ in range(MAX_JSON_DEPTH + 2):
        nested = {"next": nested}
    with pytest.raises(LimitExceeded):
        sanitized_copy(nested)


def test_sanitized_copy_rejects_an_overlong_string() -> None:
    with pytest.raises(LimitExceeded):
        sanitized_copy({"note": "x" * (MAX_SCALAR_CHARS + 1)})


def test_sanitized_copy_rejects_too_many_fields_in_one_object() -> None:
    wide = {"field_" + str(index): 0 for index in range(MAX_LIST_ITEMS + 1)}
    with pytest.raises(LimitExceeded):
        sanitized_copy(wide)
