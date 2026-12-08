"""Third-party adversarial pass on price rule sets (#2413).

Each test below corresponds to a finding in docs/qa-review.md. Findings 1-4 were fixed in
the first pass (cross-tenant archive, int() crash, floor price invisible in diff, concurrent
double publish); the rest were found while the HTTP layer was added.
"""

from __future__ import annotations

import copy
import datetime as dt
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.models import PriceRuleSet
from app.price_rules import (
    Conflict,
    Invalid,
    NotFound,
    create_draft,
    delete_draft,
    diff,
    publish,
    update_draft,
)
from tests.conftest import TODAY


def _create(
    session: Session,
    payload: dict[str, Any] | None,
    *,
    org_id: str = "org-1",
    site_id: str = "S1",
    effective: dt.date | None = None,
) -> PriceRuleSet:
    return create_draft(
        session,
        org_id=org_id,
        site_id=site_id,
        effective_from=effective or dt.date(2026, 12, 10),
        details=payload,
        actor="lead",
    )


def test_publishing_one_tenant_does_not_archive_another_tenant(
    session: Session, details: dict[str, Any]
) -> None:
    a1 = _create(session, details, org_id="org-1")
    publish(session, a1.id, "lead-1")
    b1 = _create(session, details, org_id="org-2")
    publish(session, b1.id, "lead-2")
    refreshed = session.get(PriceRuleSet, a1.id)
    assert refreshed is not None
    assert refreshed.status == "published", "tenant A's live price table was archived"


def test_second_tenant_can_create_version_one_on_the_same_site(session: Session,
                                                              details: dict[str, Any]) -> None:
    _create(session, details, org_id="org-1")
    created = _create(session, details, org_id="org-2")
    assert created.version_no == 1


def test_non_numeric_price_is_a_field_error_not_a_crash(
    session: Session, details: dict[str, Any]
) -> None:
    details["products"][0]["list_price_cents"] = "abc"
    rule = _create(session, details)
    with pytest.raises(Invalid) as info:
        publish(session, rule.id, "lead-1")
    assert "products.workstation.list_price_cents" in {e["path"] for e in info.value.errors}


def test_integral_float_prices_are_accepted_like_javascript_sends_them(
    session: Session, details: dict[str, Any]
) -> None:
    details["products"][0]["list_price_cents"] = 200000.0
    details["products"][0]["floor_price_cents"] = 180000.0
    rule = _create(session, details)
    assert publish(session, rule.id, "lead-1").status == "published"


def test_fractional_price_is_still_a_field_error(session: Session, details: dict[str, Any]) -> None:
    details["products"][0]["list_price_cents"] = 200000.5
    rule = _create(session, details)
    with pytest.raises(Invalid):
        publish(session, rule.id, "lead-1")


@pytest.mark.parametrize(
    "payload",
    [
        {"products": "not-a-list"},
        {"products": [1, 2, 3]},
        {"products": [], "term_discounts": "nope"},
        {"products": [], "payment_adjustments": {"bps": 1}},
        {"products": [], "term_discounts": [{"min_term_months": "24", "bps": 100}]},
        [1, 2, 3],
    ],
)
def test_malformed_documents_raise_422_instead_of_500(session: Session, payload: Any) -> None:
    rule = _create(session, payload)
    with pytest.raises(Invalid):
        publish(session, rule.id, "lead-1")
    session.rollback()


def test_deleted_draft_cannot_be_updated_or_published(
    session: Session, details: dict[str, Any]
) -> None:
    rule = _create(session, details)
    delete_draft(session, rule.id, actor="lead")
    with pytest.raises(NotFound):
        update_draft(session, rule.id, details, actor="lead")
    with pytest.raises(NotFound):
        publish(session, rule.id, "lead")
    with pytest.raises(NotFound):
        diff(session, rule.id, rule.id)


def test_deleted_version_still_reserves_its_number(session: Session, details: dict[str, Any]) -> None:
    first = _create(session, details)
    delete_draft(session, first.id, actor="lead")
    second = _create(session, details)
    assert second.version_no == 2, "reusing a version number would rewrite history"


