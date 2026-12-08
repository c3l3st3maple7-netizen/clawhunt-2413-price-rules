"""Request/response bodies for the price rule set API."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ValidationIssue(BaseModel):
    path: str = Field(examples=["products.meeting_room.list_price_cents"])
    message: str = Field(examples=["规则 1：缺少 meeting_room（会议室）的单价，四种产品类型都必须有"])


class ErrorBody(BaseModel):
    """422 / 409 / 403 payload. Every publish problem is listed, not just the first."""

    detail: str
    errors: list[ValidationIssue] | None = None


class PriceRuleSetCreate(BaseModel):
    site_id: str = Field(min_length=1, max_length=64, examples=["site-1"])
    effective_from: dt.date = Field(examples=["2026-12-20"])
    copy_from: uuid.UUID | None = Field(
        default=None, description="从同站点某版本复制明细；提供后忽略 details"
    )
    details: dict[str, Any] | None = Field(
        default=None, description="产品单价与底价、租期折扣、付款周期调整、数量折扣、免租规则、押金月数"
    )
    note: str | None = Field(default=None, max_length=500)


class PriceRuleSetUpdate(BaseModel):
    details: dict[str, Any] = Field(description="整组替换明细（只允许 draft）")
    note: str | None = Field(default=None, max_length=500)


class PriceRuleSetSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: str
    site_id: str
    version_no: int
    status: Literal["draft", "published", "archived"]
    effective_from: dt.date
    note: str | None = None
    published_by: str | None = None
    published_at: dt.datetime | None = None
    archived_at: dt.datetime | None = None
    created_at: dt.datetime
    created_by: str
    updated_at: dt.datetime
    updated_by: str


class PriceRuleSetDetail(PriceRuleSetSummary):
    details: dict[str, Any]


class PriceRuleSetList(BaseModel):
    items: list[PriceRuleSetSummary]
    total: int
    limit: int
    offset: int


class DiffProductChange(BaseModel):
    product_type: str
    change: Literal["added", "removed", "modified"]
    old_list_price_cents: int | None = None
    new_list_price_cents: int | None = None
    old_floor_price_cents: int | None = None
    new_floor_price_cents: int | None = None
    old_free_days: int | None = None
    new_free_days: int | None = None
    old_max_free_days: int | None = None
    new_max_free_days: int | None = None


class SectionChange(BaseModel):
    changed: bool
    old: Any = None
    new: Any = None


class DiffVersion(BaseModel):
    id: str
    version_no: int
    status: str
    effective_from: str


class PriceRuleSetDiff(BaseModel):
    from_: DiffVersion = Field(alias="from")
    to: DiffVersion
    products: list[DiffProductChange]
    effective_from: SectionChange
    term_discounts: SectionChange
    payment_adjustments: SectionChange
    quantity_discounts: SectionChange
    deposit_months: SectionChange
    note: SectionChange
    term_discounts_changed: bool
    payment_adjustments_changed: bool

    model_config = ConfigDict(populate_by_name=True)


class Principal(BaseModel):
    org_id: str
    user: str
    role: str
    site_id: str | None = None
