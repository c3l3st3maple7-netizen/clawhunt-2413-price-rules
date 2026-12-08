"""price rule sets: versioned JSONB table (ticket S3-SALES-030)

Revision ID: 0001_price_rule_sets
Revises:
Create Date: 2026-12-08 22:30:00

Creates `sales_price_rule_sets` with the platform conventions (UUID pk, org/site scope,
audit columns, deleted_at soft delete), the per-tenant version uniqueness this ticket
relies on, and two indexes: one for the status-filtered list, one partial index for the
live (non-deleted) version lookup.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_price_rule_sets"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sales_price_rule_sets",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        # Every amount is stored as integer cents inside the JSONB document.
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("published_by", sa.String(length=100), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.String(length=100), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'archived')", name="ck_price_rule_sets_status"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "site_id", "version_no", name="uq_price_rule_version"),
    )
    op.create_index(
        "ix_price_rule_sets_scope", "sales_price_rule_sets", ["org_id", "site_id", "status"]
    )
    op.create_index(
        "ix_price_rule_sets_live",
        "sales_price_rule_sets",
        ["org_id", "site_id", "version_no"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_price_rule_sets_live", table_name="sales_price_rule_sets")
    op.drop_index("ix_price_rule_sets_scope", table_name="sales_price_rule_sets")
    op.drop_table("sales_price_rule_sets")
