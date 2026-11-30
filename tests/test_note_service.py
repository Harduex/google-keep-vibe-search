from datetime import datetime, timezone

import pytest

from app.core.config import settings
from app.domain import Document, content_hash
from app.services.chat_service import ChatService
from app.services.context_builder import ContextBuilder
from app.services.conversation_manager import ConversationManager
from app.services.note_service import NoteService
from app.services.retrieval_orchestrator import RetrievalOrchestrator
from app.services.search_service import SearchService
from app.services.streaming_protocol import StreamingProtocol
from app.store import SQLiteStore


def _doc(doc_id: str, title: str = "T", body: str = "B", labels=None) -> Document:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return Document(
        id=doc_id,
        source_key="keep",
        external_id=f"{doc_id}.json",
        title=title,
        body=body,
        created_at=now,
        edited_at=now,
        labels=labels or [],
        attachments=[],
        extra={},
        content_hash=content_hash(title, body),
    )


def test_note_service_loads_notes_from_store(tmp_keep_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "google_keep_path", str(tmp_keep_dir))
    monkeypatch.setattr(settings, "cache_dir", str(tmp_path))

    store = SQLiteStore(tmp_path / "store.db", create=True)
    try:
        service = NoteService(store=store)
        first = service.load_notes()
        assert len(first) == 4

        second = service.load_notes()
        assert len(second) == 4
    finally:
        store.close_all()


def test_note_service_force_refresh(tmp_keep_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "google_keep_path", str(tmp_keep_dir))
    monkeypatch.setattr(settings, "cache_dir", str(tmp_path))

    store = SQLiteStore(tmp_path / "store.db", create=True)
    try:
        service = NoteService(store=store)
        first = service.load_notes()
        assert len(first) == 4

        refreshed = service.load_notes(force_refresh=True)
        assert len(refreshed) == 4
    finally:
        store.close_all()


class _StubEngine:
    """Minimal VibeSearch stand-in: SearchService.search() only needs .search()."""

    def __init__(self, results):
        self._results = results
        self.last_kwargs = None

    def search(self, query, **kwargs):
        self.last_kwargs = kwargs
        return list(self._results)


class _TruncatingStubEngine(_StubEngine):
    """Stub that honours `max_results` the way VibeSearch.search does."""

    def search(self, query, **kwargs):
        self.last_kwargs = kwargs
        max_results = kwargs.get("max_results")
        results = list(self._results)
        return results[:max_results] if max_results is not None else results


class TestSeedTagsFromLabels:
    """Keep labels become tags -- additive and idempotent in SQLite."""

    def test_seeds_new_tags_from_labels(self, tmp_path):
        store = SQLiteStore(tmp_path / "lib.sqlite3", create=True)
        try:
            store.upsert_many(
                [
                    _doc("n1", labels=["Recipes", "Family"]),
                    _doc("n2", labels=[]),
                    _doc("n3", labels=[]),
                ]
            )
            service = NoteService(store=store)
            service.load_notes()
            service.load_tags()

            seeded = service.seed_tags_from_labels()

            assert seeded == 1
            assert service.note_tags == {"n1": ["Recipes", "Family"]}
            assert store.load_all_tags() == {"n1": ["Recipes", "Family"]}
            assert not (tmp_path / "tags.json").exists()
        finally:
            store.close_all()

    def test_does_not_clobber_or_duplicate_existing_user_tag(self, tmp_path):
        store = SQLiteStore(tmp_path / "lib.sqlite3", create=True)
        try:
            store.upsert_many([_doc("n1", labels=["Work"])])
            store.set_tags("n1", ["Work"], provenance="manual")
            service = NoteService(store=store)
            service.load_notes()
            service.load_tags()

            seeded = service.seed_tags_from_labels()

            assert seeded == 0
            assert service.note_tags == {"n1": ["Work"]}
            assert store.load_tag_provenance("n1") == {"Work": "manual"}
        finally:
            store.close_all()

    def test_rerunning_startup_twice_is_idempotent(self, tmp_path):
        db_path = tmp_path / "lib.sqlite3"
        store1 = SQLiteStore(db_path, create=True)
        try:
            store1.upsert_many(
                [
                    _doc("n1", labels=["Recipes"]),
                    _doc("n2", labels=["Recipes", "Travel"]),
                ]
            )
            first_service = NoteService(store=store1)
            first_service.load_notes()
            first_service.load_tags()
            first_service.seed_tags_from_labels()
            first_tags = dict(first_service.note_tags)
        finally:
            store1.close_all()

        store2 = SQLiteStore(db_path, create=False)
        try:
            second_service = NoteService(store=store2)
            second_service.load_notes()
            second_service.load_tags()
            assert second_service.note_tags == first_tags
            seeded = second_service.seed_tags_from_labels()
            assert seeded == 0
            assert second_service.note_tags == {"n1": ["Recipes"], "n2": ["Recipes", "Travel"]}
        finally:
            store2.close_all()


