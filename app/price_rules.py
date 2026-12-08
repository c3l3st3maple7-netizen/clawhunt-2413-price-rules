"""Six publish rules, version transitions and a field-level diff.

The module is deliberately framework-free: the FastAPI layer only translates the
exceptions below into 403/404/409/422 responses, so every rule is unit-testable
against a real PostgreSQL session.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.limits import MAX_LIST_ITEMS, LimitExceeded, sanitized_copy
from app.models import PriceRuleSet

PRODUCT_TYPES = ("workstation", "private_office", "meeting_room", "event_space")
PRODUCT_LABELS = {
    "workstation": "工位",
    "private_office": "独立办公室",
    "meeting_room": "会议室",
    "event_space": "活动空间",
}
READ_ROLES = frozenset({"sales_rep", "sales_supervisor", "site_lead", "sys_admin"})
WRITE_ROLES = frozenset({"site_lead", "sys_admin"})
STATUSES = ("draft", "published", "archived")
DETAIL_SECTIONS = (
    "products",
    "term_discounts",
    "payment_adjustments",
    "quantity_discounts",
    "deposit_months",
)
MAX_BPS = 10_000
PAYMENT_BPS_BOUND = 2_000


class DomainError(Exception):
    """Base class for errors that map onto an HTTP response."""


class NotFound(DomainError):
    """404: unknown id, soft-deleted row, or a row outside the caller's org/site scope."""


class Conflict(DomainError):
    """409: a state transition that the lifecycle does not allow."""


class Forbidden(DomainError):
    """403: the role may not perform this operation."""


