"""Runtime settings. Every value comes from the environment (no secrets in code)."""

from __future__ import annotations

import os
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Asia/Shanghai"


class SettingsError(RuntimeError):
    """Raised when a required environment variable is missing or invalid."""


def database_url() -> str:
    """DSN for SQLAlchemy. Read lazily so importing the app never needs a database."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise SettingsError("DATABASE_URL 环境变量未设置（postgresql+psycopg://user:pass@host:5432/db）")
    return url


def app_timezone() -> ZoneInfo:
    """Business timezone for "today" (生效日不早于今天). Defaults to Asia/Shanghai."""
    name = os.environ.get("APP_TIMEZONE", DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001 - any bad tz name is a config error
        raise SettingsError(f"APP_TIMEZONE 不是有效的时区: {name}") from exc
