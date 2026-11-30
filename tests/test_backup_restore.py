"""Tests for Task 005: Online backup/restore, offline startup, and single background check."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import settings
from app.domain import Document, content_hash
from app.main import app
from app.services.session_service import SessionService
from app.store import SQLiteStore
from app.store import backup as backup_module
from app.store.backup import (
    BackupVerificationError,
    create_backup,
    restore_backup,
    verify_backup_file,
)
from tests.fixtures.stubs import StubCrossEncoder, StubEmbedder, StubLLM, stub_spacy_load


@contextmanager
def _stubbed_app_models():
    with (
        mock.patch("sentence_transformers.SentenceTransformer", StubEmbedder),
        mock.patch("app.core.lifespan.SentenceTransformer", StubEmbedder),
        mock.patch("sentence_transformers.CrossEncoder", StubCrossEncoder),
        mock.patch("app.services.verification_service.CrossEncoder", StubCrossEncoder),
        mock.patch("app.core.lifespan.LLMClient", StubLLM),
        mock.patch("spacy.load", side_effect=stub_spacy_load),
        mock.patch("spacy.cli.download"),
    ):
        yield


def _write_keep_snapshot(
    export_dir: Path, title: str, body: str, image_name: str | None = None
) -> None:
    export_dir.mkdir(parents=True, exist_ok=True)
    payload: dict = {
        "title": title,
        "textContent": body,
        "createdTimestampUsec": 1700000000000000,
        "userEditedTimestampUsec": 1700100000000000,
        "isArchived": False,
        "isPinned": False,
        "isTrashed": False,
        "labels": [{"name": "KeepTag"}],
    }
    if image_name:
        payload["attachments"] = [{"filePath": image_name, "mimetype": "image/png"}]
        Image.new("RGB", (4, 4), color="purple").save(export_dir / image_name)
    (export_dir / "note1.json").write_text(json.dumps(payload), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Online backup during concurrent writes & atomic restore with rollback
# --------------------------------------------------------------------------- #


def test_backup_refuses_existing_destination_and_preserves_sidecars(tmp_path):
    store = SQLiteStore(tmp_path / "live" / "library.sqlite3", create=True)
    destination = tmp_path / "snapshot.sqlite3"
    original = {
        destination: b"previous owner backup",
        Path(f"{destination}-wal"): b"previous owner wal",
        Path(f"{destination}-shm"): b"previous owner shm",
    }
    for path, contents in original.items():
        path.write_bytes(contents)
    try:
        with pytest.raises(FileExistsError):
            create_backup(store, destination)
        assert {path: path.read_bytes() for path in original} == original
    finally:
        store.close_all()


def test_backup_refuses_orphaned_destination_sidecar(tmp_path):
    store = SQLiteStore(tmp_path / "live" / "library.sqlite3", create=True)
    destination = tmp_path / "snapshot.sqlite3"
    sidecar = Path(f"{destination}-wal")
    sidecar.write_bytes(b"recoverable owner wal")
    try:
        with pytest.raises(FileExistsError):
            create_backup(store, destination)
        assert not destination.exists()
        assert sidecar.read_bytes() == b"recoverable owner wal"
    finally:
        store.close_all()


def test_backup_publication_preserves_destination_created_during_snapshot(tmp_path, monkeypatch):
    store = SQLiteStore(tmp_path / "live" / "library.sqlite3", create=True)
    destination = tmp_path / "snapshot.sqlite3"
    real_verify = backup_module.verify_backup_file

    def concurrent_destination(path):
        result = real_verify(path)
        destination.write_bytes(b"concurrent owner backup")
        return result

    monkeypatch.setattr(backup_module, "verify_backup_file", concurrent_destination)
    try:
        with pytest.raises(FileExistsError):
            create_backup(store, destination)
        assert destination.read_bytes() == b"concurrent owner backup"
    finally:
        store.close_all()


def test_backup_destination_connect_failure_closes_source_connection(tmp_path, monkeypatch):
    store = SQLiteStore(tmp_path / "live" / "library.sqlite3", create=True)
    real_connect = backup_module.sqlite3.connect
    connections = []

    def fail_destination_connect(*args, **kwargs):
        if connections:
            raise sqlite3.OperationalError("synthetic destination connect failure")
        connection = real_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(backup_module.sqlite3, "connect", fail_destination_connect)
    try:
        with pytest.raises(sqlite3.OperationalError):
            create_backup(store, tmp_path / "snapshot.sqlite3")
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connections[0].execute("SELECT 1")
    finally:
        for connection in connections:
            connection.close()
        store.close_all()


def test_restore_partial_hold_move_failure_recovers_live_database(tmp_path, monkeypatch):
    live_db = tmp_path / "live" / "library.sqlite3"
    store = SQLiteStore(live_db, create=True)
    store.set_preferences({"theme": "LIGHT"})
    snapshot = tmp_path / "snapshot.sqlite3"
    create_backup(store, snapshot)
    store.set_preferences({"theme": "DARK"})
    active_store = [store]
    marker = Path(f"{live_db}-journal")
    real_replace = backup_module.os.replace

    def stop():
        active_store[0].close_all()
        marker.write_bytes(b"synthetic sidecar")

    def fail_sidecar_move(src, dst):
        if Path(src) == marker:
            raise PermissionError("synthetic sidecar move failure")
        return real_replace(src, dst)

    def reopen():
        # The injected journal is not a real SQLite journal.
        marker.unlink(missing_ok=True)
        active_store[0] = SQLiteStore(live_db, create=False)

    monkeypatch.setattr(backup_module.os, "replace", fail_sidecar_move)
    try:
        with pytest.raises(PermissionError):
            restore_backup(snapshot, live_db, stop_cb=stop, reopen_cb=reopen)
        assert live_db.exists()
        assert active_store[0].get_preferences() == {"theme": "DARK"}
    finally:
        active_store[0].close_all()


def test_restore_failed_rollback_retains_previous_database(tmp_path, monkeypatch):
    live_db = tmp_path / "live" / "library.sqlite3"
    store = SQLiteStore(live_db, create=True)
    store.set_preferences({"theme": "LIGHT"})
    snapshot = tmp_path / "snapshot.sqlite3"
    create_backup(store, snapshot)
    store.set_preferences({"theme": "DARK"})
    real_replace = backup_module.os.replace

    def fail_rollback_move(src, dst):
        if Path(src).parent.name.startswith(".restore_rollback_"):
            raise PermissionError("synthetic rollback failure")
        return real_replace(src, dst)

    def fail_reopen():
        raise RuntimeError("synthetic activation failure")

    monkeypatch.setattr(backup_module.os, "replace", fail_rollback_move)
    try:
        with pytest.raises(Exception):
            restore_backup(snapshot, live_db, stop_cb=store.close_all, reopen_cb=fail_reopen)
        held = list(live_db.parent.glob(".restore_rollback_*/library.sqlite3"))
        assert len(held) == 1
        recovered = SQLiteStore(held[0], create=False)
        try:
            assert recovered.get_preferences() == {"theme": "DARK"}
        finally:
            recovered.close_all()
    finally:
        store.close_all()


def test_successful_restore_retains_previous_database_for_owner_recovery(tmp_path):
    live_db = tmp_path / "live" / "library.sqlite3"
    store = SQLiteStore(live_db, create=True)
    store.set_preferences({"theme": "LIGHT"})
    snapshot = tmp_path / "snapshot.sqlite3"
    create_backup(store, snapshot)
    store.set_preferences({"theme": "DARK"})
    active_store = [store]

    def reopen():
        active_store[0] = SQLiteStore(live_db, create=False)

    try:
        result = restore_backup(snapshot, live_db, stop_cb=store.close_all, reopen_cb=reopen)
        assert active_store[0].get_preferences() == {"theme": "LIGHT"}
        held = list(live_db.parent.glob(".restore_rollback_*/library.sqlite3"))
        assert len(held) == 1
        assert result["recovery_retained"] is True
        recovered = SQLiteStore(held[0], create=False)
        try:
            assert recovered.get_preferences() == {"theme": "DARK"}
        finally:
            recovered.close_all()
    finally:
        active_store[0].close_all()


def test_online_backup_during_concurrent_writes_passes_verification(tmp_path):
    db_path = tmp_path / "library" / "library.sqlite3"
    store = SQLiteStore(db_path, create=True)
    try:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        store.upsert_many(
            [
                Document(
                    id="doc-1",
                    source_key="keep",
                    external_id="n1.json",
                    title="Initial Note",
                    body="Concurrent backup baseline body",
                    created_at=now,
                    edited_at=now,
                    labels=[],
                    attachments=[],
                    extra={},
                    content_hash=content_hash("Initial Note", "Concurrent backup baseline body"),
                )
            ]
        )

        errors: list[BaseException] = []
        stop_writing = threading.Event()

        def writer():
            idx = 0
            try:
                while not stop_writing.is_set():
                    idx += 1
                    store.set_tags("doc-1", [f"Tag{idx % 5}"], provenance="manual")
                    store.set_preferences({"theme": "DARK" if idx % 2 else "LIGHT"})
                    time.sleep(0.002)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        try:
            time.sleep(0.01)
            backup_path = tmp_path / "backups" / "snap.sqlite3"
            meta = create_backup(store, backup_path)
        finally:
            stop_writing.set()
            t.join(timeout=5)

        assert not errors
        assert meta["integrity"] == "ok"
        assert meta["foreign_keys"] == "ok"
        assert meta["schema_version"] >= 1
        assert backup_path.exists()
        assert not (backup_path.parent / f"{backup_path.name}-wal").exists()
        assert not (backup_path.parent / f"{backup_path.name}-shm").exists()

        # Refuses overwriting active library path directly.
        with pytest.raises(ValueError, match="active"):
            create_backup(store, db_path)
    finally:
        store.close_all()


def test_restore_failure_rolls_back_and_cleans_staging(tmp_path):
    lib_dir = tmp_path / "live_lib"
    live_db = lib_dir / "library.sqlite3"
    store = SQLiteStore(live_db, create=True)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store.upsert_many(
        [
            Document(
                id="orig-1",
                source_key="keep",
                external_id="orig.json",
                title="Original Live Note",
                body="Original body before failed restore",
                created_at=now,
                edited_at=now,
                labels=[],
                attachments=[],
                extra={},
                content_hash=content_hash(
                    "Original Live Note", "Original body before failed restore"
                ),
            )
        ]
    )

    # Create a valid backup first, then test two failure modes:
    good_backup = tmp_path / "good_backup.sqlite3"
    create_backup(store, good_backup)

    # Mutate live DB AFTER backup so we can prove failed restore preserves post-backup live state.
    store.upsert_many(
        [
            Document(
                id="orig-2",
                source_key="keep",
                external_id="orig2.json",
                title="Post-Backup Live Note",
                body="Must survive failed restore",
                created_at=now,
                edited_at=now,
                labels=[],
                attachments=[],
                extra={},
                content_hash=content_hash("Post-Backup Live Note", "Must survive failed restore"),
            )
        ]
    )

    # 1. Corrupt candidate fails verification BEFORE stopping live store.
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a valid sqlite database payload")
    stop_called = False

    def should_not_stop():
        nonlocal stop_called
        stop_called = True

    with pytest.raises(BackupVerificationError):
        restore_backup(corrupt, live_db, stop_cb=should_not_stop, reopen_cb=lambda: None)
    assert stop_called is False
    assert [p.name for p in lib_dir.iterdir() if p.name.startswith(".restore_")] == []

    # 2. Legacy pre-RM-12 SQLite DB fails schema check cleanly.
    legacy = tmp_path / "legacy.sqlite3"
    lconn = sqlite3.connect(str(legacy))
    lconn.execute("CREATE TABLE notes(id TEXT PRIMARY KEY)")
    lconn.commit()
    lconn.close()
    with pytest.raises(BackupVerificationError):
        restore_backup(legacy, live_db, stop_cb=should_not_stop, reopen_cb=lambda: None)

    # 3. Simulated reopen failure during activation triggers rollback to previous live DB.
    reopen_attempts = 0
    active_store = [store]

    def stop_cb():
        active_store[0].close_all()

    def flaky_reopen():
        nonlocal reopen_attempts
        reopen_attempts += 1
        if reopen_attempts == 1:
            raise RuntimeError("simulated reopen crash during activation")
        active_store[0] = SQLiteStore(live_db, create=False)

    with pytest.raises(RuntimeError, match="simulated reopen crash"):
        restore_backup(good_backup, live_db, stop_cb=stop_cb, reopen_cb=flaky_reopen)

    # Previous live DB (including orig-2!) was restored cleanly and staging/hold dirs cleaned up.
    assert [p.name for p in lib_dir.iterdir() if p.name.startswith(".restore_")] == []
    assert active_store[0].get("orig-2") is not None
    assert verify_backup_file(live_db)["integrity"] == "ok"
    active_store[0].close_all()


# --------------------------------------------------------------------------- #
# Offline restore into fresh app + single background check + startup behavior
# --------------------------------------------------------------------------- #


def test_offline_restore_into_fresh_app_with_source_export_absent(tmp_path, monkeypatch):
    export_dir = tmp_path / "keep_export"
    _write_keep_snapshot(
        export_dir, "Restored Travel Note", "Pack passport and adapter", "trip.png"
    )

    # Phase A: Import into Library A, add tags/preferences/chat/citations, take backup.
    lib_a = tmp_path / "lib_a"
    monkeypatch.setenv("LIBRARY_DIR", str(lib_a))
    monkeypatch.setattr(settings, "library_dir", str(lib_a))
    monkeypatch.setattr(settings, "library_path", "")
    monkeypatch.setattr(settings, "google_keep_path", "")
    monkeypatch.setattr(settings, "llm_api_key", "")

    with _stubbed_app_models(), TestClient(app) as client_a:
        # Fresh empty library does NOT auto-import at boot.
        assert client_a.get("/api/all-notes").json()["notes"] == []
        assert client_a.get("/api/library/status").json()["background_check"] == "idle"

        imp = client_a.post("/api/library/import", json={"path": str(export_dir)})
        assert imp.status_code == 200
        assert imp.json()["document_count"] == 1

        notes = client_a.get("/api/all-notes").json()["notes"]
        doc_id = notes[0]["id"]
        att_id = notes[0]["attachments"][0]["filePath"]

        # Mutate tags, preference, and commit a cited chat session.
        assert client_a.patch("/api/preferences", json={"theme": "DARK"}).status_code == 200
        assert (
            client_a.post(
                "/api/notes/tag", json={"note_ids": [doc_id], "tag_name": "Travel"}
            ).status_code
            == 200
        )

        ss: SessionService = client_a.app.state.session_service
        sess = ss.create_session("Offline Citation Chat")
        ss.commit_assistant_turn(
            sess.id,
            user_content="Where is adapter?",
            assistant_content="Check [Note #1].",
            citations=[{"note_number": 1, "note_id": doc_id, "note_title": "Restored Travel Note"}],
            context_notes=[
                {
                    "id": doc_id,
                    "title": "Restored Travel Note",
                    "content": "Pack passport and adapter",
                }
            ],
        )

        backup_dest = tmp_path / "exports" / "portable.sqlite3"
        bresp = client_a.post("/api/library/backup", json={"destination_path": str(backup_dest)})
        assert bresp.status_code == 200
        assert bresp.json()["integrity"] == "ok"

    # Delete original export directory completely BEFORE restoring into Library B.
    for p in list(export_dir.iterdir()):
        p.unlink()
    export_dir.rmdir()
    assert not export_dir.exists()

    # Phase B: Start fresh installation on empty Library B, zero API key, absent Keep export.
    lib_b = tmp_path / "lib_b"
    monkeypatch.setenv("LIBRARY_DIR", str(lib_b))
    monkeypatch.setattr(settings, "library_dir", str(lib_b))
    monkeypatch.setattr(settings, "google_keep_path", "")
    monkeypatch.setattr(settings, "llm_api_key", "")

    with _stubbed_app_models(), TestClient(app) as client_b:
        assert client_b.get("/api/ready").json() == {"ready": True}
        assert client_b.get("/api/all-notes").json()["notes"] == []

        # Restore backup via HTTP route.
        rresp = client_b.post("/api/library/restore", json={"backup_path": str(backup_dest)})
        assert rresp.status_code == 200
        assert rresp.json()["restored"] is True

        # Everything works with export absent and empty LLM_API_KEY:
        assert client_b.get("/api/preferences").json() == {"theme": "DARK"}
        restored_notes = client_b.get("/api/all-notes").json()["notes"]
        assert len(restored_notes) == 1
        assert "Travel" in restored_notes[0]["tags"]

        img_resp = client_b.get(f"/api/attachments/{att_id}")
        assert img_resp.status_code == 200
        assert len(img_resp.content) > 0

        search_resp = client_b.post("/api/search", json={"query": "passport"})
        assert search_resp.status_code == 200
        assert len(search_resp.json()["results"]) == 1

        chat_loaded = client_b.get(f"/api/chat/sessions/{sess.id}").json()
        assert chat_loaded["messages"][-1]["citations"][0]["doc_id"] == doc_id
        assert chat_loaded["messages"][-1]["citations"][0]["source_status"] == "current"


def test_subsequent_startup_checks_source_once_and_survives_offline_folder(tmp_path, monkeypatch):
    export_dir = tmp_path / "keep_src"
    _write_keep_snapshot(export_dir, "Launch Note One", "First launch body")

    lib_dir = tmp_path / "lib"
    monkeypatch.setenv("LIBRARY_DIR", str(lib_dir))
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "google_keep_path", str(export_dir))

    # Every launch schedules one configured-source scan, including an empty library.
    with _stubbed_app_models(), TestClient(app) as c1:
        status = c1.get("/api/library/status").json()
        assert status["checks_scheduled"] == 1
        deadline = time.monotonic() + 5.0
        while status["background_check"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            status = c1.get("/api/library/status").json()
        assert status["background_check"] == "completed"
        assert c1.get("/api/stats").json()["total_notes"] == 1
        assert c1.get("/api/library/status").json()["checks_scheduled"] == 1

    # Edit one note and add another before the next startup scan.
    _write_keep_snapshot(export_dir, "Launch Note One", "Edited first launch body")
    (export_dir / "note2.json").write_text(
        json.dumps(
            {
                "title": "Launch Note Two",
                "textContent": "Picked up by single background startup check",
                "createdTimestampUsec": 1700200000000000,
                "userEditedTimestampUsec": 1700300000000000,
                "isArchived": False,
                "isPinned": False,
                "isTrashed": False,
            }
        ),
        encoding="utf-8",
    )

    # Launch 2: Populated library opens ready immediately and schedules ONE background check.
    with _stubbed_app_models(), TestClient(app) as c2:
        assert c2.get("/api/ready").json() == {"ready": True}
        deadline = time.monotonic() + 5.0
        status = c2.get("/api/library/status").json()
        while status["background_check"] in ("idle", "running") and time.monotonic() < deadline:
            time.sleep(0.05)
            status = c2.get("/api/library/status").json()
        assert status["checks_scheduled"] == 1
        assert status["background_check"] == "completed"
        assert status["latest_import"]["updated"] == 1
        assert len(c2.get("/api/all-notes").json()["notes"]) == 2

    # Launch 3: Configured folder missing/offline -> ready immediately, unavailable status, data intact.
    monkeypatch.setattr(settings, "google_keep_path", str(tmp_path / "offline_missing_dir"))
    with _stubbed_app_models(), TestClient(app) as c3:
        assert c3.get("/api/ready").json() == {"ready": True}
        status3 = c3.get("/api/library/status").json()
        assert status3["background_check"] == "unavailable"
        assert status3["source_available"] is False
        assert len(c3.get("/api/all-notes").json()["notes"]) == 2

    # Clearing configuration never falls back to a remembered import path.
    monkeypatch.setattr(settings, "google_keep_path", "")
    with _stubbed_app_models(), TestClient(app) as c4:
        status4 = c4.get("/api/library/status").json()
        assert status4["checks_scheduled"] == 0
        assert status4["source_configured"] is False
        assert status4["document_count"] == 2
