"""导出 FastAPI OpenAPI 契约快照（离线，不连接 MySQL/Redis）。

用法：
    python backend/scripts/export_openapi.py
    python backend/scripts/export_openapi.py --output backend/tests/contract/openapi-baseline.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def export_openapi() -> dict:
    from app.main import app

    return app.openapi()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export VentaSync OpenAPI JSON schema")
    parser.add_argument(
        "--output",
        default="",
        help="Optional file path to write JSON schema (default: stdout)",
    )
    args = parser.parse_args(argv)
    payload = json.dumps(export_openapi(), ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
