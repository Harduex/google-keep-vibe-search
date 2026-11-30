"""Versioned, paired up/down SQL migration runner for the RM-12 SQLite library.

Checked-in SQL files under ``app/store/migrations/`` (``NNNN_name.up.sql`` and
``NNNN_name.down.sql``) are the sole definition of schema creation and evolution.
This package selects and executes ordered SQL inside exclusive transactions and
tracks applied versions in ``schema_migrations``, separate from ``index_state``.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from ..privacy import harden_library_sidecars, harden_private_dir

log = logging.getLogger(__name__)

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent

_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.(up|down)\.sql$")

# Process-wide lock serializing migration runs on the same process.
_MIGRATION_LOCK = threading.Lock()


class MigrationError(RuntimeError):
    """Base error for schema migration failures."""


class LibraryNotInitializedError(MigrationError):
    """Raised when opening a library path that does not exist yet."""


class LegacySchemaError(MigrationError):
    """Raised when opening a pre-RM-12 or unmanaged SQLite database."""


class IncompatibleSchemaError(MigrationError):
    """Raised when a database has an unknown, newer, or mismatched schema version."""


@dataclass(frozen=True)
class MigrationPair:
    version: int
    name: str
    up_path: Path
    down_path: Path
    checksum: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _split_sql_statements(sql: str) -> List[str]:
    """Split a SQL script into executable statements without autocommitting.

    ``sqlite3.Connection.executescript`` issues an implicit COMMIT before running
    and breaks transactional rollback on failed migrations. Splitting with
    ``sqlite3.complete_statement`` lets every statement execute inside one
    explicit ``BEGIN EXCLUSIVE ... COMMIT / ROLLBACK`` transaction.
    """
    statements: List[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        stripped = line.strip()
        if not buf.strip() and (not stripped or stripped.startswith("--")):
            continue
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt and not stmt.startswith("--"):
                statements.append(stmt)
            buf = ""
    if buf.strip():
        statements.append(buf.strip())
    return statements


def discover_migrations(migrations_dir: Optional[Path] = None) -> List[MigrationPair]:
    """Discover and validate ordered paired ``NNNN_name.{up,down}.sql`` files."""
    directory = Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    if not directory.is_dir():
        raise MigrationError(f"Migrations directory does not exist: {directory.name}")

    ups: Dict[int, tuple[str, Path]] = {}
    downs: Dict[int, tuple[str, Path]] = {}

    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        m = _MIGRATION_FILE_RE.match(entry.name)
        if not m:
            continue
        version = int(m.group(1))
        name = m.group(2)
        direction = m.group(3)
        if direction == "up":
            if version in ups:
                raise MigrationError(f"Duplicate up migration version {version}")
            ups[version] = (name, entry)
        else:
            if version in downs:
                raise MigrationError(f"Duplicate down migration version {version}")
            downs[version] = (name, entry)

    if set(ups.keys()) != set(downs.keys()):
        raise MigrationError("Unpaired migration SQL files detected")
    if not ups:
        raise MigrationError("No SQL migrations found")

    pairs: List[MigrationPair] = []
    for version in sorted(ups.keys()):
        up_name, up_path = ups[version]
        down_name, down_path = downs[version]
        if up_name != down_name:
            raise MigrationError(f"Migration name mismatch for version {version}")
        checksum = hashlib.sha256(up_path.read_bytes()).hexdigest()
        pairs.append(
            MigrationPair(
                version=version,
                name=up_name,
                up_path=up_path,
                down_path=down_path,
                checksum=checksum,
            )
        )
    return pairs


def _connect_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing SQLite file read-only, reading uncheckpointed WAL state if present."""
    resolved = path.resolve()
    posix_path = resolved.as_posix()
    prefix = "/" if not posix_path.startswith("/") else ""
    base_uri = f"file:{prefix}{quote(posix_path, safe='/:')}?mode=ro"
    wal_path = resolved.with_name(f"{resolved.name}-wal")
    has_wal = wal_path.exists() and wal_path.stat().st_size > 0
    try:
        conn = sqlite3.connect(base_uri, uri=True, isolation_level=None)
    except sqlite3.OperationalError:
        if has_wal:
            raise
        conn = sqlite3.connect(f"{base_uri}&immutable=1", uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _connect_rw(path: Path) -> sqlite3.Connection:
    harden_private_dir(path.parent)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA busy_timeout=5000")
    except BaseException:
        conn.close()
        raise
    return conn


def _inspect_readonly(path: Path, pairs: List[MigrationPair]) -> tuple[bool, List[Dict[str, Any]]]:
    """Inspect an existing DB strictly read-only.

    Returns ``(has_migrations_table, applied_rows)``.
    Raises ``LegacySchemaError`` or ``IncompatibleSchemaError`` without touching
    the file if the DB is a legacy pre-RM-12 schema or an unknown/newer schema.
    """
    try:
        conn = _connect_readonly(path)
    except sqlite3.DatabaseError as e:
        raise IncompatibleSchemaError(f"Unreadable SQLite database: {type(e).__name__}") from e

    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' " "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        if "schema_migrations" not in tables:
            if tables:
                raise LegacySchemaError(
                    "Legacy or unmanaged SQLite database detected; "
                    "start a fresh library and import from backup instead."
                )
            return False, []

        rows = conn.execute(
            "SELECT version, name, checksum, applied_at FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
        applied = [dict(r) for r in rows]
    except sqlite3.DatabaseError as e:
        raise IncompatibleSchemaError(f"Invalid SQLite schema metadata: {type(e).__name__}") from e
    finally:
        conn.close()

    by_version = {p.version: p for p in pairs}
    latest = max(by_version.keys())
    for row in applied:
        ver = int(row["version"])
        if ver > latest or ver not in by_version:
            raise IncompatibleSchemaError(
                f"Unsupported schema version {ver} (supported max={latest})"
            )
        if row["checksum"] != by_version[ver].checksum:
            raise IncompatibleSchemaError(f"Schema checksum mismatch at version {ver}")

    return True, applied


def _require_non_dir_db_path(db_path: Path) -> None:
    if db_path.is_dir():
        raise IncompatibleSchemaError(
            "Selected library path is a directory, not a SQLite database."
        )


def validate_library_schema(
    path: str | Path,
    migrations_dir: Optional[Path] = None,
) -> int:
    """Validate that ``path`` exists, is a valid RM-12 library, and is at latest version.

    Never creates or modifies files on disk.
    """
    db_path = Path(path)
    _require_non_dir_db_path(db_path)
    if not db_path.exists():
        raise LibraryNotInitializedError(
            "Selected library does not exist; initialize a new library explicitly."
        )
    pairs = discover_migrations(migrations_dir)
    has_table, applied = _inspect_readonly(db_path, pairs)
    if not has_table or not applied:
        raise LibraryNotInitializedError(
            "Library database is empty and has no applied schema migrations."
        )
    current = max(int(r["version"]) for r in applied)
    latest = max(p.version for p in pairs)
    if current < latest:
        raise IncompatibleSchemaError(
            f"Library schema version {current} is behind latest {latest}; run migration upgrade."
        )
    return current


def migration_status(
    path: str | Path,
    migrations_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Return schema status after enforcing the selected library's filesystem privacy."""
    db_path = Path(path)
    _require_non_dir_db_path(db_path)
    pairs = discover_migrations(migrations_dir)
    latest = max(p.version for p in pairs)

    if not db_path.exists():
        return {
            "exists": False,
            "current_version": 0,
            "latest_version": latest,
            "applied": [],
            "pending": [p.version for p in pairs],
        }

    harden_library_sidecars(db_path)
    _, applied = _inspect_readonly(db_path, pairs)
    applied_versions = {int(r["version"]) for r in applied}
    current = max(applied_versions) if applied_versions else 0
    pending = [p.version for p in pairs if p.version not in applied_versions]
    return {
        "exists": True,
        "current_version": current,
        "latest_version": latest,
        "applied": applied,
        "pending": pending,
    }


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            checksum TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """)


def init_library(
    path: str | Path,
    migrations_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Explicitly initialize a brand-new SQLite library and apply all migrations.

    Refuses without modifying database schema or content (after enforcing
    owner-only filesystem permissions) if ``path`` already holds a legacy or
    incompatible database. Idempotent if ``path`` is already an initialized
    RM-12 library.
    """
    db_path = Path(path)
    _require_non_dir_db_path(db_path)
    pairs = discover_migrations(migrations_dir)

    with _MIGRATION_LOCK:
        if db_path.exists():
            harden_library_sidecars(db_path)
            _inspect_readonly(db_path, pairs)
        else:
            harden_private_dir(db_path.parent)

    return upgrade(db_path, migrations_dir=migrations_dir)


def upgrade(
    path: str | Path,
    target_version: Optional[int] = None,
    migrations_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Apply pending up migrations up to ``target_version`` (default: latest)."""
    db_path = Path(path)
    _require_non_dir_db_path(db_path)
    pairs = discover_migrations(migrations_dir)
    latest = max(p.version for p in pairs)
    target = latest if target_version is None else int(target_version)

    if target < 0 or (target > 0 and target not in {p.version for p in pairs}):
        raise MigrationError(f"Unknown target migration version: {target}")

    with _MIGRATION_LOCK:
        if db_path.exists():
            harden_library_sidecars(db_path)
            _, applied_rows = _inspect_readonly(db_path, pairs)
        else:
            harden_private_dir(db_path.parent)
            applied_rows = []

        applied_versions = {int(r["version"]) for r in applied_rows}
        to_apply = [p for p in pairs if p.version <= target and p.version not in applied_versions]

        conn = _connect_rw(db_path)
        try:
            conn.execute("BEGIN EXCLUSIVE")
            try:
                _ensure_migrations_table(conn)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

            for pair in to_apply:
                statements = _split_sql_statements(pair.up_path.read_text(encoding="utf-8"))
                conn.execute("BEGIN EXCLUSIVE")
                try:
                    for stmt in statements:
                        conn.execute(stmt)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, name, checksum, applied_at) "
                        "VALUES (?, ?, ?, ?)",
                        (pair.version, pair.name, pair.checksum, _utc_now()),
                    )
                    conn.execute("COMMIT")
                except BaseException as e:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    log.error(
                        "migration upgrade failed: version=%d exc=%s",
                        pair.version,
                        type(e).__name__,
                    )
                    raise MigrationError(
                        f"Upgrade failed at version {pair.version}: {type(e).__name__}"
                    ) from e
                log.info("migration applied: version=%d name=%s", pair.version, pair.name)
        finally:
            conn.close()
            harden_library_sidecars(db_path)

    return migration_status(db_path, migrations_dir=migrations_dir)


def downgrade(
    path: str | Path,
    target_version: int = 0,
    migrations_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Explicitly roll back applied migrations down to ``target_version``."""
    db_path = Path(path)
    _require_non_dir_db_path(db_path)
    if not db_path.exists():
        raise LibraryNotInitializedError("Cannot downgrade: library database does not exist.")

    pairs = discover_migrations(migrations_dir)
    target = int(target_version)
    if target < 0 or (target > 0 and target not in {p.version for p in pairs}):
        raise MigrationError(f"Unknown target downgrade version: {target}")

    with _MIGRATION_LOCK:
        harden_library_sidecars(db_path)
        has_table, applied_rows = _inspect_readonly(db_path, pairs)
        if not has_table:
            raise LibraryNotInitializedError("Cannot downgrade: no schema_migrations table.")

        applied_versions = {int(r["version"]) for r in applied_rows}
        to_revert = [
            p for p in reversed(pairs) if p.version in applied_versions and p.version > target
        ]

        conn = _connect_rw(db_path)
        try:
            for pair in to_revert:
                statements = _split_sql_statements(pair.down_path.read_text(encoding="utf-8"))
                conn.execute("BEGIN EXCLUSIVE")
                try:
                    for stmt in statements:
                        conn.execute(stmt)
                    conn.execute(
                        "DELETE FROM schema_migrations WHERE version = ?",
                        (pair.version,),
                    )
                    conn.execute("COMMIT")
                except BaseException as e:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    log.error(
                        "migration downgrade failed: version=%d exc=%s",
                        pair.version,
                        type(e).__name__,
                    )
                    raise MigrationError(
                        f"Downgrade failed at version {pair.version}: {type(e).__name__}"
                    ) from e
                log.info("migration reverted: version=%d name=%s", pair.version, pair.name)
        finally:
            conn.close()
            harden_library_sidecars(db_path)

    return migration_status(db_path, migrations_dir=migrations_dir)


__all__ = [
    "DEFAULT_MIGRATIONS_DIR",
    "IncompatibleSchemaError",
    "LegacySchemaError",
    "LibraryNotInitializedError",
    "MigrationError",
    "MigrationPair",
    "discover_migrations",
    "downgrade",
    "init_library",
    "migration_status",
    "upgrade",
    "validate_library_schema",
]
