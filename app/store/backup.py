"""Online SQLite backup and verified atomic offline restore (RM-12 L2 / P5)."""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import uuid
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .migrations import MigrationError, validate_library_schema
from .privacy import harden_private_dir, harden_private_file, private_temp_dir

log = logging.getLogger(__name__)


class BackupError(RuntimeError):
    """Base error for library backup and restore operations."""


class BackupVerificationError(BackupError):
    """Raised when a backup or candidate database fails schema, integrity, or FK checks."""


def _ro_uri(path: Path) -> str:
    posix = path.resolve().as_posix()
    prefix = "/" if not posix.startswith("/") else ""
    return f"file:{prefix}{quote(posix, safe='/:')}?mode=ro"


def verify_backup_file(path: str | Path) -> dict[str, Any]:
    """Verify schema version, SQLite integrity_check, and foreign_key_check read-only."""
    candidate = Path(path)
    if not candidate.exists():
        raise FileNotFoundError("Backup file does not exist")
    if not candidate.is_file():
        raise BackupVerificationError("Backup path must be a regular file")

    try:
        version = validate_library_schema(candidate)
    except MigrationError as exc:
        raise BackupVerificationError(f"Invalid library schema: {type(exc).__name__}") from exc

    try:
        conn = sqlite3.connect(_ro_uri(candidate), uri=True, isolation_level=None)
    except sqlite3.DatabaseError as exc:
        raise BackupVerificationError(f"Unreadable SQLite backup: {type(exc).__name__}") from exc

    try:
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA foreign_keys=ON")
        integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
        if not integrity_rows or any(str(r[0]).lower() != "ok" for r in integrity_rows):
            raise BackupVerificationError("Backup failed SQLite integrity_check")
        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_rows:
            raise BackupVerificationError(
                f"Backup failed SQLite foreign_key_check ({len(fk_rows)} violation(s))"
            )
    except sqlite3.DatabaseError as exc:
        raise BackupVerificationError(f"Backup verification failed: {type(exc).__name__}") from exc
    finally:
        conn.close()

    return {
        "schema_version": version,
        "integrity": "ok",
        "foreign_keys": "ok",
        "byte_size": int(candidate.stat().st_size),
    }


def _remove_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            try:
                sidecar.unlink()
            except OSError:
                pass


def create_backup(store, destination_path: str | Path) -> dict[str, Any]:
    """Create a self-contained verified SQLite backup via online backup API."""
    dest = Path(destination_path)
    if dest.resolve() == store.path.resolve():
        raise ValueError("Backup destination cannot overwrite the active library database")
    for suffix in ("", "-wal", "-shm", "-journal"):
        existing = Path(f"{dest}{suffix}")
        if existing.exists() or existing.is_symlink():
            raise FileExistsError("Backup destination must be new and have no sidecars")

    dest_dir = harden_private_dir(dest.parent)
    tmp_path = dest_dir / f".backup_tmp_{uuid.uuid4().hex}.sqlite3"

    try:
        with ExitStack() as connections:
            src_conn = connections.enter_context(
                closing(
                    sqlite3.connect(
                        str(store.path),
                        check_same_thread=False,
                        isolation_level=None,
                        timeout=5.0,
                    )
                )
            )
            dst_conn = connections.enter_context(
                closing(sqlite3.connect(str(tmp_path), isolation_level=None, timeout=5.0))
            )
            src_conn.execute("PRAGMA busy_timeout=5000")
            src_conn.execute("PRAGMA temp_store=MEMORY")
            dst_conn.execute("PRAGMA journal_mode=DELETE")
            dst_conn.execute("PRAGMA synchronous=FULL")
            dst_conn.execute("PRAGMA temp_store=MEMORY")
            src_conn.backup(dst_conn, pages=64, sleep=0.01)

        _remove_sidecars(tmp_path)
        harden_private_file(tmp_path)
        meta = verify_backup_file(tmp_path)
        for suffix in ("-wal", "-shm", "-journal"):
            existing = Path(f"{dest}{suffix}")
            if existing.exists() or existing.is_symlink():
                raise FileExistsError("Backup destination must have no sidecars")
        os.link(tmp_path, dest)
        tmp_path.unlink()
        log.info("backup created: bytes=%d schema=%d", meta["byte_size"], meta["schema_version"])
        return {**meta, "destination_path": str(dest)}
    finally:
        _remove_sidecars(tmp_path)
        tmp_path.unlink(missing_ok=True)


def _copy_file_chunked(src: Path, dst: Path) -> None:
    with src.open("rb") as reader, dst.open("wb") as writer:
        while True:
            block = reader.read(65536)
            if not block:
                break
            writer.write(block)
        writer.flush()
        os.fsync(writer.fileno())


def restore_backup(
    backup_path: str | Path,
    target_library_path: str | Path,
    *,
    stop_cb: Callable[[], None],
    reopen_cb: Callable[[], Any],
) -> dict[str, Any]:
    """Validate backup in private staging, atomically swap active library, and reopen.

    If activation fails, restore all moved files before reopening. Retain any
    previous library in a private recovery directory until the owner removes it.
    """
    src = Path(backup_path)
    if not src.exists():
        raise FileNotFoundError("Backup file does not exist")
    if not src.is_file():
        raise BackupVerificationError("Backup path must be a regular file")

    target = Path(target_library_path)
    target_dir = harden_private_dir(target.parent)
    staging = private_temp_dir(target_dir, prefix=".restore_staging_")
    hold: Path | None = None

    try:
        staged_candidate = staging / "candidate.sqlite3"
        _copy_file_chunked(src, staged_candidate)
        harden_private_file(staged_candidate)
        meta = verify_backup_file(staged_candidate)

        hold = private_temp_dir(target_dir, prefix=".restore_rollback_")
        moved_to_hold: list[tuple[Path, Path]] = []
        activated = False
        try:
            stop_cb()
            for suffix in ("", "-wal", "-shm", "-journal"):
                live_file = Path(f"{target}{suffix}")
                if live_file.exists():
                    held_file = hold / live_file.name
                    os.replace(live_file, held_file)
                    moved_to_hold.append((held_file, live_file))

            os.replace(staged_candidate, target)
            activated = True
            harden_private_file(target)
            reopen_cb()
        except BaseException as activation_err:
            rollback_errors: list[BaseException] = []
            if activated:
                try:
                    stop_cb()
                    _remove_sidecars(target)
                    target.unlink(missing_ok=True)
                except BaseException as rollback_err:
                    rollback_errors.append(rollback_err)
            for held_file, live_file in moved_to_hold:
                try:
                    if held_file.exists():
                        os.replace(held_file, live_file)
                        harden_private_file(live_file)
                except BaseException as rollback_err:
                    rollback_errors.append(rollback_err)
            if rollback_errors:
                log.warning("restore rollback incomplete: errors=%d", len(rollback_errors))
                raise BackupError(
                    "Restore failed; previous library retained for recovery"
                ) from activation_err
            try:
                reopen_cb()
            except Exception as rollback_err:
                log.warning("restore rollback reopen failed: exc=%s", type(rollback_err).__name__)
            raise

        log.info("library restored: bytes=%d schema=%d", meta["byte_size"], meta["schema_version"])
        return {**meta, "restored": True, "recovery_retained": bool(moved_to_hold)}
    finally:
        if staging.resolve().parent == target_dir.resolve():
            shutil.rmtree(staging, ignore_errors=True)
        if hold is not None:
            try:
                hold.rmdir()
            except OSError:
                pass
