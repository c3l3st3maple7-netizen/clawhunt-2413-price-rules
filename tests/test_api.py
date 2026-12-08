"""HTTP-level acceptance tests. These hit the real endpoints over a real PostgreSQL 16."""

from __future__ import annotations

import copy
import datetime as dt
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import app_timezone
from tests.conftest import DETAILS, READ_HEADERS, WRITE_HEADERS

BASE = "/api/sales/price-rule-sets"


def _today() -> dt.date:
    return dt.datetime.now(app_timezone()).date()


def _date(offset: int = 5) -> str:
    return (_today() + dt.timedelta(days=offset)).isoformat()


def _create(client: TestClient, details: dict[str, Any] | None = None, *,
            headers: dict[str, str] | None = None, effective: str | None = None,
            site_id: str = "site-1", **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "site_id": site_id,
        "effective_from": effective or _date(),
        "details": copy.deepcopy(details if details is not None else DETAILS),
        **extra,
    }
    response = client.post(BASE, json=body, headers=headers or WRITE_HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def _publish(client: TestClient, rule_set_id: str, *,
             headers: dict[str, str] | None = None) -> Any:
    return client.post(f"{BASE}/{rule_set_id}/publish", headers=headers or WRITE_HEADERS)


def test_list_is_empty_initially(client: TestClient) -> None:
    response = client.get(BASE, headers=READ_HEADERS)
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 50, "offset": 0}


def test_create_returns_draft_version_one(client: TestClient) -> None:
    created = _create(client)
    assert created["status"] == "draft"
    assert created["version_no"] == 1
    assert created["org_id"] == "org-1"
    assert created["created_by"] == "lead-1"
    assert created["details"]["products"][0]["product_type"] == "workstation"
    assert created["published_at"] is None


def test_create_requires_a_write_role(client: TestClient) -> None:
    response = client.post(
        BASE, json={"site_id": "site-1", "effective_from": _date(),
                    "details": DETAILS}, headers=READ_HEADERS
    )
    assert response.status_code == 403
    assert "只读" in response.json()["detail"]


def test_missing_identity_is_401(client: TestClient) -> None:
    response = client.get(BASE)
    assert response.status_code == 401


def test_unknown_role_is_403(client: TestClient) -> None:
    response = client.get(BASE, headers={"X-Role": "intern", "X-Org-Id": "org-1"})
    assert response.status_code == 403


def test_get_detail_returns_every_field(client: TestClient) -> None:
    created = _create(client)
    response = client.get(f"{BASE}/{created['id']}", headers=READ_HEADERS)
    assert response.status_code == 200
    assert response.json()["details"] == DETAILS


def test_unknown_id_is_404(client: TestClient) -> None:
    response = client.get(f"{BASE}/{uuid.uuid4()}", headers=READ_HEADERS)
    assert response.status_code == 404


def test_malformed_uuid_is_422_with_a_path(client: TestClient) -> None:
    response = client.get(f"{BASE}/not-a-uuid", headers=READ_HEADERS)
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "rule_set_id"


def test_put_replaces_the_whole_document(client: TestClient) -> None:
    created = _create(client)
    changed = copy.deepcopy(DETAILS)
    changed["products"][0]["list_price_cents"] = 210_000
    response = client.put(
        f"{BASE}/{created['id']}", json={"details": changed, "note": "改价格"}, headers=WRITE_HEADERS
    )
    assert response.status_code == 200
    body = response.json()
    assert body["details"]["products"][0]["list_price_cents"] == 210_000
    assert body["note"] == "改价格"
    assert body["updated_by"] == "lead-1"


@pytest.mark.parametrize("role", ["site_lead", "sys_admin"])
def test_put_on_published_is_409(client: TestClient, role: str) -> None:
    """AC3: a published version is referenced by quotes, so PUT must be 409."""
    created = _create(client)
    assert _publish(client, created["id"]).status_code == 200
    headers = {"X-Role": role, "X-User": "w", "X-Org-Id": "org-1"}
    response = client.put(f"{BASE}/{created['id']}", json={"details": DETAILS}, headers=headers)
    assert response.status_code == 409
    assert response.json()["detail"]


def test_put_on_published_as_a_read_only_role_is_403(client: TestClient) -> None:
    created = _create(client)
    assert _publish(client, created["id"]).status_code == 200
    response = client.put(f"{BASE}/{created['id']}", json={"details": DETAILS}, headers=READ_HEADERS)
    assert response.status_code == 403


def test_publish_returns_the_published_version(client: TestClient) -> None:
    created = _create(client)
    response = _publish(client, created["id"])
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "published"
    assert body["published_by"] == "lead-1"
    assert body["published_at"] is not None


