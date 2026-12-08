"""Price rule sets stored as a versioned JSONB document.

Columns follow the platform-wide conventions: UUID primary key, org_id/site_id scope,
created_at/created_by/updated_at/updated_by audit columns and deleted_at soft delete.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class PriceRuleSet(Base):
    __tablename__ = "sales_price_rule_sets"
    # org_id is part of the key: two tenants share a site in this model, so (site, version)
    # alone made tenant B unable to create version 1.
    __table_args__ = (
        UniqueConstraint("org_id", "site_id", "version_no", name="uq_price_rule_version"),
        CheckConstraint(
            "status IN ('draft', 'published', 'archived')", name="ck_price_rule_sets_status"
        ),
        Index("ix_price_rule_sets_scope", "org_id", "site_id", "status"),
        Index(
            "ix_price_rule_sets_live",
            "org_id",
            "site_id",
            "version_no",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=text("'draft'"))
    effective_from: Mapped[dt.date] = mapped_column(Date, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
