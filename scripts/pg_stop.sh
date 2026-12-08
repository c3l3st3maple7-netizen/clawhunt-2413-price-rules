#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
BASE=${PG_BASE:-$PWD/.pgdata}
PG_BIN=${PG_BIN:-/workspace/bounty-work/.pg16/root/bin}
PG_LIB=${PG_LIB:-/workspace/bounty-work/.pg16/root/lib}
export LD_LIBRARY_PATH="$PG_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
"$PG_BIN/pg_ctl" -D "$BASE/data" -m immediate -w -t 20 stop >/dev/null 2>&1 || true