class TestSearchServiceExcludedTags:
    """Excluded tags must not leak into any SearchService.search() caller."""

    @staticmethod
    def _note_service(tmp_path, note_tags, excluded_tags):
        store = SQLiteStore(tmp_path / "lib.sqlite3", create=True)
        ns = NoteService(store=store)
        ns.note_tags = note_tags
        ns.excluded_tags = set(excluded_tags)
        return ns, store

    def test_search_without_note_service_returns_everything(self):
        engine = _StubEngine([{"id": "a"}, {"id": "b"}])
        service = SearchService(engine)
        results = service.search("q")
        assert [r["id"] for r in results] == ["a", "b"]

    def test_search_filters_out_excluded_tag_notes(self, tmp_path):
        engine = _StubEngine([{"id": "a"}, {"id": "b"}, {"id": "c"}])
        note_service, store = self._note_service(
            tmp_path, note_tags={"b": ["Private"]}, excluded_tags={"Private"}
        )
        try:
            service = SearchService(engine, note_service=note_service)
            results = service.search("q")
            assert [r["id"] for r in results] == ["a", "c"]
        finally:
            store.close_all()

    def test_max_results_still_forwarded_with_filtering_active(self, tmp_path):
        engine = _StubEngine([{"id": "a"}, {"id": "b"}])
        note_service, store = self._note_service(tmp_path, note_tags={}, excluded_tags=set())
        try:
            service = SearchService(engine, note_service=note_service)
            service.search("q", max_results=7)
            assert engine.last_kwargs == {"max_results": 7}
        finally:
            store.close_all()

    def test_exclusions_do_not_shrink_the_result_count(self, tmp_path):
        engine = _TruncatingStubEngine(
            [{"id": i} for i in ["a", "b", "c", "d", "e", "f", "g"]],
        )
        note_service, store = self._note_service(
            tmp_path, note_tags={"a": ["Private"], "c": ["Private"]}, excluded_tags={"Private"}
        )
        try:
            service = SearchService(engine, note_service=note_service)
            results = service.search("q", max_results=3)
            assert [r["id"] for r in results] == ["b", "d", "e"]
            assert engine.last_kwargs == {"max_results": 5}
        finally:
            store.close_all()

    def test_over_fetch_uses_the_configured_cap_when_none_requested(self, tmp_path):
        engine = _TruncatingStubEngine([{"id": "a"}, {"id": "b"}])
        note_service, store = self._note_service(
            tmp_path, note_tags={"a": ["Private"]}, excluded_tags={"Private"}
        )
        try:
            service = SearchService(engine, note_service=note_service)
            results = service.search("q")
            assert [r["id"] for r in results] == ["b"]
            assert engine.last_kwargs == {"max_results": settings.max_results + 1}
        finally:
            store.close_all()


class TestTagFilterLiveWiring:
    def test_chat_service_resolves_tag_lookup_via_search_service_note_service(self, tmp_path):
        store = SQLiteStore(tmp_path / "lib.sqlite3", create=True)
        try:
            note_service = NoteService(store=store)
            note_service.note_tags = {"n1": ["Recipes"]}

            engine = _StubEngine([])
            search_service = SearchService(engine, note_service=note_service)
            retrieval = RetrievalOrchestrator(search_service=search_service)

            chat_service = ChatService(
                retrieval=retrieval,
                context_builder=ContextBuilder(),
                conversation_mgr=ConversationManager(llm=None),
                protocol=StreamingProtocol(),
            )

            tag_lookup = chat_service._tag_lookup()
            assert tag_lookup is not None
            assert tag_lookup["n1"] == ["Recipes"]
        finally:
            store.close_all()


