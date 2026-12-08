"""Write the OpenAPI description to docs/openapi.json (no database required)."""

from __future__ import annotations

import json
from pathlib import Path

from app.main import create_app

TARGET = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"


def main() -> None:
    spec = create_app().openapi()
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    print(f"wrote {TARGET} ({len(spec['paths'])} paths)")


if __name__ == "__main__":
    main()
