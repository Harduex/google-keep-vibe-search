"""Library workers must finish before lifecycle locks and stores are released."""

import asyncio
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from app.core import lifespan as lifecycle
from tests.fixtures.stubs import StubEmbedder


def test_cancel_startup_check_waits_for_ingest_before_releasing_lock(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    published = threading.Event()

    class BlockingIngest:
        def __init__(self, store, vectors, embedder):
            pass

        def ingest(self, **kwargs):
            started.set()
            try:
                assert release.wait(5)
                return SimpleNamespace(
                    added=["synthetic"],
                    updated=[],
                    removed=[],
                    metadata_updated=[],
                    attachments_updated=[],
                    restored=[],
                )
            finally:
                finished.set()

    monkeypatch.setattr(lifecycle, "IngestService", BlockingIngest)
    monkeypatch.setattr(lifecycle, "reload_live_library_indexes", lambda app: published.set())

    async def scenario():
        app = FastAPI()
        app.state.store = object()
        app.state.vectors = object()
        app.state.embedder = object()
        app.state.library_status = {}
        app.state._library_lock = asyncio.Lock()
        app.state._bg_check_task = asyncio.create_task(
            lifecycle._run_startup_check(app, "synthetic-export", "keep")
        )
        cancel = None
        try:
            assert await asyncio.to_thread(started.wait, 5)
            cancel = asyncio.create_task(lifecycle.cancel_background_check(app))
            await asyncio.sleep(0.03)
            assert not cancel.done()
            assert app.state._library_lock.locked()
            release.set()
            await asyncio.wait_for(cancel, 5)
            assert finished.is_set()
            assert published.is_set()
            assert app.state.library_status["background_check"] == "completed"
            assert not app.state._library_lock.locked()
        finally:
            release.set()
            if cancel is not None:
                await cancel
            await asyncio.to_thread(finished.wait, 5)

    asyncio.run(scenario())


def test_lifespan_body_failure_closes_library(monkeypatch):
    app = FastAPI()

    def bind_without_models(app, store, embedder):
        app.state.store = store
        app.state.note_service = SimpleNamespace(notes=[])
        app.state.ready = True

    monkeypatch.setattr(lifecycle, "SentenceTransformer", StubEmbedder)
    monkeypatch.setattr(lifecycle, "_bind_library_services", bind_without_models)
    monkeypatch.setattr(lifecycle.settings, "google_keep_path", "")

    async def scenario():
        with pytest.raises(RuntimeError, match="synthetic lifespan failure"):
            async with lifecycle.lifespan(app):
                raise RuntimeError("synthetic lifespan failure")
        with pytest.raises(RuntimeError, match="closed"):
            app.state.store.count_documents()

    asyncio.run(scenario())