class Invalid(DomainError):
    """422: publish-time validation. Carries every issue, not just the first one."""

    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("validation failed")
        self.errors = errors


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _as_int(value: Any) -> int | None:
    """JSON is untyped: int("abc") used to surface as a 500 from the publish endpoint.

    An integral float (180000.0) is what a JS client sends for an integer field, so it is
    accepted; booleans, strings and fractional values are rejected.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _issue(path: str, message: str) -> dict[str, str]:
    return {"path": path, "message": message}


def bounded_details(details: Any) -> Any:
    """Sanitised copy of an untrusted document, or 422 when it breaks the input bounds.

    Replaces `copy.deepcopy` on request data: only JSON types survive, and size, depth and
    item counts are capped (see `app.limits`), so a hostile document cannot allocate its way
    through the service. A document of the wrong shape is still stored and rejected at
    publish time by `validate()`, so the draft keeps the client's error to fix.
    """
    try:
        return sanitized_copy(details)
    except LimitExceeded as exc:
        raise Invalid([_issue("details", f"明细超出允许范围：{exc}")]) from exc


def _validate_products(details: dict[str, Any]) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    raw = details.get("products")
    if not isinstance(raw, list) or not raw:
        return [_issue("products", "规则 1：products 必须是非空数组，四种产品类型都必须有单价")]

    seen: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(_issue(f"products.{index}", "规则 1：产品条目必须是对象"))
            continue
        product_type = item.get("product_type")
        if not isinstance(product_type, str) or product_type not in PRODUCT_TYPES:
            errors.append(
                _issue(
                    f"products.{index}.product_type",
                    f"规则 1：未知产品类型 {product_type!r}，只允许 "
                    + "/".join(PRODUCT_TYPES),
                )
            )
            continue
        if product_type in seen:
            errors.append(
                _issue(f"products.{index}.product_type", f"规则 1：产品类型 {product_type} 重复")
            )
            continue
        seen[product_type] = item

    for product_type in PRODUCT_TYPES:
        product = seen.get(product_type)
        if product is None:
            errors.append(
                _issue(
                    f"products.{product_type}.list_price_cents",
                    f"规则 1：缺少 {product_type}（{PRODUCT_LABELS[product_type]}）的单价，"
                    "四种产品类型都必须有",
                )
            )
            continue

        list_price = _as_int(product.get("list_price_cents"))
        if list_price is None:
            errors.append(
                _issue(
                    f"products.{product_type}.list_price_cents",
                    "规则 2：挂牌价必须是整数（单位：分）",
                )
            )
        elif list_price <= 0:
            errors.append(
                _issue(f"products.{product_type}.list_price_cents", "规则 2：挂牌价必须大于 0")
            )

        floor_price = _as_int(product.get("floor_price_cents"))
        if floor_price is None:
            errors.append(
                _issue(f"products.{product_type}.floor_price_cents", "规则 2：底价必须是整数（单位：分）")
            )
        else:
            if floor_price < 0:
                errors.append(
                    _issue(f"products.{product_type}.floor_price_cents", "规则 2：底价不能为负数")
                )
            elif list_price is not None and floor_price > list_price:
                errors.append(
                    _issue(
                        f"products.{product_type}.floor_price_cents",
                        f"规则 2：底价（{floor_price}）不能高于挂牌价（{list_price}）",
                    )
                )

        free_raw = product.get("free_days", 0)
        max_free_raw = product.get("max_free_days", 0)
        free_days = _as_int(free_raw) if free_raw is not None else 0
        max_free_days = _as_int(max_free_raw) if max_free_raw is not None else 0
        if free_days is None:
            errors.append(
                _issue(f"products.{product_type}.free_days", "规则 6：免租天数必须是整数")
            )
        elif free_days < 0:
            errors.append(_issue(f"products.{product_type}.free_days", "规则 6：免租天数不能为负数"))
        if max_free_days is None:
            errors.append(
                _issue(f"products.{product_type}.max_free_days", "规则 6：最大免租天数必须是整数")
            )
        elif max_free_days < 0:
            errors.append(
                _issue(f"products.{product_type}.max_free_days", "规则 6：最大免租天数不能为负数")
            )
        elif free_days is not None and max_free_days < free_days:
            errors.append(
                _issue(
                    f"products.{product_type}.max_free_days",
                    f"规则 6：最大免租天数（{max_free_days}）不能小于免租天数（{free_days}）",
                )
            )
    return errors


def _validate_bps_list(
    details: dict[str, Any], section: str, low: int, high: int, rule: str
) -> list[dict[str, str]]:
    """Shared bps range check. `section` is a list of records that must carry `bps`."""
    errors: list[dict[str, str]] = []
    raw = details.get(section, [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        return [_issue(section, f"{rule}：{section} 必须是数组")]
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            errors.append(_issue(f"{section}.{index}", f"{rule}：{section} 条目必须是对象"))
            continue
        bps = _as_int(entry.get("bps"))
        if bps is None:
            errors.append(_issue(f"{section}.{index}.bps", f"{rule}：bps 必须是整数"))
            continue
        if not low <= bps <= high:
            errors.append(
                _issue(f"{section}.{index}.bps", f"{rule}：bps 必须在 {low} 至 {high} 之间")
            )
    return errors


def _validate_term_discounts(details: dict[str, Any]) -> list[dict[str, str]]:
    """Rule 3 (range) plus rule 4 (monotonic in min_term_months, not in array order)."""
    errors = _validate_bps_list(details, "term_discounts", 0, MAX_BPS, "规则 3")
    raw = details.get("term_discounts", [])
    if not isinstance(raw, list):
        errors.append(_issue("term_discounts", "规则 4：term_discounts 必须是数组"))
        return errors

    parsed: list[tuple[int, int, int]] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        months = _as_int(entry.get("min_term_months"))
        bps = _as_int(entry.get("bps"))
        if months is None or months <= 0:
            errors.append(
                _issue(
                    f"term_discounts.{index}.min_term_months",
                    "规则 4：min_term_months 必须是正整数",
                )
            )
            continue
        if bps is None:
            continue
        parsed.append((months, bps, index))

    parsed.sort()
    # A sorted sequence is non-decreasing iff every adjacent pair is. Comparing pairs of the
    # *sorted* list (not neighbours in the request array) is what makes rule 4 independent of
    # the order the client sent; one violation is enough to reject the document.
    ordered = sorted(parsed)
    month_steps = [entry[0] for entry in ordered]
    bps_steps = [entry[1] for entry in ordered]
    for position in range(1, len(ordered)):
        if month_steps[position] == month_steps[position - 1]:
            errors.append(
                _issue(
                    f"term_discounts.{ordered[position][2]}.min_term_months",
                    f"规则 4：min_term_months={month_steps[position]} 重复",
                )
            )
    for position in range(1, len(ordered)):
        if bps_steps[position] < bps_steps[position - 1]:
            errors.append(
                _issue(
                    "term_discounts",
                    "规则 4：租期折扣必须随 min_term_months 增大单调不减"
                    f"（{month_steps[position - 1]} 个月 {bps_steps[position - 1]}bps → "
                    f"{month_steps[position]} 个月 {bps_steps[position]}bps）",
                )
            )
            break
    return errors


def _validate_payment_adjustments(details: dict[str, Any]) -> list[dict[str, str]]:
    errors = _validate_bps_list(
        details, "payment_adjustments", -PAYMENT_BPS_BOUND, PAYMENT_BPS_BOUND, "规则 3"
    )
    raw = details.get("payment_adjustments", [])
    if not isinstance(raw, list):
        return errors
    cycles: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        cycle = entry.get("cycle")
        if not isinstance(cycle, str) or not cycle.strip():
            errors.append(
                _issue(
                    f"payment_adjustments.{index}.cycle",
                    "规则 3：付款周期 cycle 必须是非空字符串（monthly/quarterly/annual）",
                )
            )
            continue
        if cycle in cycles:
            errors.append(
                _issue(f"payment_adjustments.{index}.cycle", f"规则 3：付款周期 {cycle} 重复")
            )
        cycles.add(cycle)
    return errors


def _validate_quantity_discounts(details: dict[str, Any]) -> list[dict[str, str]]:
    errors = _validate_bps_list(details, "quantity_discounts", 0, MAX_BPS, "规则 3")
    raw = details.get("quantity_discounts", [])
    if not isinstance(raw, list):
        return errors
    units_seen: set[int] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        units = _as_int(entry.get("min_units"))
        if units is None or units <= 0:
            errors.append(
                _issue(f"quantity_discounts.{index}.min_units", "规则 3：min_units 必须是正整数")
            )
            continue
        if units in units_seen:
            errors.append(
                _issue(f"quantity_discounts.{index}.min_units", f"规则 3：min_units={units} 重复")
            )
        units_seen.add(units)
    return errors


def validate(details: Any, effective_from: dt.date, today: dt.date) -> list[dict[str, str]]:
    """Return every publish-time problem as {path, message}; empty list means publishable."""
    if not isinstance(details, dict):
        return [_issue("details", "规则 1：明细必须是 JSON 对象")]
    oversized = [
        _issue(section, f"{section} 条目数超过上限 {MAX_LIST_ITEMS}")
        for section in DETAIL_SECTIONS
        if isinstance(details.get(section), list) and len(details[section]) > MAX_LIST_ITEMS
    ]
    if oversized:
        # Reject before walking a hostile number of entries; the body cap alone cannot stop
        # a million tiny records from being slow to validate.
        return oversized
    errors: list[dict[str, str]] = []
    errors.extend(_validate_products(details))
    errors.extend(_validate_term_discounts(details))
    errors.extend(_validate_payment_adjustments(details))
    errors.extend(_validate_quantity_discounts(details))

    deposit = details.get("deposit_months", 0)
    deposit_months = _as_int(deposit) if deposit is not None else 0
    if deposit_months is None or deposit_months < 0:
        errors.append(_issue("deposit_months", "押金月数必须是非负整数"))

    if effective_from < today:
        errors.append(
            _issue("effective_from", f"规则 5：生效日 {effective_from.isoformat()} 不能早于今天 "
                   f"{today.isoformat()}")
        )
    return errors


def require_write(role: str) -> None:
    if role not in WRITE_ROLES:
        raise Forbidden("当前角色只读，不能维护价格规则集（需要 site_lead 或 sys_admin）")


def require_read(role: str) -> None:
    if role not in READ_ROLES:
        raise Forbidden("当前角色无权查看价格规则集")


# --------------------------------------------------------------------------- repository


def _version_lock(session: Session, org_id: str, site_id: str) -> None:
    """Serialise version allocation for one (org, site) inside the current transaction."""
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"sales-price-rule:{org_id}:{site_id}"},
    )


def get_rule_set(
    session: Session, rule_set_id: uuid.UUID, *, org_id: str, site_id: str | None = None
) -> PriceRuleSet:
    rule_set = session.get(PriceRuleSet, rule_set_id)
    if rule_set is None or rule_set.deleted_at is not None or rule_set.org_id != org_id:
        raise NotFound("价格规则集不存在")
    if site_id is not None and rule_set.site_id != site_id:
        raise NotFound("价格规则集不存在")
    return rule_set


def list_rule_sets(
    session: Session,
    *,
    org_id: str,
    site_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[PriceRuleSet], int]:
    conditions = [PriceRuleSet.org_id == org_id, PriceRuleSet.deleted_at.is_(None)]
    if site_id is not None:
        conditions.append(PriceRuleSet.site_id == site_id)
    if status is not None:
        conditions.append(PriceRuleSet.status == status)
    total = session.scalar(select(func.count()).select_from(PriceRuleSet).where(*conditions)) or 0
    rows = session.scalars(
        select(PriceRuleSet)
        .where(*conditions)
        .order_by(PriceRuleSet.site_id, PriceRuleSet.version_no.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


def current_published(session: Session, *, org_id: str, site_id: str) -> PriceRuleSet:
    row = session.scalars(
        select(PriceRuleSet)
        .where(
            PriceRuleSet.org_id == org_id,
            PriceRuleSet.site_id == site_id,
            PriceRuleSet.status == "published",
            PriceRuleSet.deleted_at.is_(None),
        )
        .order_by(PriceRuleSet.published_at.desc().nullslast(), PriceRuleSet.version_no.desc())
        .limit(1)
    ).first()
    if row is None:
        raise NotFound(f"站点 {site_id} 还没有已发布的价格规则集")
    return row


def create_draft(
    session: Session,
    *,
    org_id: str,
    site_id: str,
    effective_from: dt.date,
    details: dict[str, Any] | None,
    actor: str,
    copy_from: uuid.UUID | None = None,
    note: str | None = None,
) -> PriceRuleSet:
    _version_lock(session, org_id, site_id)
    version = int(
        session.scalar(
            select(func.max(PriceRuleSet.version_no)).where(
                PriceRuleSet.org_id == org_id, PriceRuleSet.site_id == site_id
            )
        )
        or 0
    ) + 1
    if copy_from is not None:
        source = session.get(PriceRuleSet, copy_from)
        # Cross-tenant/cross-site copy is reported as 404 so no existence leak happens.
        if (
            source is None
            or source.deleted_at is not None
            or source.org_id != org_id
            or source.site_id != site_id
        ):
            raise NotFound("copy_from 指定的价格规则集不存在")
        details = source.details
    if details is None:
        raise Invalid([_issue("details", "新建草稿必须提供 details 或 copy_from")])
    rule_set = PriceRuleSet(
        org_id=org_id,
        site_id=site_id,
        version_no=version,
        status="draft",
        effective_from=effective_from,
        details=bounded_details(details),
        note=note,
        created_by=actor,
        updated_by=actor,
    )
    session.add(rule_set)
    session.commit()
    return rule_set


def update_draft(
    session: Session, rule_set_id: uuid.UUID, details: dict[str, Any], *, actor: str
) -> PriceRuleSet:
    # FOR UPDATE: a concurrent publish must not slip between the status check and the write.
    rule_set = session.get(PriceRuleSet, rule_set_id, with_for_update=True)
    if rule_set is None or rule_set.deleted_at is not None:
        raise NotFound("价格规则集不存在")
    if rule_set.status != "draft":
        raise Conflict(f"只有草稿可以修改（当前状态：{rule_set.status}）")
    rule_set.details = bounded_details(details)
    rule_set.updated_by = actor
    rule_set.updated_at = utcnow()
    session.commit()
    return rule_set


def publish(
    session: Session,
    rule_set_id: uuid.UUID,
    actor: str,
    *,
    today: dt.date | None = None,
) -> PriceRuleSet:
    # FOR UPDATE: two concurrent publishes of the same draft both saw status == "draft".
    rule_set = session.get(PriceRuleSet, rule_set_id, with_for_update=True)
    if rule_set is None or rule_set.deleted_at is not None:
        raise NotFound("价格规则集不存在")
    if rule_set.status != "draft":
        raise Conflict(f"只有草稿可以发布（当前状态：{rule_set.status}）")
    errors = validate(rule_set.details, rule_set.effective_from, today or dt.date.today())
    if errors:
        raise Invalid(errors)

    current = session.scalars(
        select(PriceRuleSet)
        .where(
            PriceRuleSet.org_id == rule_set.org_id,
            PriceRuleSet.site_id == rule_set.site_id,
            PriceRuleSet.status == "published",
            PriceRuleSet.deleted_at.is_(None),
        )
        .with_for_update()
    ).all()
    now = utcnow()
    for old in current:
        old.status = "archived"
        old.archived_at = now
        old.updated_at = now
        old.updated_by = actor
    rule_set.status = "published"
    rule_set.published_by = actor
    rule_set.published_at = now
    rule_set.updated_by = actor
    rule_set.updated_at = now
    session.commit()
    return rule_set


def delete_draft(session: Session, rule_set_id: uuid.UUID, *, actor: str) -> None:
    rule_set = session.get(PriceRuleSet, rule_set_id, with_for_update=True)
    if rule_set is None or rule_set.deleted_at is not None:
        raise NotFound("价格规则集不存在")
    if rule_set.status != "draft":
        raise Conflict("已发布版本被历史报价引用，不允许删除")
    now = utcnow()
    rule_set.deleted_at = now
    rule_set.updated_at = now
    rule_set.updated_by = actor
    session.commit()


# --------------------------------------------------------------------------- diff


def _product_changes(
    old_products: dict[str, dict[str, Any]], new_products: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for product_type in sorted(set(old_products) | set(new_products)):
        old = old_products.get(product_type)
        new = new_products.get(product_type)
        if new is None:
            change = "removed"
        elif old is None:
            change = "added"
        else:
            fields = ("list_price_cents", "floor_price_cents", "free_days", "max_free_days")
            if all(old.get(field) == new.get(field) for field in fields):
                continue
            change = "modified"
        old = old or {}
        new = new or {}
        item: dict[str, Any] = {"product_type": product_type, "change": change}
        for field in ("list_price_cents", "floor_price_cents", "free_days", "max_free_days"):
            item[f"old_{field}"] = old.get(field)
            item[f"new_{field}"] = new.get(field)
        changes.append(item)
    return changes


def _section_change(old: Any, new: Any) -> dict[str, Any]:
    return {"changed": old != new, "old": old, "new": new}


def diff(session: Session, from_id: uuid.UUID, to_id: uuid.UUID) -> dict[str, Any]:
    left = session.get(PriceRuleSet, from_id)
    right = session.get(PriceRuleSet, to_id)
    if (
        left is None
        or right is None
        or left.deleted_at is not None
        or right.deleted_at is not None
        or left.org_id != right.org_id
        or left.site_id != right.site_id
    ):
        raise NotFound("价格规则集不存在，或两个版本不属于同一站点")

    old_details, new_details = left.details, right.details
    old_products = {
        item["product_type"]: item
        for item in old_details.get("products", [])
        if isinstance(item, dict) and isinstance(item.get("product_type"), str)
    }
    new_products = {
        item["product_type"]: item
        for item in new_details.get("products", [])
        if isinstance(item, dict) and isinstance(item.get("product_type"), str)
    }

    result: dict[str, Any] = {
        "from": {
            "id": str(left.id),
            "version_no": left.version_no,
            "status": left.status,
            "effective_from": left.effective_from.isoformat(),
        },
        "to": {
            "id": str(right.id),
            "version_no": right.version_no,
            "status": right.status,
            "effective_from": right.effective_from.isoformat(),
        },
        "products": _product_changes(old_products, new_products),
        "effective_from": _section_change(
            left.effective_from.isoformat(), right.effective_from.isoformat()
        ),
        "term_discounts": _section_change(
            old_details.get("term_discounts"), new_details.get("term_discounts")
        ),
        "payment_adjustments": _section_change(
            old_details.get("payment_adjustments"), new_details.get("payment_adjustments")
        ),
        "quantity_discounts": _section_change(
            old_details.get("quantity_discounts"), new_details.get("quantity_discounts")
        ),
        "deposit_months": _section_change(
            old_details.get("deposit_months"), new_details.get("deposit_months")
        ),
        "note": _section_change(left.note, right.note),
    }
    # Kept for earlier consumers that only checked the section-level booleans.
    result["term_discounts_changed"] = result["term_discounts"]["changed"]
    result["payment_adjustments_changed"] = result["payment_adjustments"]["changed"]
    return result
