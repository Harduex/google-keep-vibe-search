"""Closeout acceptance uses invented exports and disposable SQLite libraries only."""

import json
import os

import pytest

from app.ingest import IngestService
from app.store import SQLiteStore
from app.store.backup import create_backup, restore_backup
from tests.test_replacement_import import note, snapshot


def test_unchanged_restart_skips_staging_matching_and_import_writes(tmp_path, monkeypatch):
    folder = snapshot(tmp_path, "source", {"a.json": note(attachments=[dict(filePath="p.bin")])})
    (folder / "p.bin").write_bytes(b"invented image bytes")
    db = tmp_path / "library" / "library.sqlite3"
    store = SQLiteStore(db, create=True)
    original = IngestService(store, None, None).ingest("keep", "keep-takeout", folder)
    store.close_all()
    store = SQLiteStore(db)
    try:

        def unexpected(*args, **kwargs):
            pytest.fail("unchanged source entered expensive import processing")

        monkeypatch.setattr(IngestService, "_stage_attachments", unexpected)
        monkeypatch.setattr("app.ingest.match_replacement", unexpected)
        service = IngestService(store, None, None)
        again = service.ingest("keep", "keep-takeout", folder, skip_unchanged=True)
        assert again.unchanged == [original.added[0].id]
        assert len(store.list_imports()) == 1
    finally:
        store.close_all()


def test_same_size_and_mtime_content_and_image_edits_are_imported(tmp_path):
    folder = snapshot(
        tmp_path, "source", {"a.json": note("first", attachments=[dict(filePath="p.bin")])}
    )
    image = folder / "p.bin"
    image.write_bytes(b"first")
    store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
    try:
        service = IngestService(store, None, None)
        original = service.ingest("keep", "keep-takeout", folder).added[0]
        source = folder / "a.json"
        stamp = source.stat()
        payload = json.loads(source.read_text())
        payload["textContent"] = "other"
        source.write_text(json.dumps(payload))
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        change = service.ingest("keep", "keep-takeout", folder, skip_unchanged=True)
        assert [doc.id for doc in change.updated] == [original.id]
        stamp = image.stat()
        image.write_bytes(b"other")
        os.utime(image, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        change = service.ingest("keep", "keep-takeout", folder, skip_unchanged=True)
        assert [doc.id for doc in change.attachments_updated] == [original.id]
        assert store.get_attachment_bytes(store.get(original.id).attachments[0].id) == b"other"
    finally:
        store.close_all()


def test_failed_import_is_retried_with_unchanged_source(tmp_path, monkeypatch):
    folder = snapshot(tmp_path, "source", {"a.json": note()})
    store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
    try:
        service = IngestService(store, None, None)
        real_embed = service._embed_new_hashes

        def fail(*args, **kwargs):
            raise RuntimeError("synthetic inference failure")

        monkeypatch.setattr(service, "_embed_new_hashes", fail)
        with pytest.raises(RuntimeError, match="synthetic inference failure"):
            service.ingest("keep", "keep-takeout", folder, skip_unchanged=True)
        assert store.get_import_fingerprint("keep", "keep-takeout") is None
        monkeypatch.setattr(service, "_embed_new_hashes", real_embed)
        service.ingest("keep", "keep-takeout", folder, skip_unchanged=True)
        assert len(store.list_imports()) == 2
        assert store.get_import_fingerprint("keep", "keep-takeout") is not None
    finally:
        store.close_all()


def test_missing_and_unavailable_export_preserves_library_and_backup(tmp_path):
    folder = snapshot(tmp_path, "source", {"a.json": note()})
    db = tmp_path / "library" / "library.sqlite3"
    store = SQLiteStore(db, create=True)
    try:
        service = IngestService(store, None, None)
        original = service.ingest("keep", "keep-takeout", folder).added[0]
        store.set_tags(original.id, ["Invented tag"])
        (folder / "a.json").unlink()
        change = service.ingest("keep", "keep-takeout", folder, skip_unchanged=True)
        assert change.removed == []
        assert store.get(original.id).deleted_at is None
        folder.rmdir()
        with pytest.raises(FileNotFoundError):
            service.ingest("keep", "keep-takeout", folder, skip_unchanged=True)
        backup = tmp_path / "backups" / "invented.sqlite3"
        create_backup(store, backup)
    finally:
        store.close_all()
    restored_path = tmp_path / "restored" / "library.sqlite3"
    restore_backup(backup, restored_path, stop_cb=lambda: None, reopen_cb=lambda: None)
    restored = SQLiteStore(restored_path)
    try:
        assert restored.get(original.id).body == "Invented body"
        assert restored.get_tags(original.id) == ["Invented tag"]
    finally:
        restored.close_all()
