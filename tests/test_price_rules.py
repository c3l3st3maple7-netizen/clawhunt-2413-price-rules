"""Acceptance tests: six publish rules, version transitions, diff, roles."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PriceRuleSet
from app.price_rules import (
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    create_draft,
    delete_draft,
    diff,
    get_rule_set,
    publish,
    require_write,
    update_draft,
    validate,
)
from tests.conftest import DETAILS, TODAY


def _draft(
    session: Session,
    payload: dict[str, Any] | None = None,
    effective: dt.date = TODAY,
    *,
    org_id: str = "org-1",
    site_id: str = "site-1",
    actor: str = "lead-0",
) -> PriceRuleSet:
    return create_draft(
        session,
        org_id=org_id,
        site_id=site_id,
        effective_from=effective,
        details=payload,
        actor=actor,
    )


def test_valid_document_has_no_errors(details: dict[str, Any]) -> None:
    assert validate(details, TODAY, TODAY) == []


def test_rule1_missing_product_type(details: dict[str, Any]) -> None:
    details["products"] = [p for p in details["products"] if p["product_type"] != "meeting_room"]
    errors = validate(details, TODAY, TODAY)
    assert [e["path"] for e in errors] == ["products.meeting_room.list_price_cents"]
    assert "规则 1" in errors[0]["message"]


def test_rule1_duplicate_product_type_is_rejected(details: dict[str, Any]) -> None:
    details["products"].append(dict(details["products"][0]))
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "products.4.product_type" and "重复" in e["message"] for e in errors)


def test_rule1_unknown_product_type_is_rejected(details: dict[str, Any]) -> None:
    details["products"][0]["product_type"] = "parking"
    paths = {e["path"] for e in validate(details, TODAY, TODAY)}
    assert "products.0.product_type" in paths
    assert "products.workstation.list_price_cents" in paths


def test_rule2_floor_above_list(details: dict[str, Any]) -> None:
    details["products"][0]["floor_price_cents"] = details["products"][0]["list_price_cents"] + 1
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "products.workstation.floor_price_cents" for e in errors)


def test_rule2_zero_list_price(details: dict[str, Any]) -> None:
    details["products"][2]["list_price_cents"] = 0
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "products.meeting_room.list_price_cents" for e in errors)


def test_rule2_negative_floor_price_is_rejected(details: dict[str, Any]) -> None:
    details["products"][0]["floor_price_cents"] = -1
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "products.workstation.floor_price_cents" for e in errors)


def test_rule3_bps_out_of_range(details: dict[str, Any]) -> None:
    details["payment_adjustments"][1]["bps"] = -2001
    details["term_discounts"][1]["bps"] = 10_001
    errors = validate(details, TODAY, TODAY)
    paths = {e["path"] for e in errors}
    assert "payment_adjustments.1.bps" in paths
    assert "term_discounts.1.bps" in paths


def test_rule3_quantity_discount_bps_out_of_range(details: dict[str, Any]) -> None:
    details["quantity_discounts"][1]["bps"] = -50
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "quantity_discounts.1.bps" for e in errors)


def test_rule4_term_discount_monotonic(details: dict[str, Any]) -> None:
    details["term_discounts"][2]["bps"] = 300
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "term_discounts" and "单调" in e["message"] for e in errors)


def test_rule4_is_evaluated_by_min_term_months_not_array_order(details: dict[str, Any]) -> None:
    details["term_discounts"] = [
        {"min_term_months": 36, "bps": 1000},
        {"min_term_months": 12, "bps": 0},
        {"min_term_months": 24, "bps": 500},
    ]
    assert validate(details, TODAY, TODAY) == []


def test_rule4_catches_a_violation_inside_a_long_sequence(details: dict[str, Any]) -> None:
    """Six steps where only one pair breaks the trend must still be rejected."""
    details["term_discounts"] = [
        {"min_term_months": 6, "bps": 0},
        {"min_term_months": 12, "bps": 500},
        {"min_term_months": 18, "bps": 400},
        {"min_term_months": 24, "bps": 600},
        {"min_term_months": 36, "bps": 900},
    ]
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "term_discounts" and "规则 4" in e["message"] for e in errors)


def test_rule4_accepts_a_long_monotonic_sequence(details: dict[str, Any]) -> None:
    details["term_discounts"] = [
        {"min_term_months": 6, "bps": 0},
        {"min_term_months": 12, "bps": 100},
        {"min_term_months": 18, "bps": 200},
        {"min_term_months": 24, "bps": 600},
        {"min_term_months": 36, "bps": 900},
    ]
    assert validate(details, TODAY, TODAY) == []


def test_rule4_duplicate_min_term_months_is_rejected(details: dict[str, Any]) -> None:
    details["term_discounts"].append({"min_term_months": 24, "bps": 700})
    errors = validate(details, TODAY, TODAY)
    assert any("重复" in e["message"] for e in errors)


def test_rule5_effective_from_in_the_past(details: dict[str, Any]) -> None:
    errors = validate(details, TODAY - dt.timedelta(days=1), TODAY)
    assert [e["path"] for e in errors] == ["effective_from"]
    assert "规则 5" in errors[0]["message"]


def test_rule5_effective_from_today_is_allowed(details: dict[str, Any]) -> None:
    assert validate(details, TODAY, TODAY) == []


def test_rule6_max_free_days_below_free_days(details: dict[str, Any]) -> None:
    details["products"][1]["max_free_days"] = 3
    errors = validate(details, TODAY, TODAY)
    assert any(e["path"] == "products.private_office.max_free_days" for e in errors)


def test_all_six_rules_are_reported_in_one_response(details: dict[str, Any]) -> None:
    details["products"] = [p for p in details["products"] if p["product_type"] != "event_space"]
    details["products"][0]["floor_price_cents"] = 999_999
    details["products"][1]["max_free_days"] = 1
    details["term_discounts"][1]["bps"] = 10_001
    details["term_discounts"][2]["bps"] = 100
    errors = validate(details, TODAY - dt.timedelta(days=3), TODAY)
    paths = {e["path"] for e in errors}
    assert {
        "products.event_space.list_price_cents",
        "products.workstation.floor_price_cents",
        "term_discounts.1.bps",
        "term_discounts",
        "effective_from",
        "products.private_office.max_free_days",
    } <= paths


def test_publish_archives_previous_version(session: Session, details: dict[str, Any]) -> None:
    first = _draft(session, details)
    publish(session, first.id, "lead", today=TODAY)
    second = _draft(session, details, effective=TODAY + dt.timedelta(days=1))
    publish(session, second.id, "lead", today=TODAY)
    statuses = {row.id: row.status for row in session.scalars(select(PriceRuleSet)).all()}
    assert statuses[first.id] == "archived"
    assert statuses[second.id] == "published"
    assert first.archived_at is not None


def test_put_on_published_returns_conflict(session: Session, details: dict[str, Any]) -> None:
    rule_set = _draft(session, details)
    publish(session, rule_set.id, "lead", today=TODAY)
    with pytest.raises(Conflict):
        update_draft(session, rule_set.id, details, actor="lead")


def test_put_on_archived_is_also_refused(session: Session, details: dict[str, Any]) -> None:
    first = _draft(session, details)
    publish(session, first.id, "lead", today=TODAY)
    second = _draft(session, details, effective=TODAY + dt.timedelta(days=1))
    publish(session, second.id, "lead", today=TODAY)
    with pytest.raises(Conflict):
        update_draft(session, first.id, details, actor="lead")


def test_publish_with_errors_lists_every_path(session: Session, details: dict[str, Any]) -> None:
    details["products"][0]["floor_price_cents"] = 999_999
    rule_set = _draft(session, details)
    with pytest.raises(Invalid) as exc:
        publish(session, rule_set.id, "lead", today=TODAY)
    paths = {e["path"] for e in exc.value.errors}
    assert "products.workstation.floor_price_cents" in paths
    session.rollback()
    refreshed = session.get(PriceRuleSet, rule_set.id)
    assert refreshed is not None
    assert refreshed.status == "draft", "a rejected publish must not change the state"


def test_diff_reports_changed_unit_prices(session: Session, details: dict[str, Any]) -> None:
    first = _draft(session, details)
    publish(session, first.id, "lead", today=TODAY)
    changed = {**details, "products": [dict(p) for p in details["products"]]}
    changed["products"][0]["list_price_cents"] = 220_000
    changed["products"][1]["list_price_cents"] = 2_100_000
    second = _draft(session, changed, effective=TODAY + dt.timedelta(days=1))
    result = diff(session, first.id, second.id)
    pairs = {
        row["product_type"]: (row["old_list_price_cents"], row["new_list_price_cents"])
        for row in result["products"]
    }
    assert pairs == {"workstation": (200_000, 220_000), "private_office": (2_000_000, 2_100_000)}
    assert all(row["change"] == "modified" for row in result["products"])
    assert result["term_discounts"]["changed"] is False
    assert result["from"]["version_no"] == 1
    assert result["to"]["version_no"] == 2


def test_diff_reports_floor_price_changes(session: Session, details: dict[str, Any]) -> None:
    left = _draft(session, details)
    changed = {**details, "products": [dict(p) for p in details["products"]]}
    changed["products"][0]["floor_price_cents"] = 120_000
    right = _draft(session, changed, effective=TODAY + dt.timedelta(days=1))
    row = diff(session, left.id, right.id)["products"][0]
    assert row["old_floor_price_cents"] == 180_000
    assert row["new_floor_price_cents"] == 120_000


def test_diff_reports_added_and_removed_products(session: Session, details: dict[str, Any]) -> None:
    left = _draft(session, details)
    changed = {**details, "products": [dict(p) for p in details["products"][:3]]}
    right = _draft(session, changed, effective=TODAY + dt.timedelta(days=1))
    changes = {row["product_type"]: row["change"] for row in diff(session, left.id, right.id)["products"]}
    assert changes == {"event_space": "removed"}


def test_diff_surfaces_section_details(session: Session, details: dict[str, Any]) -> None:
    left = _draft(session, details)
    changed = {**details, "deposit_months": 3}
    right = _draft(session, changed, effective=TODAY + dt.timedelta(days=1))
    result = diff(session, left.id, right.id)
    assert result["deposit_months"] == {"changed": True, "old": 2, "new": 3}
    assert result["products"] == []


def test_delete_published_is_refused(session: Session, details: dict[str, Any]) -> None:
    rule_set = _draft(session, details)
    publish(session, rule_set.id, "lead", today=TODAY)
    with pytest.raises(Conflict):
        delete_draft(session, rule_set.id, actor="lead")


def test_delete_draft_soft_deletes_and_hides_the_row(
    session: Session, details: dict[str, Any]
) -> None:
    rule_set = _draft(session, details)
    delete_draft(session, rule_set.id, actor="lead")
    row = session.get(PriceRuleSet, rule_set.id)
    assert row is not None, "the row must stay for audit; delete is a soft delete"
    assert row.deleted_at is not None
    with pytest.raises(NotFound):
        get_rule_set(session, rule_set.id, org_id="org-1")
    with pytest.raises(NotFound):
        delete_draft(session, rule_set.id, actor="lead")


def test_read_only_role_cannot_write() -> None:
    with pytest.raises(Forbidden):
        require_write("sales_rep")
    with pytest.raises(Forbidden):
        require_write("sales_supervisor")
    require_write("site_lead")
    require_write("sys_admin")


def test_copy_from_duplicates_the_document(session: Session, details: dict[str, Any]) -> None:
    first = _draft(session, details)
    copy = create_draft(
        session,
        org_id="org-1",
        site_id="site-1",
        effective_from=TODAY,
        details=None,
        actor="lead",
        copy_from=first.id,
    )
    assert copy.details == first.details
    assert copy.details is not first.details
    assert copy.version_no == 2


def test_copy_from_another_tenant_is_not_found(session: Session, details: dict[str, Any]) -> None:
    theirs = _draft(session, details, org_id="org-2")
    with pytest.raises(NotFound):
        create_draft(
            session,
            org_id="org-1",
            site_id="site-1",
            effective_from=TODAY,
            details=None,
            actor="lead",
            copy_from=theirs.id,
        )


def test_version_numbers_are_per_tenant(session: Session, details: dict[str, Any]) -> None:
    mine = _draft(session, details, org_id="org-1")
    theirs = _draft(session, details, org_id="org-2")
    assert (mine.version_no, theirs.version_no) == (1, 1)


def test_create_without_details_or_source_is_invalid(session: Session) -> None:
    with pytest.raises(Invalid):
        create_draft(
            session,
            org_id="org-1",
            site_id="site-1",
            effective_from=TODAY,
            details=None,
            actor="lead",
        )


def test_unknown_id_is_not_found(session: Session) -> None:
    with pytest.raises(NotFound):
        get_rule_set(session, uuid.uuid4(), org_id="org-1")


def test_draft_can_hold_an_incomplete_document_until_publish(session: Session) -> None:
    rule_set = _draft(session, {"products": []})
    assert rule_set.details == {"products": []}
    with pytest.raises(Invalid):
        publish(session, rule_set.id, "lead", today=TODAY)


def test_valid_document_in_details_fixture_is_the_documented_shape() -> None:
    assert {p["product_type"] for p in DETAILS["products"]} == {
        "workstation",
        "private_office",
        "meeting_room",
        "event_space",
    }