def test_publish_archives_the_previous_published_version(client: TestClient) -> None:
    """AC2: publishing a new version archives the old published one."""
    first = _create(client)
    assert _publish(client, first["id"]).status_code == 200
    second = _create(client, effective=_date(10))
    assert _publish(client, second["id"]).status_code == 200

    items = client.get(BASE, headers=READ_HEADERS).json()["items"]
    by_id = {item["id"]: item for item in items}
    assert by_id[first["id"]]["status"] == "archived"
    assert by_id[first["id"]]["archived_at"] is not None
    assert by_id[second["id"]]["status"] == "published"

    current = client.get(f"{BASE}/current", headers=READ_HEADERS, params={"site_id": "site-1"})
    assert current.status_code == 200
    assert current.json()["id"] == second["id"]


def test_publish_of_archived_version_is_409(client: TestClient) -> None:
    first = _create(client)
    _publish(client, first["id"])
    second = _create(client, effective=_date(10))
    _publish(client, second["id"])
    assert _publish(client, first["id"]).status_code == 409


def test_delete_draft_is_204_and_hidden_everywhere(client: TestClient) -> None:
    created = _create(client)
    response = client.delete(f"{BASE}/{created['id']}", headers=WRITE_HEADERS)
    assert response.status_code == 204
    assert client.get(f"{BASE}/{created['id']}", headers=READ_HEADERS).status_code == 404
    assert client.get(BASE, headers=READ_HEADERS).json()["total"] == 0
    assert _publish(client, created["id"]).status_code == 404


def test_delete_published_is_409(client: TestClient) -> None:
    created = _create(client)
    _publish(client, created["id"])
    response = client.delete(f"{BASE}/{created['id']}", headers=WRITE_HEADERS)
    assert response.status_code == 409
    assert "报价" in response.json()["detail"]


def test_publish_without_a_full_document_is_422_and_stays_draft(client: TestClient) -> None:
    created = _create(client, {"products": []})
    response = _publish(client, created["id"])
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "products"
    assert client.get(f"{BASE}/{created['id']}", headers=READ_HEADERS).json()["status"] == "draft"


ACTIONABLE_RULES: dict[str, tuple[Any, str]] = {
    "rule1_missing_product_type": (
        lambda d: d["products"].pop(2),
        "products.meeting_room.list_price_cents",
    ),
    "rule2_floor_above_list": (
        lambda d: d["products"][0].update(floor_price_cents=999_999),
        "products.workstation.floor_price_cents",
    ),
    "rule3_bps_out_of_range": (
        lambda d: d["term_discounts"][1].update(bps=10_001),
        "term_discounts.1.bps",
    ),
    "rule4_term_discount_monotonic": (
        lambda d: d["term_discounts"][2].update(bps=100),
        "term_discounts",
    ),
    "rule6_max_free_days_below_free_days": (
        lambda d: d["products"][1].update(max_free_days=1),
        "products.private_office.max_free_days",
    ),
}


@pytest.mark.parametrize("name", sorted(ACTIONABLE_RULES))
def test_each_publish_rule_has_a_failing_http_case(client: TestClient, name: str) -> None:
    """AC1 (rules 1-4, 6): one failing case per rule, 422 carries the offending path."""
    mutate, expected_path = ACTIONABLE_RULES[name]
    details = copy.deepcopy(DETAILS)
    mutate(details)
    created = _create(client, details)
    response = _publish(client, created["id"])
    assert response.status_code == 422, response.text
    paths = {error["path"] for error in response.json()["errors"]}
    assert expected_path in paths, paths


def test_rule5_publish_with_past_effective_date_is_422(client: TestClient) -> None:
    """AC1 (rule 5): 生效日不早于今天."""
    created = _create(client, effective=(_today() - dt.timedelta(days=1)).isoformat())
    response = _publish(client, created["id"])
    assert response.status_code == 422
    errors = response.json()["errors"]
    assert [error["path"] for error in errors] == ["effective_from"]
    assert "规则 5" in errors[0]["message"]


def test_422_lists_every_problem_at_once(client: TestClient) -> None:
    details = copy.deepcopy(DETAILS)
    details["products"].pop(3)
    details["products"][0]["floor_price_cents"] = 999_999
    details["payment_adjustments"][0]["bps"] = 3000
    created = _create(client, details, effective=_date(-1))
    response = _publish(client, created["id"])
    assert response.status_code == 422
    payload = response.json()
    paths = {error["path"] for error in payload["errors"]}
    assert {
        "products.event_space.list_price_cents",
        "products.workstation.floor_price_cents",
        "payment_adjustments.0.bps",
        "effective_from",
    } <= paths
    assert all(error["message"] for error in payload["errors"])