def test_diff_across_tenants_is_not_found(session: Session, details: dict[str, Any]) -> None:
    mine = _create(session, details, org_id="org-1")
    theirs = _create(session, details, org_id="org-2")
    with pytest.raises(NotFound):
        diff(session, mine.id, theirs.id)


def test_publish_twice_is_a_conflict(session: Session, details: dict[str, Any]) -> None:
    rule = _create(session, details)
    publish(session, rule.id, "lead")
    with pytest.raises(Conflict):
        publish(session, rule.id, "lead")


def test_copy_from_is_a_deep_copy(session: Session, details: dict[str, Any]) -> None:
    source = _create(session, details)
    copy = create_draft(
        session,
        org_id="org-1",
        site_id="S1",
        effective_from=dt.date(2026, 12, 11),
        details=None,
        actor="lead",
        copy_from=source.id,
    )
    copy.details["products"][0]["list_price_cents"] = 1
    session.commit()
    session.refresh(source)
    assert source.details["products"][0]["list_price_cents"] == 200_000


def test_concurrent_publish_of_one_draft_runs_once(engine: Engine, details: dict[str, Any]) -> None:
    with Session(engine) as sess:
        rule = _create(sess, details, site_id="S2")
        rule_id = rule.id

    def _publish(_: int) -> str:
        with Session(engine) as sess:
            try:
                publish(sess, rule_id, "lead-1")
            except Conflict:
                return "conflict"
            return "ok"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(pool.map(_publish, range(2)))

    assert outcomes == ["conflict", "ok"], outcomes
    with Session(engine) as sess:
        rows = sess.scalars(
            select(PriceRuleSet).where(PriceRuleSet.id == uuid.UUID(str(rule_id)))
        ).all()
    assert [row.status for row in rows] == ["published"]


def test_concurrent_drafts_get_distinct_versions(engine: Engine, details: dict[str, Any]) -> None:
    """Two managers saving a draft at the same moment used to hit the unique constraint."""

    def _create_draft(_: int) -> int:
        with Session(engine) as sess:
            rule = _create(sess, copy.deepcopy(details), site_id="S3")
            return rule.version_no

    with ThreadPoolExecutor(max_workers=4) as pool:
        versions = sorted(pool.map(_create_draft, range(4)))

    assert versions == [1, 2, 3, 4], versions


def test_publish_checks_effective_date_against_the_business_timezone(
    session: Session, details: dict[str, Any]
) -> None:
    """Rule 5 must use Asia/Shanghai "today", not the UTC date of the server."""
    from app.config import app_timezone

    today = dt.datetime.now(app_timezone()).date()
    rule = _create(session, details, effective=today)
    assert publish(session, rule.id, "lead", today=today).status == "published"

    stale = _create(session, details, effective=today - dt.timedelta(days=1))
    with pytest.raises(Invalid) as info:
        publish(session, stale.id, "lead", today=today)
    assert info.value.errors[0]["path"] == "effective_from"
    session.rollback()


def test_validation_reports_paths_for_every_broken_product(
    session: Session, details: dict[str, Any]
) -> None:
    for product in details["products"]:
        product["floor_price_cents"] = product["list_price_cents"] + 10
    rule = _create(session, details)
    with pytest.raises(Invalid) as info:
        publish(session, rule.id, "lead")
    paths = {e["path"] for e in info.value.errors}
    assert paths == {f"products.{p['product_type']}.floor_price_cents" for p in DETAILS_PRODUCTS}
    session.rollback()


DETAILS_PRODUCTS = [
    {"product_type": "workstation"},
    {"product_type": "private_office"},
    {"product_type": "meeting_room"},
    {"product_type": "event_space"},
]


def test_validation_does_not_depend_on_the_list_endpoint_date() -> None:
    from app.price_rules import validate

    doc = copy.deepcopy(
        {
            "products": [
                {"product_type": "workstation", "list_price_cents": 1, "floor_price_cents": 1},
                {"product_type": "private_office", "list_price_cents": 1, "floor_price_cents": 1},
                {"product_type": "meeting_room", "list_price_cents": 1, "floor_price_cents": 1},
                {"product_type": "event_space", "list_price_cents": 1, "floor_price_cents": 1},
            ]
        }
    )
    assert validate(doc, dt.date(2030, 1, 1), TODAY) == []
