"""Committed imports publish complete replacement indexes to concurrent readers."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi import FastAPI

from app.core import lifespan as lifecycle
from app.core.config import settings
from app.domain import Document, content_hash
from app.search import VibeSearch
from app.services.note_service import NoteService
from app.services.search_service import SearchService
from app.store import SQLiteStore, SQLiteVectorStore
from tests.fixtures.stubs import StubEmbedder


def test_reload_keeps_previous_search_generation_available_during_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "enable_image_search", False)
    monkeypatch.setattr(settings, "search_threshold", -1.0)
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    model = StubEmbedder()
    vectors = SQLiteVectorStore(
        store, purpose="note", model_id="synthetic", preprocessing_version="note_v1", dimension=384
    )
    original = Document(
        id="synthetic-old",
        source_key="keep",
        external_id="old.json",
        title="Gardening",
        body="Plant seeds",
        content_hash=content_hash("Gardening", "Plant seeds"),
    )
    added = Document(
        id="synthetic-added",
        source_key="keep",
        external_id="added.json",
        title="Gardening tools",
        body="Water plants",
        content_hash=content_hash("Gardening tools", "Water plants"),
    )
    store.upsert_many([original])
    engine = VibeSearch.from_model(model, vector_store=vectors, sqlite_store=store)
    engine.build([original])
    app = FastAPI()
    app.state.store = store
    app.state.note_service = NoteService(store=store)
    app.state.search_service = SearchService(engine)
    app.state.chat_service = SimpleNamespace(retrieval=SimpleNamespace(entity_service=None))
    monkeypatch.setattr(
        lifecycle,
        "EntityService",
        lambda **kwargs: SimpleNamespace(get_entity_signal=lambda query: []),
    )
    store.upsert_many([added])

    rebuilding = threading.Event()
    release = threading.Event()
    real_get = vectors.get

    def paused_get(digests):
        rebuilding.set()
        assert release.wait(5)
        return real_get(digests)

    monkeypatch.setattr(vectors, "get", paused_get)
    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            rebuild = workers.submit(lifecycle.reload_live_library_indexes, app)
            try:
                assert rebuilding.wait(5)
                results = app.state.search_service.engine.search("Gardening", max_results=10)
                assert [note["id"] for note in results] == ["synthetic-old"]
            finally:
                release.set()
                rebuild.result(timeout=5)
        assert app.state.search_service.engine is not engine
        assert len(app.state.search_service.engine.notes) == 2
    finally:
        release.set()
        store.close_all()


def test_reload_passes_expected_generation_to_entity_service_and_skips_stale_publish(
    tmp_path, monkeypatch
):
    from app.services.entity_service import EntityService

    monkeypatch.setattr(settings, "enable_image_search", False)
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    try:
        doc = Document(
            id="synthetic-1",
            source_key="keep",
            external_id="n1.json",
            title="Alice Note",
            body="Alice met Bob",
            content_hash=content_hash("Alice Note", "Alice met Bob"),
        )
        store.upsert_many([doc])
        gen = store.corpus_generation()

        class _Ent:
            def __init__(self, text, label_):
                self.text = text
                self.label_ = label_

        class _Doc:
            ents = [_Ent("Alice", "PERSON")]

        monkeypatch.setattr("spacy.load", lambda name: (lambda text: _Doc()))

        # Bump corpus generation before EntityService builds for stale `gen`.
        new_gen = store.bump_corpus_generation()
        svc = EntityService(documents=[doc], sqlite_store=store, expected_generation=gen)
        state = store.get_index_state(EntityService.INDEX_NAME)
        assert state is None or int(state.get("corpus_generation", 0)) != new_gen
        assert svc.entity_index == {}
    finally:
        store.close_all()