def test_diff_lists_changed_products_with_old_and_new_values(client: TestClient) -> None:
    """AC4: diff lists the product types whose unit price changed, with both values."""
    first = _create(client)
    _publish(client, first["id"])
    changed = copy.deepcopy(DETAILS)
    changed["products"][0]["list_price_cents"] = 220_000
    changed["products"][1]["list_price_cents"] = 2_100_000
    second = _create(client, changed, effective=_date(10))

    response = client.get(
        f"{BASE}/diff", headers=READ_HEADERS, params={"from": first["id"], "to": second["id"]}
    )
    assert response.status_code == 200
    body = response.json()
    pairs = {
        row["product_type"]: (row["old_list_price_cents"], row["new_list_price_cents"])
        for row in body["products"]
    }
    assert pairs == {"workstation": (200_000, 220_000), "private_office": (2_000_000, 2_100_000)}
    assert body["from"]["version_no"] == 1
    assert body["to"]["version_no"] == 2


def test_diff_unknown_version_is_404(client: TestClient) -> None:
    first = _create(client)
    response = client.get(
        f"{BASE}/diff", headers=READ_HEADERS,
        params={"from": first["id"], "to": str(uuid.uuid4())},
    )
    assert response.status_code == 404


def test_diff_is_not_swallowed_by_the_id_route(client: TestClient) -> None:
    """`/diff` must be declared before `/{rule_set_id}` or it is parsed as a UUID."""
    response = client.get(
        f"{BASE}/diff", headers=READ_HEADERS,
        params={"from": str(uuid.uuid4()), "to": str(uuid.uuid4())},
    )
    assert response.status_code == 404
    assert "UUID" not in response.text


def test_create_from_copy_from(client: TestClient) -> None:
    first = _create(client)
    response = client.post(
        BASE,
        json={"site_id": "site-1", "effective_from": _date(10), "copy_from": first["id"]},
        headers=WRITE_HEADERS,
    )
    assert response.status_code == 201
    copy = response.json()
    assert copy["version_no"] == 2
    assert copy["details"] == first["details"]


def test_create_from_another_tenant_copy_is_404(client: TestClient) -> None:
    theirs = _create(client, headers={"X-Role": "site_lead", "X-User": "b", "X-Org-Id": "org-2"})
    response = client.post(
        BASE,
        json={"site_id": "site-1", "effective_from": _date(), "copy_from": theirs["id"]},
        headers=WRITE_HEADERS,
    )
    assert response.status_code == 404


def test_create_without_details_or_copy_from_is_422(client: TestClient) -> None:
    response = client.post(
        BASE, json={"site_id": "site-1", "effective_from": _date()}, headers=WRITE_HEADERS
    )
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "details"


def test_detail_from_another_organisation_is_404(client: TestClient) -> None:
    created = _create(client)
    response = client.get(
        f"{BASE}/{created['id']}",
        headers={"X-Role": "sales_rep", "X-User": "x", "X-Org-Id": "org-2"},
    )
    assert response.status_code == 404


def test_site_scope_header_blocks_other_sites(client: TestClient) -> None:
    scoped = {**WRITE_HEADERS, "X-Site-Id": "site-1"}
    response = client.post(
        BASE,
        json={"site_id": "site-2", "effective_from": _date(), "details": DETAILS},
        headers=scoped,
    )
    assert response.status_code == 404
    assert client.get(BASE, headers=scoped, params={"site_id": "site-2"}).status_code == 404


def test_list_filters_by_status_and_paginates(client: TestClient) -> None:
    for offset in (5, 6, 7):
        _create(client, effective=_date(offset))
    published = _create(client, effective=_date(9))
    _publish(client, published["id"])

    drafts = client.get(BASE, headers=READ_HEADERS, params={"status": "draft"})
    assert drafts.status_code == 200
    assert drafts.json()["total"] == 3

    page = client.get(BASE, headers=READ_HEADERS, params={"limit": 2, "offset": 0}).json()
    assert page["total"] == 4
    assert len(page["items"]) == 2
    assert page["items"][0]["version_no"] == 4, "newest version first"


def test_list_rejects_an_unknown_status_filter(client: TestClient) -> None:
    response = client.get(BASE, headers=READ_HEADERS, params={"status": "deleted"})
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "status"


def test_current_before_any_publish_is_404(client: TestClient) -> None:
    response = client.get(f"{BASE}/current", headers=READ_HEADERS, params={"site_id": "site-1"})
    assert response.status_code == 404


def test_openapi_documents_every_endpoint(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        BASE,
        f"{BASE}/{{rule_set_id}}",
        f"{BASE}/{{rule_set_id}}/publish",
        f"{BASE}/diff",
        f"{BASE}/current",
    ):
        assert path in paths, path
    assert set(paths[BASE]) >= {"get", "post"}
    assert set(paths[f"{BASE}/{{rule_set_id}}"]) >= {"get", "put", "delete"}
    assert "422" in paths[f"{BASE}/{{rule_set_id}}/publish"]["post"]["responses"]


def test_healthz_does_not_touch_the_database(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
