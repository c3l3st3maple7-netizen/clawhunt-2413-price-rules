"""The migration chain must be the single source of the schema and match the models."""

from __future__ import annotations

import os
import uuid

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.models import Base
from tests.conftest import ROOT, alembic_config


def test_single_alembic_head() -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert heads == ["0001_price_rule_sets"], heads


def test_models_match_the_migrated_schema(engine: Engine) -> None:
    """No drift between the ORM models and `alembic upgrade head`."""
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_table_columns_follow_the_platform_conventions(engine: Engine) -> None:
    columns = {c["name"]: c for c in inspect(engine).get_columns("sales_price_rule_sets")}
    for required in ("id", "org_id", "site_id", "created_at", "created_by", "updated_at",
                     "updated_by", "deleted_at"):
        assert required in columns, required
    assert columns["deleted_at"]["nullable"] is True
    assert columns["created_by"]["nullable"] is False
    assert str(columns["details"]["type"]) == "JSONB"
    assert str(columns["effective_from"]["type"]) == "DATE"


def test_version_uniqueness_is_per_tenant(engine: Engine) -> None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT string_agg(a.attname, ',' ORDER BY a.attnum) "
                "FROM pg_constraint c "
                "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
                "WHERE c.conname = 'uq_price_rule_version'"
            )
        ).first()
    assert row is not None
    assert row[0] == "org_id,site_id,version_no"


def test_live_version_index_is_partial(engine: Engine) -> None:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_price_rule_sets_live'")
        ).first()
    assert row is not None
    assert "deleted_at IS NULL" in row[0]


def test_upgrade_downgrade_upgrade_round_trip() -> None:
    """A clean database must survive head → base → head (downgrade is part of delivery)."""
    url = make_url(os.environ["DATABASE_URL"])
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    name = f"qa_roundtrip_{uuid.uuid4().hex[:8]}"
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        target = url.set(database=name)
        cfg = alembic_config(target.render_as_string(hide_password=False))
        engine = create_engine(target)
        try:
            command.upgrade(cfg, "head")
            assert inspect(engine).has_table("sales_price_rule_sets")

            command.downgrade(cfg, "base")
            assert not inspect(engine).has_table("sales_price_rule_sets")

            command.upgrade(cfg, "head")
            assert inspect(engine).has_table("sales_price_rule_sets")
        finally:
            engine.dispose()
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()
