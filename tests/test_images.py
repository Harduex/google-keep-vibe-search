"""Attachment and pin HTTP contracts against disposable synthetic libraries."""

import hashlib
import json
import shutil
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain import Attachment, Document, content_hash
from app.routes import images, notes, stats
from app.services.note_service import NoteService
from app.store import SQLiteStore


@pytest.fixture
def library_client(tmp_path):
    source = tmp_path / "export"
    source.mkdir()
    (source / "note.json").write_text(
        json.dumps(
            {
                "title": "Generated picture",
                "textContent": "Invented HTTP fixture",
                "createdTimestampUsec": 1700000000000001,
                "isPinned": False,
                "attachments": [{"filePath": "picture.bin", "mimetype": "image/png"}],
            }
        ),
        encoding="utf-8",
    )
    payload = b"generated-image-payload" * 10000
    (source / "picture.bin").write_bytes(payload)
    store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
    try:
        digest = hashlib.sha256(payload).hexdigest()
        document = Document(
            id="keep:synthetic-http",
            source_key="keep",
            external_id="note.json",
            title="Generated picture",
            body="Invented HTTP fixture",
            content_hash=content_hash("Generated picture", "Invented HTTP fixture"),
            extra={"isPinned": False},
            attachments=[
                Attachment(
                    path="picture.bin",
                    id="a" * 64,
                    original_name="picture.bin",
                    digest=digest,
                    byte_size=len(payload),
                    mime="image/png",
                )
            ],
        )
        with store.transaction():
            store.upsert_many([document])
            store._conn().execute(
                "INSERT INTO attachment_payloads(digest,byte_size,content,created_at) "
                "VALUES (?,?,?,?)",
                (digest, len(payload), payload, "2026-01-01"),
            )
            store.replace_attachments(document)
        service = NoteService(store=store)
        service.load_notes()
        app = FastAPI()
        app.state.store = store
        app.state.note_service = service
        app.state.search_service = SimpleNamespace(image_processor=None, image_note_map={})
        app.include_router(images.router)
        app.include_router(notes.router)
        app.include_router(stats.router)
        with TestClient(app) as client:
            yield client, store, document, source, payload
    finally:
        store.close_all()


@pytest.mark.parametrize("route", ["attachments", "image"])
def test_attachment_http_survives_export_removal(library_client, route):
    client, _, document, source, payload = library_client
    attachment_id = document.attachments[0].id
    shutil.rmtree(source)
    response = client.get(f"/api/{route}/{attachment_id}")
    assert response.status_code == 200
    assert response.content == payload
    assert response.headers["content-type"] == "image/png"
    assert int(response.headers["content-length"]) == len(payload)
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("route", ["attachments", "image"])
def test_unknown_attachment_never_reads_source_file(library_client, route):
    client, _, _, _, _ = library_client
    response = client.get(f"/api/{route}/picture.bin")
    assert response.status_code in (400, 404)
    assert b"generated-image-payload" not in response.content


def test_imported_pin_is_read_only_even_with_a_stored_override(library_client):
    client, store, document, _, _ = library_client
    with store.transaction():
        store._conn().execute(
            "INSERT INTO document_user_state(doc_id,pinned_override,updated_at) VALUES (?,1,?)",
            (document.id, "2026-01-01T00:00:00Z"),
        )
    response = client.patch(f"/api/notes/{document.id}/pin", json={"pinned": True})
    assert response.status_code == 404
    assert client.get("/api/all-notes").json()["notes"][0]["pinned"] is False
    assert client.get("/api/stats").json()["pinned_notes"] == 0
