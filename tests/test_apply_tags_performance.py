"""Applying tag proposals must not be quadratic, or commit per action."""

from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest

from app.domain import Document, content_hash
from app.models.organize import ApplyProposalsRequest
from app.routes.organize import apply_proposals
from app.services.note_service import NoteService
from app.store import SQLiteStore


def _make_store_and_service(n: int, tmp_path) -> tuple[SQLiteStore, NoteService]:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    docs = [
        Document(
            id=f"id{i}",
            source_key="keep",
            external_id=f"ext{i}.json",
            title=f"Title {i}",
            body=f"Body {i}",
            created_at=now,
            edited_at=now,
            labels=[],
            attachments=[],
            extra={},
            content_hash=content_hash(f"Title {i}", f"Body {i}"),
        )
        for i in range(n)
    ]
    store.upsert_many(docs)
    svc = NoteService(store=store)
    svc.load_notes()
    svc.load_tags()
    return store, svc


@pytest.fixture
def counting_writes(monkeypatch, tmp_path):
    """Yield (store, service, write_counts) tracking add_doc_tags calls."""
    store, svc = _make_store_and_service(300, tmp_path)
    calls: List[int] = []
    real_add = store.add_doc_tags

    def counted_add(assignments, **kwargs):
        calls.append(len(assignments))
        return real_add(assignments, **kwargs)

    monkeypatch.setattr(store, "add_doc_tags", counted_add)
    try:
        yield store, svc, calls
    finally:
        store.close_all()


class TestIdResolutionIsIndexed:
    def test_resolving_every_id_does_not_rescan_the_corpus(self, tmp_path):
        store, svc = _make_store_and_service(500, tmp_path)
        try:
            inspected = 0

            class CountingNote(dict):
                def get(self, key, default=None):
                    nonlocal inspected
                    if key in ("id", "external_id"):
                        inspected += 1
                    return super().get(key, default)

            svc.notes = [CountingNote(n) for n in svc.notes]
            svc.invalidate_id_index()
            for i in range(500):
                assert svc._resolve_note_id(f"id{i}") == f"id{i}"

            assert inspected < 500 * 6, f"{inspected} inspections — id resolution is still scanning"
        finally:
            store.close_all()

    def test_resolves_by_external_id_too(self, tmp_path):
        store, svc = _make_store_and_service(10, tmp_path)
        try:
            assert svc._resolve_note_id("ext7.json") == "id7"
        finally:
            store.close_all()

    def test_a_missing_id_still_reports_none(self, tmp_path):
        store, svc = _make_store_and_service(10, tmp_path)
        try:
            assert svc._resolve_note_id("nope") is None
        finally:
            store.close_all()

    def test_the_index_notices_when_the_notes_change(self, tmp_path):
        store, svc = _make_store_and_service(5, tmp_path)
        try:
            assert svc._resolve_note_id("id3") == "id3"
            svc.notes = [{"id": "new1", "external_id": "new1.json"}]
            assert svc._resolve_note_id("id3") is None
            assert svc._resolve_note_id("new1") == "new1"
        finally:
            store.close_all()


class TestOneWritePerApply:
    def test_tag_notes_can_defer_persistence(self, counting_writes):
        _, svc, calls = counting_writes
        svc.tag_notes([f"id{i}" for i in range(50)], "Recipes", save=False)

        assert calls == [], "save=False must not hit SQLite yet"
        assert svc.note_tags["id0"] == ["Recipes"]

    def test_tag_notes_still_persists_by_default(self, counting_writes):
        store, svc, calls = counting_writes
        svc.tag_notes(["id1"], "Recipes")
        assert len(calls) == 1
        assert store.load_all_tags()["id1"] == ["Recipes"]

    def test_persist_tags_writes_once(self, counting_writes):
        _, svc, calls = counting_writes
        svc.tag_notes(["id1"], "A", save=False)
        svc.tag_notes(["id2"], "B", save=False)
        svc.tag_notes(["id3"], "C", save=False)
        svc.persist_tags()

        assert len(calls) == 1, "three actions must cost one SQLite batch write, not three"

    def test_invalid_ids_still_raise_before_anything_is_written(self, counting_writes):
        store, svc, calls = counting_writes
        with pytest.raises(ValueError):
            svc.tag_notes(["id1", "ghost"], "Recipes")
        assert calls == [], "a rejected call must not write anything to SQLite"
        assert store.load_all_tags() == {}


class TestApplyRouteWritesOnce:
    def test_many_actions_cost_one_transaction(self, monkeypatch, tmp_path):
        store, svc = _make_store_and_service(300, tmp_path)
        tx_entries = 0
        real_tx = store.transaction

        def counted_tx():
            nonlocal tx_entries
            if not getattr(store._tls, "in_tx", False):
                tx_entries += 1
            return real_tx()

        monkeypatch.setattr(store, "transaction", counted_tx)
        try:
            actions: List[Dict[str, Any]] = [
                {
                    "action": "approve",
                    "tag_name": f"Tag {a}",
                    "note_ids": [f"id{a * 10 + j}" for j in range(10)],
                }
                for a in range(20)
            ]
            result = apply_proposals(ApplyProposalsRequest(actions=actions), note_service=svc)

            assert result["notes_tagged"] == 200
            assert tx_entries == 1, f"{tx_entries} top-level SQLite transactions for 20 actions"
        finally:
            store.close_all()
