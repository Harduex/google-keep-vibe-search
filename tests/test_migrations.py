"""Tests for RM-12 P1: library lifecycle, OS privacy hardening, and versioned SQL migrations.

All tests run against disposable directories only. Never touches the real library or cache.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app.core.config import Settings
from app.store.migrations import (
    IncompatibleSchemaError,
    LegacySchemaError,
    LibraryNotInitializedError,
    MigrationError,
    downgrade,
    init_library,
    migration_status,
    upgrade,
)
from app.store.privacy import harden_private_dir, harden_private_file, validate_containment
from app.store.sqlite import SQLiteStore


class TestBootstrapConfig:
    def test_google_keep_path_is_optional_and_offline_safe(self, tmp_path: Path):
        # Empty path is valid (fresh install / offline library).
        s_empty = Settings(google_keep_path="", library_dir=str(tmp_path / "lib1"))
        assert s_empty.google_keep_path == ""
        assert s_empty.resolved_library_path == str(tmp_path / "lib1" / "library.sqlite3")

        # Non-existent path is also allowed so offline startups succeed.
        missing = tmp_path / "offline_export"
        s_missing = Settings(google_keep_path=str(missing), library_dir=str(tmp_path / "lib2"))
        assert s_missing.google_keep_path == str(missing)

    def test_explicit_library_path_overrides_library_dir(self, tmp_path: Path):
        explicit = tmp_path / "custom" / "my.sqlite3"
        s = Settings(
            google_keep_path="",
            library_dir=str(tmp_path / "ignored"),
            library_path=str(explicit),
        )
        assert s.resolved_library_path == str(explicit)
        assert s.resolved_library_dir == str(explicit.parent)

    def test_credential_bearing_llm_url_rejected(self, tmp_path: Path):
        with pytest.raises(ValueError, match="credentials"):
            Settings(
                google_keep_path="",
                library_dir=str(tmp_path / "lib"),
                llm_api_base_url="http://user:SENTINEL_PASS@127.0.0.1:1234/v1",
            )


class TestPrivacyHelpers:
    def test_owner_only_permissions_applied_to_dir_and_file(self, tmp_path: Path):
        priv_dir = tmp_path / "private_lib"
        harden_private_dir(priv_dir)
        assert priv_dir.is_dir()

        db_file = priv_dir / "library.sqlite3"
        db_file.write_bytes(b"")
        harden_private_file(db_file)

        if os.name == "nt":
            out = subprocess.check_output(
                ["icacls", str(priv_dir)],
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            # Inherited broad principals must not have grants after hardening.
            assert "BUILTIN\\Users" not in out
            assert "Everyone" not in out
        else:
            assert stat.S_IMODE(priv_dir.stat().st_mode) == 0o700
            assert stat.S_IMODE(db_file.stat().st_mode) == 0o600

    def test_validate_containment_blocks_escape(self, tmp_path: Path):
        root = tmp_path / "export"
        root.mkdir()
        inside = root / "img.png"
        inside.write_bytes(b"png")
        outside = tmp_path / "secret.png"
        outside.write_bytes(b"secret")

        assert validate_containment(root, "img.png") == inside.resolve()
        with pytest.raises(ValueError):
            validate_containment(root, "../secret.png")


class TestMigrationLifecycle:
    def test_init_status_down_up_round_trip(self, tmp_path: Path):
        db = tmp_path / "lib" / "library.sqlite3"
        init_library(db)

        st = migration_status(db)
        assert st["current_version"] == 1
        assert st["latest_version"] == 1
        assert st["pending"] == []
        assert [m["version"] for m in st["applied"]] == [1]

        # All core D1-D6 tables exist.
        conn = sqlite3.connect(db)
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        finally:
            conn.close()
        for required in (
            "schema_migrations",
            "sources",
            "documents",
            "document_observations",
            "document_user_state",
            "imports",
            "import_conflicts",
            "attachment_payloads",
            "document_attachments",
            "tags",
            "doc_tags",
            "doc_tag_suppressions",
            "tag_undo_snapshots",
            "categorization_runs",
            "categorization_clusters",
            "tag_proposals",
            "proposal_decisions",
            "chat_sessions",
            "chat_messages",
            "chat_session_context",
            "message_citations",
            "embedding_profiles",
            "vectors",
            "vector_refs",
            "document_chunks",
            "entity_canonicals",
            "entity_aliases",
            "entity_mentions",
            "index_state",
            "library_meta",
            "user_preferences",
        ):
            assert required in tables, f"missing table {required}"

        # Explicit downgrade to 0 drops all application tables cleanly.
        downgrade(db, target_version=0)
        st_down = migration_status(db)
        assert st_down["current_version"] == 0
        assert st_down["applied"] == []
        assert st_down["pending"] == [1]

        conn = sqlite3.connect(db)
        try:
            remaining = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
        finally:
            conn.close()
        assert remaining == {"schema_migrations"}

        # Re-upgrade back to latest succeeds cleanly and store opens.
        upgrade(db)
        st_up = migration_status(db)
        assert st_up["current_version"] == 1

        store = SQLiteStore(db)
        try:
            assert store.schema_version() == 1
        finally:
            store.close_all()

    def test_failed_migration_rolls_back_atomically(self, tmp_path: Path):
        db = tmp_path / "lib" / "library.sqlite3"
        mig_dir = tmp_path / "migs"
        mig_dir.mkdir()
        (mig_dir / "0001_init.up.sql").write_text(
            "CREATE TABLE t1 (id INTEGER PRIMARY KEY);", encoding="utf-8"
        )
        (mig_dir / "0001_init.down.sql").write_text("DROP TABLE IF EXISTS t1;", encoding="utf-8")
        init_library(db, migrations_dir=mig_dir)

        # Add a broken version 2 that creates a table and then fails.
        (mig_dir / "0002_broken.up.sql").write_text(
            "CREATE TABLE t2 (id INTEGER PRIMARY KEY);\nINSERT INTO nonexistent_table VALUES (1);",
            encoding="utf-8",
        )
        (mig_dir / "0002_broken.down.sql").write_text("DROP TABLE IF EXISTS t2;", encoding="utf-8")

        with pytest.raises(MigrationError):
            upgrade(db, migrations_dir=mig_dir)

        # Version stayed 1 and partial table t2 was rolled back.
        st = migration_status(db, migrations_dir=mig_dir)
        assert st["current_version"] == 1
        conn = sqlite3.connect(db)
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
        assert "t1" in tables
        assert "t2" not in tables
        assert integrity == "ok"

    def test_opening_missing_legacy_or_newer_schema_rejected_without_mutation(self, tmp_path: Path):
        # 1. Missing library rejected without creating file or parent dir.
        missing = tmp_path / "never_created" / "library.sqlite3"
        with pytest.raises(LibraryNotInitializedError):
            SQLiteStore(missing)
        assert not missing.exists()
        assert not missing.parent.exists()

        # 2. Legacy pre-RM-12 DB (documents table without schema_migrations) rejected untouched.
        legacy = tmp_path / "legacy.db"
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE documents (id TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE index_state (name TEXT PRIMARY KEY, schema_version INTEGER)")
        conn.execute("INSERT INTO index_state VALUES ('__schema__', 1)")
        conn.commit()
        conn.close()
        before_bytes = legacy.read_bytes()

        with pytest.raises(LegacySchemaError):
            SQLiteStore(legacy)
        assert legacy.read_bytes() == before_bytes

        # Also init_library must refuse to overwrite a legacy DB.
        with pytest.raises(LegacySchemaError):
            init_library(legacy)
        assert legacy.read_bytes() == before_bytes

        # 3. Unknown / newer schema version rejected untouched.
        newer = tmp_path / "newer" / "library.sqlite3"
        init_library(newer)
        conn = sqlite3.connect(newer)
        conn.execute(
            "INSERT INTO schema_migrations(version, name, checksum, applied_at) "
            "VALUES (999, 'future', 'deadbeef', '2026-11-28T00:00:00Z')"
        )
        conn.commit()
        conn.close()
        before_newer = newer.read_bytes()

        with pytest.raises(IncompatibleSchemaError):
            SQLiteStore(newer)
        assert newer.read_bytes() == before_newer


class TestSQLitePragmasAndConnectionTracking:
    def test_pragmas_and_close_all_across_threads(self, tmp_path: Path):
        db = tmp_path / "lib" / "library.sqlite3"
        init_library(db)
        store = SQLiteStore(db)
        try:
            conn = store._conn()
            assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            assert int(conn.execute("PRAGMA synchronous").fetchone()[0]) == 2  # FULL
            assert int(conn.execute("PRAGMA temp_store").fetchone()[0]) == 2  # MEMORY

            # Open connections on worker threads too.
            seen = []

            def worker():
                seen.append(store.schema_version())

            threads = [threading.Thread(target=worker) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            assert seen == [1, 1, 1]
        finally:
            store.close_all()

        # On Windows, renaming the DB file proves every thread handle was released.
        moved = db.with_name("renamed.sqlite3")
        db.rename(moved)
        assert moved.exists()


class TestMigrateCLI:
    def test_cli_init_status_downgrade_upgrade(self, tmp_path: Path):
        db = tmp_path / "cli_lib" / "library.sqlite3"
        py = sys.executable

        r_init = subprocess.run(
            [py, "-m", "app.store.migrate", "init", "--path", str(db)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_init.returncode == 0, r_init.stderr

        r_status = subprocess.run(
            [py, "-m", "app.store.migrate", "status", "--path", str(db)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_status.returncode == 0, r_status.stderr
        assert "1" in r_status.stdout

        r_down = subprocess.run(
            [py, "-m", "app.store.migrate", "downgrade", "--to", "0", "--path", str(db)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_down.returncode == 0, r_down.stderr

        r_up = subprocess.run(
            [py, "-m", "app.store.migrate", "upgrade", "--path", str(db)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_up.returncode == 0, r_up.stderr


def test_readonly_inspection_reads_uncheckpointed_wal_state(tmp_path: Path):
    import sqlite3

    from app.store.migrations import validate_library_schema

    db = tmp_path / "wal_lib" / "library.sqlite3"
    db.parent.mkdir(parents=True)
    # Create an empty DB file first, then commit a legacy table into -wal without checkpointing.
    seed = sqlite3.connect(str(db))
    seed.execute("CREATE TABLE _placeholder(x INT)")
    seed.commit()
    seed.execute("DROP TABLE _placeholder")
    seed.commit()
    seed.execute("PRAGMA journal_mode=WAL")
    seed.execute("PRAGMA wal_autocheckpoint=0")
    seed.close()

    writer = sqlite3.connect(str(db))
    try:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE notes (id TEXT PRIMARY KEY)")
        writer.commit()
        assert db.with_name(f"{db.name}-wal").stat().st_size > 0
        with pytest.raises(LegacySchemaError):
            validate_library_schema(db)
    finally:
        writer.close()
