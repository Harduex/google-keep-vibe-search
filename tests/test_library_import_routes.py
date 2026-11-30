"""Every supported import entry point refreshes the live library views."""

import asyncio
import json
import threading

import pytest
from fastapi import Request

from app.core.lifespan import cancel_background_check
from app.ingest import IngestService
from app.models.imports import ImportRequest
from app.routes import imports as import_routes


def _snapshot(path, filename, title, body):
    path.mkdir()
    (path / filename).write_text(
        json.dumps(
            {
                "title": title,
                "textContent": body,
                "createdTimestampUsec": 1810000000000000,
                "userEditedTimestampUsec": 1810100000000000,
                "isTrashed": False,
                "labels": [],
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("endpoint", ["/api/imports", "/api/imports/stream"])
def test_import_entry_points_refresh_live_notes_and_search(client, tmp_path, endpoint):
    original_ids = {note["id"] for note in client.get("/api/all-notes").json()["notes"]}
    export = tmp_path / "synthetic_import"
    _snapshot(export, "orbital.json", "Orbital Blueprint", "Cobalt orbital blueprint")
    response = client.post(
        endpoint,
        json={"source_key": "keep", "importer": "keep-takeout", "path": str(export)},
    )
    assert response.status_code == 200
    if endpoint.endswith("/stream"):
        events = [json.loads(line) for line in response.iter_lines() if line]
        assert events[-1]["type"] == "done"
    else:
        assert response.json()["counts"]["added"] == 1

    notes = client.get("/api/all-notes").json()["notes"]
    imported = next(note for note in notes if note["title"] == "Orbital Blueprint")
    assert original_ids < {note["id"] for note in notes}
    results = client.post("/api/search", json={"query": "Cobalt orbital blueprint"})
    assert results.status_code == 200
    assert imported["id"] in [note["id"] for note in results.json()["results"]]


def test_conflict_resolution_refreshes_live_search(client, tmp_path):
    first = tmp_path / "first"
    replacement = tmp_path / "replacement"
    _snapshot(first, "original.json", "Original Sketch", "Amber sailboat sketch")
    _snapshot(replacement, "renamed.json", "Orbital Blueprint", "Cobalt orbital blueprint")
    assert client.post("/api/library/import", json={"path": str(first)}).status_code == 200
    original_id = next(
        note["id"]
        for note in client.get("/api/all-notes").json()["notes"]
        if note["title"] == "Original Sketch"
    )
    assert client.post("/api/library/import", json={"path": str(replacement)}).status_code == 200
    conflicts = client.get("/api/imports/conflicts").json()["conflicts"]
    assert len(conflicts) == 1
    response = client.post(
        f"/api/imports/conflicts/{conflicts[0]['id']}/resolve",
        json={"action": "resolve_match", "doc_id": original_id},
    )
    assert response.status_code == 200
    notes = client.get("/api/all-notes").json()["notes"]
    assert next(note for note in notes if note["id"] == original_id)["title"] == "Orbital Blueprint"
    results = client.post("/api/search", json={"query": "Cobalt orbital blueprint"})
    assert results.status_code == 200
    assert results.json()["results"][0]["title"] == "Orbital Blueprint"


@pytest.mark.parametrize("stream", [False, True])
def test_cancelled_import_publishes_committed_library(client, tmp_path, monkeypatch, stream):
    client.portal.call(cancel_background_check, client.app)
    original_count = client.app.state.store.count_documents()
    export = tmp_path / "cancelled_import"
    _snapshot(export, "orbital.json", "Orbital Blueprint", "Cobalt orbital blueprint")
    started = threading.Event()
    release = threading.Event()
    real_ingest = IngestService.ingest

    def blocked_ingest(self, *args, **kwargs):
        started.set()
        assert release.wait(5)
        return real_ingest(self, *args, **kwargs)

    monkeypatch.setattr(IngestService, "ingest", blocked_ingest)

    async def scenario():
        payload = ImportRequest(source_key="keep", importer="keep-takeout", path=str(export))
        request = Request({"type": "http", "app": client.app})

        async def run_request():
            if stream:
                response = await import_routes.import_documents_stream(payload, request)
                async for _ in response.body_iterator:
                    pass
            else:
                await import_routes.import_documents(payload, request)

        task = asyncio.create_task(run_request())
        try:
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert client.app.state.store.count_documents() == original_count + 1
        finally:
            release.set()
            if not task.done():
                await task

    client.portal.call(scenario)
    notes = client.get("/api/all-notes").json()["notes"]
    assert any(note["title"] == "Orbital Blueprint" for note in notes)
    results = client.post("/api/search", json={"query": "Cobalt orbital blueprint"})
    assert results.status_code == 200
    assert results.json()["results"][0]["title"] == "Orbital Blueprint"