class TestSearchServiceScope:
    NOTES = [
        {"id": "n1", "created": "2024-03-01 10:00:00"},
        {"id": "n2", "created": "2024-06-15 10:00:00"},
        {"id": "n3", "created": "2025-01-20 10:00:00"},
        {"id": "n4"},
    ]

    @staticmethod
    def _service(tmp_path, note_tags=None):
        store = SQLiteStore(tmp_path / "lib.sqlite3", create=True)
        ns = NoteService(store=store)
        ns.note_tags = note_tags or {}
        ns.excluded_tags = set()
        engine = _TruncatingStubEngine([dict(n) for n in TestSearchServiceScope.NOTES])
        engine.notes = [dict(n) for n in TestSearchServiceScope.NOTES]
        return SearchService(engine, note_service=ns), store

    def test_tags_are_or_ed_and_read_from_the_tag_map(self, tmp_path):
        service, store = self._service(
            tmp_path, {"n1": ["Recipes"], "n2": ["Travel"], "n3": ["Work"]}
        )
        try:
            results = service.search("q", tags=["Recipes", "Travel"])
            assert [r["id"] for r in results] == ["n1", "n2"]
        finally:
            store.close_all()

    def test_date_range_bounds_are_inclusive(self, tmp_path):
        service, store = self._service(tmp_path)
        try:
            results = service.search("q", date_range={"start": "2024-03-01", "end": "2024-06-15"})
            assert [r["id"] for r in results] == ["n1", "n2"]
        finally:
            store.close_all()

    def test_open_ended_ranges_and_missing_dates(self, tmp_path):
        service, store = self._service(tmp_path)
        try:
            assert [r["id"] for r in service.search("q", date_range={"start": "2025-01-01"})] == [
                "n3"
            ]
            assert [r["id"] for r in service.search("q", date_range={"end": "2024-03-31"})] == [
                "n1"
            ]
            assert "n4" not in [
                r["id"] for r in service.search("q", date_range={"start": "2000-01-01"})
            ]
        finally:
            store.close_all()

    def test_tag_and_date_scopes_intersect(self, tmp_path):
        service, store = self._service(tmp_path, {"n1": ["Recipes"], "n2": ["Recipes"]})
        try:
            results = service.search("q", tags=["Recipes"], date_range={"start": "2024-06-01"})
            assert [r["id"] for r in results] == ["n2"]
        finally:
            store.close_all()

    def test_no_scope_leaves_the_result_set_alone(self, tmp_path):
        service, store = self._service(tmp_path, {"n1": ["Recipes"]})
        try:
            assert [r["id"] for r in service.search("q")] == ["n1", "n2", "n3", "n4"]
        finally:
            store.close_all()


def test_sample_notes_for_tag_returns_truncated_previews(tmp_keep_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "google_keep_path", str(tmp_keep_dir))
    monkeypatch.setattr(settings, "cache_dir", str(tmp_path))

    store = SQLiteStore(tmp_path / "store.db", create=True)
    try:
        service = NoteService(store=store)
        notes = service.load_notes()
        ids = [n["id"] for n in notes]
        service.tag_notes(ids[:3], "Recipes")

        samples = service.sample_notes_for_tag("Recipes", limit=2)
        assert len(samples) == 2
        assert set(samples[0]) == {"id", "title", "content"}
        assert all(len(s["content"]) <= 200 for s in samples)
        assert {s["id"] for s in samples} <= set(ids[:3])
    finally:
        store.close_all()


def test_sample_notes_for_tag_raises_for_unknown_tag(tmp_keep_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "google_keep_path", str(tmp_keep_dir))
    monkeypatch.setattr(settings, "cache_dir", str(tmp_path))

    store = SQLiteStore(tmp_path / "store.db", create=True)
    try:
        service = NoteService(store=store)
        service.load_notes()

        with pytest.raises(KeyError):
            service.sample_notes_for_tag("NoSuchTag")
    finally:
        store.close_all()


def test_tag_coverage_counts_notes_not_assignments(tmp_keep_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "google_keep_path", str(tmp_keep_dir))
    monkeypatch.setattr(settings, "cache_dir", str(tmp_path))

    store = SQLiteStore(tmp_path / "store.db", create=True)
    try:
        service = NoteService(store=store)
        notes = service.load_notes()
        ids = [n["id"] for n in notes]
        service.tag_notes(ids[:2], "Recipes")
        service.tag_notes([ids[0]], "Dinner")
        service.note_tags["deleted-note-id"] = ["Ghost"]

        coverage = service.tag_coverage()
        assert coverage["total_notes"] == len(notes)
        assert coverage["tagged_notes"] == 2
        assert coverage["untagged_notes"] == len(notes) - 2
        assert coverage["assignments"] == 3
        assert coverage["avg_tags_per_tagged_note"] == 1.5
    finally:
        store.close_all()
