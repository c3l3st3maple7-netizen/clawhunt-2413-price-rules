"""Drop and recreate the `public` schema of the local QA database.

Only used by scripts/test.sh against the throw-away local cluster: the PoC's schema is
owned by Alembic, so a leftover table from an earlier revision must not satisfy
`upgrade head`. Never point this at a shared database.
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine, text


def main() -> None:
    url = os.environ["DATABASE_URL"]
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    print("reset schema: public")


if __name__ == "__main__":
    main()
