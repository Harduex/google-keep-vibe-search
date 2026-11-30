"""Tests for Task 004: Unified SQLite interactive state (D3, D4).

Covers:
- Explicit SQLiteStore injection (no default-store fallback, zero JSON sidecars)
- Tag provenance (source_label / manual / ai_proposal) & suppressions across reimport
- Tag exclusion persistence in SQLite & undo snapshots (POST /api/tags/undo)
- Proposal persistence & atomic idempotent apply (POST /api/organize/apply)
- Chat sessions, atomic turn + citation commit before `done`, cancellation,
  non-destructive message sync, NLI verification update, and changed/deleted
  source_status detection on reload.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dependencies import get_note_service, get_session_service
from app.domain import Document, content_hash
from app.routes import organize as organize_routes
from app.routes import tags as tags_routes
from app.routes.chat import router as chat_router
from app.services.agent.models import AgentResult
from app.services.categorization_service import load_manifest, save_manifest
from app.services.chat_service import ChatService
from app.services.note_service import NoteService
from app.services.proposal_store import (
    clear_pending_proposals,
    load_pending_actions,
    load_pending_proposals,
    save_pending_actions,
    save_pending_proposals,
)
from app.services.session_service import SessionService
from app.services.streaming_protocol import StreamingProtocol
from app.store import SQLiteStore


def _make_doc(
    doc_id: str,
    title: str,
    body: str,
    *,
    labels: list[str] | None = None,
    external_id: str | None = None,
) -> Document:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    lbls = labels or []
    return Document(
        id=doc_id,
        source_key="keep",
        external_id=external_id or f"{doc_id}.json",
        title=title,
        body=body,
        created_at=now,
        edited_at=now,
        labels=lbls,
        attachments=[],
        extra={},
        content_hash=content_hash(title, body),
        metadata_hash=content_hash(",".join(sorted(lbls)), ""),
    )


@pytest.fixture
def sqlite_store(tmp_path):
    store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
    docs = [
        _make_doc("d1", "First Synthetic Note", "First synthetic body", labels=["KeepLabel"]),
        _make_doc(
            "d2", "Second Synthetic Note", "Second synthetic body", labels=["Work", "KeepLabel"]
        ),
        _make_doc("d3", "Third Synthetic Note", "Third synthetic body", labels=[]),
    ]
    store.upsert_many(docs)
    try:
        yield store
    finally:
        store.close_all()


# --------------------------------------------------------------------------- #
# Explicit store & zero JSON sidecars
# --------------------------------------------------------------------------- #


def test_services_require_explicit_store_and_create_zero_json_sidecars(
    sqlite_store, isolate_cache_dir
):
    with pytest.raises((TypeError, ValueError)):
        NoteService()
    with pytest.raises((TypeError, ValueError)):
        SessionService()

    ns = NoteService(store=sqlite_store)
    ns.load_notes()
    ns.load_tags()
    ns.seed_tags_from_labels()
    ns.tag_notes(["d3"], "ManualTag")
    ns.set_excluded_tags(["ManualTag"])

    save_pending_proposals(sqlite_store, [{"tag_name": "Suggested", "note_ids": ["d3"]}], "broad")
    save_pending_actions(sqlite_store, {"Suggested": "approve"})

    ss = SessionService(store=sqlite_store)
    sess = ss.create_session("SQLite Session")
    ss.commit_assistant_turn(
        sess.id,
        user_content="Tell me about d1",
        assistant_content="See [Note #1].",
        citations=[{"note_number": 1, "note_id": "d1", "note_title": "First Synthetic Note"}],
        context_notes=[
            {
                "id": "d1",
                "title": "First Synthetic Note",
                "content": "First synthetic body",
            }
        ],
        auto_title="Tell me about d1",
    )

    cache_path = Path(isolate_cache_dir)
    for legacy_name in (
        "tags.json",
        "excluded_tags.json",
        "pending_proposals.json",
        "chat_sessions",
    ):
        assert not (cache_path / legacy_name).exists(), f"unexpected legacy artifact: {legacy_name}"


# --------------------------------------------------------------------------- #
# Tag provenance, suppressions, exclusions, rename, and undo snapshots
# --------------------------------------------------------------------------- #


def test_tag_provenance_and_manual_suppression_survives_reimport(sqlite_store):
    ns = NoteService(store=sqlite_store)
    ns.load_notes()
    ns.load_tags()
    seeded = ns.seed_tags_from_labels()
    assert seeded == 2
    assert sqlite_store.load_tag_provenance("d1") == {"KeepLabel": "source_label"}
    assert sqlite_store.load_tag_provenance("d2") == {
        "KeepLabel": "source_label",
        "Work": "source_label",
    }

    # Manual tag overrides provenance and clears suppressions.
    ns.tag_notes(["d1"], "Focus")
    assert sqlite_store.load_tag_provenance("d1")["Focus"] == "manual"

    # Manually remove KeepLabel from d1 -> suppressed; must not come back on reimport.
    ns.remove_tag_from_note("d1", "KeepLabel")
    assert "KeepLabel" not in ns.note_tags.get("d1", [])
    assert "KeepLabel" in sqlite_store.load_suppressions().get("d1", set())

    # Simulate Keep reimport where KeepLabel is still present on d1 and NewLabel appears on d1.
    d1_refreshed = _make_doc(
        "d1", "First Synthetic Note", "First synthetic body", labels=["KeepLabel", "NewLabel"]
    )
    sqlite_store.upsert_many([d1_refreshed])
    ns_restarted = NoteService(store=sqlite_store)
    ns_restarted.load_notes()
    ns_restarted.load_tags()
    ns_restarted.seed_tags_from_labels()

    assert "KeepLabel" not in ns_restarted.note_tags.get("d1", [])
    assert "NewLabel" in ns_restarted.note_tags.get("d1", [])
    assert "Focus" in ns_restarted.note_tags.get("d1", [])
    assert "KeepLabel" in ns_restarted.note_tags.get("d2", [])

    # Manually re-adding KeepLabel to d1 clears its suppression.
    ns_restarted.tag_notes(["d1"], "KeepLabel")
    assert sqlite_store.load_tag_provenance("d1")["KeepLabel"] == "manual"
    assert "KeepLabel" not in sqlite_store.load_suppressions().get("d1", set())


def test_exclusions_rename_and_undo_snapshot_via_route(sqlite_store):
    ns = NoteService(store=sqlite_store)
    ns.load_notes()
    ns.load_tags()
    ns.seed_tags_from_labels()
    ns.tag_notes(["d3"], "Personal")
    ns.set_excluded_tags(["Work"])

    # Persist exclusions across restart.
    ns2 = NoteService(store=sqlite_store)
    ns2.load_notes()
    ns2.load_tags()
    assert ns2.get_excluded_tags() == ["Work"]

    # Rename Work -> Office preserves exclusion flag.
    updated = ns2.rename_tag("Work", "Office")
    assert updated == 1
    assert "Office" in ns2.get_excluded_tags()
    assert "Work" not in ns2.get_excluded_tags()
    assert "Office" in ns2.note_tags["d2"]

    app = FastAPI()
    app.include_router(tags_routes.router)
    app.dependency_overrides[get_note_service] = lambda: ns2
    client = TestClient(app)

    # Undo rename -> restores Work tag & Work exclusion.
    resp = client.post("/api/tags/undo")
    assert resp.status_code == 200
    assert "Work" in ns2.get_excluded_tags()
    assert "Work" in ns2.note_tags["d2"]
    assert "Office" not in ns2.note_tags.get("d2", [])

    # Undo set_excluded_tags / tag_notes snapshots until empty -> 404 when exhausted.
    while True:
        r = client.post("/api/tags/undo")
        if r.status_code == 404:
            break
        assert r.status_code == 200
    assert client.post("/api/tags/undo").status_code == 404


# --------------------------------------------------------------------------- #
# Proposals & idempotent atomic apply
# --------------------------------------------------------------------------- #


def test_proposals_do_not_clobber_manifest_and_atomic_idempotent_apply(sqlite_store):
    # Save a completed categorization manifest first.
    save_manifest(
        {"clusters": {"c1": {"tag": "Projects", "size": 1, "centroid": [1.0, 0.0]}}},
        store=sqlite_store,
        granularity="broad",
    )

    proposals = [
        {"proposal_id": "p1", "tag_name": "Projects", "note_ids": ["d1", "d3"]},
    ]
    save_pending_proposals(sqlite_store, proposals, "broad")
    save_pending_actions(sqlite_store, {"Projects": "approve"})

    # Manifest remains intact when saving pending proposals/actions.
    manifest = load_manifest(store=sqlite_store)
    assert manifest["clusters"]["c1"]["tag"] == "Projects"

    ns = NoteService(store=sqlite_store)
    ns.load_notes()
    ns.load_tags()

    app = FastAPI()
    app.include_router(organize_routes.router)
    app.include_router(tags_routes.router)
    app.dependency_overrides[get_note_service] = lambda: ns
    client = TestClient(app)

    # 1. Partial invalid batch rolls back completely (zero partial tags applied).
    bad_resp = client.post(
        "/api/organize/apply",
        json={
            "idempotency_key": "bad-key",
            "actions": [
                {"action": "approve", "tag_name": "Projects", "note_ids": ["d1", "missing-id"]},
            ],
        },
    )
    assert bad_resp.status_code == 400
    assert "Projects" not in ns.note_tags.get("d1", [])
    assert load_pending_proposals(sqlite_store) is not None

    # 2. Valid apply writes tags with provenance="ai_proposal", clears pending, stores idempotency.
    payload = {
        "idempotency_key": "apply-run-1",
        "actions": [
            {"action": "approve", "tag_name": "Projects", "note_ids": ["d1", "d3"]},
        ],
    }
    r1 = client.post("/api/organize/apply", json=payload)
    assert r1.status_code == 200
    assert r1.json()["notes_tagged"] == 2
    assert sqlite_store.load_tag_provenance("d1")["Projects"] == "ai_proposal"
    assert load_pending_proposals(sqlite_store) is None
    assert load_pending_actions(sqlite_store) == {}

    # Undo snapshot exists; retry with same idempotency_key after a manual undo or direct retry
    # returns cached result with one effect (does NOT re-apply tags or add duplicate undo snapshot).
    undo_count_before = (
        sqlite_store._conn().execute("SELECT COUNT(*) FROM tag_undo_snapshots").fetchone()[0]
    )
    r2 = client.post("/api/organize/apply", json=payload)
    assert r2.status_code == 200
    assert r2.json()["notes_tagged"] == 2
    undo_count_after = (
        sqlite_store._conn().execute("SELECT COUNT(*) FROM tag_undo_snapshots").fetchone()[0]
    )
    assert undo_count_after == undo_count_before

    # 3. Omitted idempotency_key: retry after pending->applied has ONE effect;
    # after explicit undo, re-applying the same decision applies cleanly again.
    save_pending_proposals(
        sqlite_store,
        [{"proposal_id": "p2", "tag_name": "RetryTag", "note_ids": ["d2"]}],
        "broad",
    )
    omitted_payload = {
        "actions": [{"action": "approve", "tag_name": "RetryTag", "note_ids": ["d2"]}]
    }
    o1 = client.post("/api/organize/apply", json=omitted_payload)
    assert o1.status_code == 200
    assert o1.json()["notes_tagged"] == 1
    assert "RetryTag" in ns.note_tags.get("d2", [])
    snaps_before_retry = (
        sqlite_store._conn().execute("SELECT COUNT(*) FROM tag_undo_snapshots").fetchone()[0]
    )
    # Retry with idempotency_key still omitted -> single effect (does not double-apply or add undo).
    o2 = client.post("/api/organize/apply", json=omitted_payload)
    assert o2.status_code == 200
    assert o2.json()["notes_tagged"] == 1
    snaps_after_retry = (
        sqlite_store._conn().execute("SELECT COUNT(*) FROM tag_undo_snapshots").fetchone()[0]
    )
    assert snaps_after_retry == snaps_before_retry

    # Undo then re-apply works cleanly.
    assert client.post("/api/tags/undo").status_code == 200
    assert "RetryTag" not in ns.note_tags.get("d2", [])
    o3 = client.post("/api/organize/apply", json=omitted_payload)
    assert o3.status_code == 200
    assert "RetryTag" in ns.note_tags.get("d2", [])

    # Discard pending flow without pending runs leaves manifest intact.
    save_pending_proposals(sqlite_store, [{"tag_name": "Other", "note_ids": ["d2"]}], "broad")
    clear_pending_proposals(sqlite_store)
    assert load_pending_proposals(sqlite_store) is None
    assert load_manifest(store=sqlite_store)["clusters"]["c1"]["tag"] == "Projects"


# --------------------------------------------------------------------------- #
# Chat sessions, atomic turn commit, cancellation & citation staleness
# --------------------------------------------------------------------------- #


class _StubLLM:
    def __init__(self, deltas=("From ", "[Note #1]", " and ", "[Note #2]."), stream_error=None):
        self.deltas = list(deltas)
        self.stream_error = stream_error

    async def stream(self, messages):
        if self.stream_error is not None:
            raise self.stream_error
        for d in self.deltas:
            yield d

    async def complete(self, messages, max_tokens=200):
        return "Follow up question?"


class _StubRetrieval:
    class _Engine:
        class _Model:
            def encode(self, texts):
                return [np.array([1.0, 0.0], dtype=np.float32) for _ in texts]

        model = _Model()

    def __init__(self, notes):
        self.search_service = self
        self.engine = self._Engine()
        self.notes = notes
        self.max_context_notes = None
        self.reranker = None
        self.note_service = None


class _StubContextBuilder:
    def build_messages(self, windowed, notes, conflicts, gap_status):
        return [{"role": "user", "content": "query"}]


class _StubConvMgr:
    async def maybe_summarize(self, messages):
        return messages


class _StubVerification:
    def verify_citations(self, full_response, citations, relevant_notes):
        return [
            {"note_number": c["note_number"], "verified": True, "score": 0.95} for c in citations
        ]


@pytest.mark.asyncio
async def test_chat_commits_atomically_before_done_and_detects_changed_deleted_citations(
    sqlite_store, monkeypatch
):
    ss = SessionService(store=sqlite_store)
    session = ss.create_session("New Chat")

    notes = [
        {"id": "d1", "title": "First Synthetic Note", "content": "First synthetic body"},
        {"id": "d2", "title": "Second Synthetic Note", "content": "Second synthetic body"},
    ]

    async def fake_gather(*args, **kwargs):
        yield AgentResult(notes=list(notes), steps=[])

    monkeypatch.setattr(
        "app.services.agent.pydantic_agent.gather_context_pydantic_agent",
        fake_gather,
    )

    chat = ChatService(
        retrieval=_StubRetrieval(notes),
        context_builder=_StubContextBuilder(),
        conversation_mgr=_StubConvMgr(),
        protocol=StreamingProtocol(),
        verification_service=_StubVerification(),
        llm=_StubLLM(),
        session_service=ss,
        store=sqlite_store,
    )

    frames = []
    committed_before_done = False
    async for raw in chat.stream_chat_with_protocol(
        [{"role": "user", "content": "Summarize first and second"}],
        session_id=session.id,
    ):
        frame = json.loads(raw.decode())
        frames.append(frame)
        if frame["type"] == "done":
            # Verify SQLite ALREADY has the committed turn before `done` reached the caller!
            loaded_at_done = ss.load_session(session.id)
            committed_before_done = (
                loaded_at_done is not None
                and len(loaded_at_done.messages) == 2
                and loaded_at_done.messages[-1].status == "complete"
                and [c.display_ordinal for c in loaded_at_done.messages[-1].citations] == [1, 2]
            )

    assert committed_before_done is True
    assert any(f["type"] == "verification" for f in frames)

    # Post-done NLI verification updated verification_json without renumbering display_ordinal.
    reloaded = ss.load_session(session.id)
    assert reloaded is not None
    assert [c.display_ordinal for c in reloaded.messages[-1].citations] == [1, 2]
    assert reloaded.messages[-1].citations[0].verification["verified"] is True

    # Non-destructive POST /api/chat/sessions/{id}/messages preserves committed citations/context
    # even if an earlier message text differs (must not duplicate history or fail on ID PK).
    app = FastAPI()
    app.include_router(chat_router)
    app.dependency_overrides[get_session_service] = lambda: ss
    client = TestClient(app)
    sync_resp = client.post(
        f"/api/chat/sessions/{session.id}/messages",
        json={
            "messages": [
                {"role": "user", "content": "Edited prompt copy"},
                {"role": "assistant", "content": "From [Note #1] and [Note #2]."},
            ]
        },
    )
    assert sync_resp.status_code == 200
    after_sync = ss.load_session(session.id)
    assert len(after_sync.messages) == 2
    assert [c.display_ordinal for c in after_sync.messages[-1].citations] == [1, 2]
    assert [c["id"] for c in after_sync.context_notes] == ["d1", "d2"]

    # Mutate d1 (content change) and soft-delete d2 -> reload flags changed/deleted accurately.
    sqlite_store.upsert_many([_make_doc("d1", "First Synthetic Note", "Edited synthetic body")])
    sqlite_store.soft_delete_many(["d2"])

    stale_view = ss.load_session(session.id)
    assert stale_view is not None
    cits = {c.display_ordinal: c for c in stale_view.messages[-1].citations}
    assert cits[1].source_status == "changed"
    assert cits[2].source_status == "deleted"
    assert [c.display_ordinal for c in stale_view.messages[-1].citations] == [1, 2]
    ctx_status = {n["id"]: n["source_status"] for n in stale_view.context_notes}
    assert ctx_status == {"d1": "changed", "d2": "deleted"}


@pytest.mark.asyncio
async def test_chat_commit_failure_emits_error_never_done_and_cancellation_marks_incomplete(
    sqlite_store, monkeypatch
):
    ss = SessionService(store=sqlite_store)
    session = ss.create_session("Failure Session")
    notes = [{"id": "d1", "title": "First", "content": "Body"}]

    async def fake_gather(*args, **kwargs):
        yield AgentResult(notes=list(notes), steps=[])

    monkeypatch.setattr(
        "app.services.agent.pydantic_agent.gather_context_pydantic_agent",
        fake_gather,
    )

    # 1. DB commit failure -> error frame (exception type only), zero `done` frame.
    def boom_commit(*args, **kwargs):
        raise sqlite3.OperationalError("simulated db busy")

    with mock.patch.object(ss, "commit_assistant_turn", side_effect=boom_commit):
        chat_fail = ChatService(
            retrieval=_StubRetrieval(notes),
            context_builder=_StubContextBuilder(),
            conversation_mgr=_StubConvMgr(),
            protocol=StreamingProtocol(),
            llm=_StubLLM(deltas=("Answer [Note #1]",)),
            session_service=ss,
            store=sqlite_store,
        )
        frames = [
            json.loads(raw.decode())
            async for raw in chat_fail.stream_chat_with_protocol(
                [{"role": "user", "content": "fail db"}], session_id=session.id
            )
        ]
    assert not any(f["type"] == "done" for f in frames)
    err = next(f for f in frames if f["type"] == "error")
    assert err["error"] == "OperationalError"
    assert ss.load_session(session.id).messages == []

    # 2. Stream cancelled mid-generation -> incomplete/cancelled row never returned as complete.
    ss_cancel = SessionService(store=sqlite_store)
    session_c = ss_cancel.create_session("Cancelled Session")
    chat_cancel = ChatService(
        retrieval=_StubRetrieval(notes),
        context_builder=_StubContextBuilder(),
        conversation_mgr=_StubConvMgr(),
        protocol=StreamingProtocol(),
        llm=_StubLLM(deltas=("Partial ", "chunk ", "never done")),
        session_service=ss_cancel,
        store=sqlite_store,
    )
    stream = chat_cancel.stream_chat_with_protocol(
        [{"role": "user", "content": "cancel me"}], session_id=session_c.id
    )
    async for raw in stream:
        frame = json.loads(raw.decode())
        if frame["type"] == "delta":
            await stream.aclose()
            break

    # Default load excludes incomplete/cancelled turns; summary count is 0.
    loaded_c = ss_cancel.load_session(session_c.id)
    assert loaded_c is not None
    assert loaded_c.messages == []
    assert [s for s in ss_cancel.list_sessions() if s.id == session_c.id][0].message_count == 0
    raw_statuses = [
        r[0]
        for r in sqlite_store._conn()
        .execute("SELECT status FROM chat_messages WHERE session_id = ?", (session_c.id,))
        .fetchall()
    ]
    assert "cancelled" in raw_statuses


def test_commit_assistant_turn_handles_soft_deleted_and_missing_docs(sqlite_store):
    ss = SessionService(store=sqlite_store)
    session = ss.create_session("Mixed Docs")
    sqlite_store.soft_delete_many(["d2"])
    committed = ss.commit_assistant_turn(
        session.id,
        user_content="Cite d1, soft-deleted d2, and absent doc",
        assistant_content="See [Note #1], [Note #2], [Note #3].",
        citations=[
            {"note_number": 1, "note_id": "d1", "note_title": "First"},
            {"note_number": 2, "note_id": "d2", "note_title": "Deleted Soft"},
            {"note_number": 3, "note_id": "absent-doc", "note_title": "Missing"},
        ],
        context_notes=[
            {"id": "d1", "title": "First"},
            {"id": "d2", "title": "Deleted Soft"},
            {"id": "absent-doc", "title": "Missing"},
        ],
    )
    by_num = {c["display_ordinal"]: c["source_status"] for c in committed["citations"]}
    assert by_num == {1: "current", 2: "deleted", 3: "deleted"}


def test_persist_tags_preserves_buffer_and_provenance_on_retry(sqlite_store):
    ns = NoteService(store=sqlite_store)
    ns.load_notes()
    ns.load_tags()

    ns.tag_notes(["d1"], "DeferredAI", save=False, provenance="ai_proposal")
    with mock.patch.object(
        sqlite_store, "add_doc_tags", side_effect=sqlite3.OperationalError("busy")
    ):
        with pytest.raises(sqlite3.OperationalError):
            ns.persist_tags()

    # Buffer was preserved on failure and retries cleanly preserving provenance.
    ns.persist_tags()
    assert sqlite_store.load_tag_provenance("d1")["DeferredAI"] == "ai_proposal"
    assert "DeferredAI" in ns.note_tags["d1"]


def test_categorization_manifest_rejects_stale_generation(sqlite_store):
    manifest = {"clusters": {"Synthetic": {"centroid": [1.0, 0.0], "member_doc_ids": ["d1"]}}}
    save_manifest(manifest, store=sqlite_store)
    previous = load_manifest(store=sqlite_store)
    input_generation = sqlite_store.corpus_generation()
    sqlite_store.bump_corpus_generation()

    with pytest.raises(ValueError):
        save_manifest(manifest, store=sqlite_store, corpus_generation=input_generation)

    assert load_manifest(store=sqlite_store) == previous


@pytest.mark.asyncio
async def test_categorization_stream_rejects_changed_generation(sqlite_store):
    closed = []

    async def changed_source(*, granularity):
        try:
            yield json.dumps({"type": "progress", "progress": 0.5}).encode() + b"\n"
            sqlite_store.bump_corpus_generation()
            yield json.dumps(
                {
                    "type": "label_updates",
                    "proposals": [{"tag_name": "Synthetic", "note_ids": ["d1"]}],
                }
            ).encode() + b"\n"
            yield b'{"type":"done"}\n'
        finally:
            closed.append(True)

    service = mock.Mock(store=sqlite_store, categorize=changed_source)
    response = await organize_routes.categorize(
        organize_routes.CategorizeRequest(), service, NoteService(sqlite_store)
    )
    frames = [json.loads(chunk) async for chunk in response.body_iterator]

    assert frames[-1]["type"] == "error"
    assert not any(frame["type"] == "done" for frame in frames)
    assert load_pending_proposals(sqlite_store) is None
    assert closed == [True]


@pytest.mark.asyncio
async def test_categorization_rejects_engine_from_previous_generation(sqlite_store, monkeypatch):
    from app.core.config import settings
    from app.search import VibeSearch
    from app.services.categorization_service import CategorizationService
    from app.services.search_service import SearchService
    from app.store.vector_repo import SQLiteVectorStore
    from tests.fixtures.stubs import StubEmbedder

    monkeypatch.setattr(settings, "enable_image_search", False)
    model = StubEmbedder()
    vectors = SQLiteVectorStore(sqlite_store, dim=384, model_id="synthetic")
    engine = VibeSearch.from_model(model, vectors, sqlite_store)
    assert engine.build(sqlite_store.query())
    sqlite_store.bump_corpus_generation()
    notes = NoteService(sqlite_store)
    service = CategorizationService(SearchService(engine, notes), notes, None, store=sqlite_store)
    response = await organize_routes.categorize(organize_routes.CategorizeRequest(), service, notes)

    frames = [json.loads(chunk) async for chunk in response.body_iterator]

    assert frames[-1]["type"] == "error"
    assert not any(frame["type"] == "done" for frame in frames)
    assert load_pending_proposals(sqlite_store) is None


@pytest.mark.parametrize("retrieval", ["note", "chunk"])
def test_chat_commit_preserves_cited_snapshot_when_source_changes_during_response(
    sqlite_store, monkeypatch, retrieval
):
    from app.core.config import settings
    from app.search import VibeSearch
    from app.services.chunking_service import ChunkingService
    from app.store.vector_repo import SQLiteVectorStore
    from tests.fixtures.stubs import StubEmbedder

    monkeypatch.setattr(settings, "search_threshold", -1.0)
    sessions = SessionService(sqlite_store)
    session = sessions.create_session()
    original = sqlite_store.get("d1")
    model = StubEmbedder()
    if retrieval == "note":
        monkeypatch.setattr(settings, "enable_image_search", False)
        vectors = SQLiteVectorStore(sqlite_store, dim=384, model_id="synthetic")
        search = VibeSearch.from_model(model, vectors, sqlite_store)
        assert search.build([original])
        context = search.search("Synthetic", max_results=1)
    else:
        search = ChunkingService(model)
        assert search.build([original], sqlite_store=sqlite_store)
        context = search.search_chunks("Synthetic", max_results=1, threshold=-1)
    sqlite_store.upsert_many([_make_doc("d1", original.title, "Replacement synthetic body")])

    result = sessions.commit_assistant_turn(
        session.id,
        user_content="Synthetic question",
        assistant_content="Synthetic answer [Note #1]",
        citations=[
            {
                "note_number": 1,
                "note_id": "d1",
                "note_title": original.title,
            }
        ],
        context_notes=context,
    )

    assert result["citations"][0]["source_status"] == "changed"
    assert result["citations"][0]["cited_content_hash"] == original.content_hash
    saved = sessions.load_session(session.id)
    assert saved.messages[-1].citations[0].source_status == "changed"
    assert saved.context_notes[0]["source_status"] == "changed"
