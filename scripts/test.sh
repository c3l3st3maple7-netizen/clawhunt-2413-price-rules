#!/bin/sh
# Local QA gate: real PostgreSQL 16 (TCP + SCRAM) → ruff → mypy → alembic up/down/up → pytest.
set -eu
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
export DATABASE_URL=${DATABASE_URL:-postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55533/qa}
export APP_TIMEZONE=${APP_TIMEZONE:-Asia/Shanghai}
if [ -x scripts/pg_start.sh ] && [ -d "${PG_BIN:-/workspace/bounty-work/.pg16/root/bin}" ]; then
  sh scripts/pg_start.sh
  trap 'sh scripts/pg_stop.sh >/dev/null 2>&1 || true' EXIT INT TERM
fi
"$PY" -m ruff check --force-exclude app tests scripts
"$PY" -m mypy app tests
"$PY" scripts/reset_schema.py
"$PY" -m alembic upgrade head
"$PY" -m alembic downgrade base
"$PY" -m alembic upgrade head
"$PY" -m pytest -q "$@"
