"""CLI entry point for RM-12 SQLite library migrations.

Usage:
    python -m app.store.migrate init [--path <db>]
    python -m app.store.migrate status [--path <db>]
    python -m app.store.migrate upgrade [--to <version>] [--path <db>]
    python -m app.store.migrate downgrade --to <version> [--path <db>]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .migrations import MigrationError, downgrade, init_library, migration_status, upgrade


def _resolve_db_path(explicit_path: Optional[str]) -> Path:
    if explicit_path:
        return Path(explicit_path)
    from app.core.config import settings

    return Path(settings.resolved_library_path)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.store.migrate",
        description="Manage versioned SQL migrations for the unified SQLite library.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("init", "status"):
        p = sub.add_parser(name)
        p.add_argument("--path", default=None, help="Path to library.sqlite3")

    p_up = sub.add_parser("upgrade")
    p_up.add_argument("--path", default=None, help="Path to library.sqlite3")
    p_up.add_argument("--to", dest="target", type=int, default=None, help="Target version")

    p_down = sub.add_parser("downgrade")
    p_down.add_argument("--path", default=None, help="Path to library.sqlite3")
    p_down.add_argument("--to", dest="target", type=int, required=True, help="Target version")

    args = parser.parse_args(argv)
    db_path = _resolve_db_path(args.path)

    try:
        if args.command == "init":
            result = init_library(db_path)
        elif args.command == "status":
            result = migration_status(db_path)
        elif args.command == "upgrade":
            result = upgrade(db_path, target_version=args.target)
        elif args.command == "downgrade":
            result = downgrade(db_path, target_version=args.target)
        else:  # pragma: no cover
            parser.error(f"Unknown command: {args.command}")
            return 2
    except MigrationError as e:
        print(json.dumps({"ok": False, "error": type(e).__name__}), file=sys.stderr)
        return 1

    output = {
        "ok": True,
        "command": args.command,
        "exists": result["exists"],
        "current_version": result["current_version"],
        "latest_version": result["latest_version"],
        "pending": result["pending"],
        "applied_versions": [m["version"] for m in result["applied"]],
    }
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
