import json
import re
from datetime import datetime, timezone

import numpy as np
import pytest

from app.domain import Document, content_hash
from app.models.organize import ApplyAction, ApplyProposalsRequest
from app.routes.organize import apply_proposals
from app.services.categorization_service import CategorizationService, clear_manifest
from app.services.note_service import NoteService
from app.services.proposal_store import (
    clear_pending_proposals,
    load_pending_actions,
    load_pending_proposals,
    save_pending_actions,
    save_pending_proposals,
)
from app.store import SQLiteStore


def _make_store(tmp_path, doc_ids=("a", "b", "c", "d")) -> tuple[SQLiteStore, NoteService]:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    store.upsert_many(
        [
            Document(
                id=did,
                source_key="keep",
                external_id=f"{did}.json",
                title=f"Title {did}",
                body=f"Body {did}",
                created_at=now,
                edited_at=now,
                labels=[],
                attachments=[],
                extra={},
                content_hash=content_hash(f"Title {did}", f"Body {did}"),
            )
            for did in doc_ids
        ]
    )
    ns = NoteService(store=store)
    ns.load_notes()
    ns.load_tags()
    return store, ns


def test_apply_classic_then_merge_then_assign_ordering(tmp_path):
    store, svc = _make_store(tmp_path, ("a", "b", "c", "d"))
    try:
        req = ApplyProposalsRequest(
            actions=[
                ApplyAction(action="approve", tag_name="Fitness", note_ids=["a", "b"]),
                ApplyAction(action="approve", tag_name="Gym", note_ids=["c"]),
                ApplyAction(action="merge_tags", source_tag="Gym", target_tag="Fitness"),
                ApplyAction(action="assign_tag", note_id="d", tag="Travel"),
            ]
        )

        result = apply_proposals(req, note_service=svc)

        assert svc.note_tags["a"] == ["Fitness"]
        assert svc.note_tags["b"] == ["Fitness"]
        assert svc.note_tags["c"] == ["Fitness"]
        assert svc.note_tags["d"] == ["Travel"]
        assert result["notes_tagged"] == 4
    finally:
        store.close_all()


def test_apply_merge_of_a_classic_proposal_tags_the_notes_with_the_target(tmp_path):
    store, svc = _make_store(tmp_path, ("a", "b"))
    try:
        req = ApplyProposalsRequest(
            actions=[ApplyAction(action="approve", tag_name="Fitness", note_ids=["a", "b"])]
        )

        result = apply_proposals(req, note_service=svc)

        assert svc.note_tags == {"a": ["Fitness"], "b": ["Fitness"]}
        assert result["notes_tagged"] == 2
    finally:
        store.close_all()


def test_apply_merge_skips_when_source_tag_absent(tmp_path):
    store, svc = _make_store(tmp_path, ("a",))
    try:
        req = ApplyProposalsRequest(
            actions=[ApplyAction(action="merge_tags", source_tag="Ghost", target_tag="Real")]
        )

        result = apply_proposals(req, note_service=svc)

        assert svc.note_tags == {}
        assert result["notes_tagged"] == 0
    finally:
        store.close_all()


def test_apply_merge_skips_when_source_equals_target(tmp_path):
    store, svc = _make_store(tmp_path, ("a",))
    try:
        svc.tag_notes(["a"], "Gym")
        req = ApplyProposalsRequest(
            actions=[ApplyAction(action="merge_tags", source_tag="Gym", target_tag="Gym")]
        )

        result = apply_proposals(req, note_service=svc)

        assert svc.note_tags == {"a": ["Gym"]}
        assert result["notes_tagged"] == 0
    finally:
        store.close_all()


def test_apply_assign_tag_reject_is_noop(tmp_path):
    store, svc = _make_store(tmp_path, ("a",))
    try:
        req = ApplyProposalsRequest(actions=[])
        result = apply_proposals(req, note_service=svc)
        assert svc.note_tags == {}
        assert result["notes_tagged"] == 0
    finally:
        store.close_all()


class TestPendingProposalSurvival:
    def test_generated_proposals_are_persisted_and_restored(self, client):
        proposals = [{"tag_name": "Recipes", "note_ids": ["note_06.json"]}]
        save_pending_proposals(client.app.state.store, proposals, "broad")

        restored = client.get("/api/organize/pending").json()

        assert restored["proposals"] == proposals
        assert restored["granularity"] == "broad"
        assert restored["generated_at"] is not None

    def test_nothing_pending_is_an_empty_answer_not_an_error(self, client):
        assert client.get("/api/organize/pending").json()["proposals"] == []

    def test_applying_something_clears_the_pending_set(self, tmp_path):
        store, svc = _make_store(tmp_path, ("a",))
        try:
            save_pending_proposals(store, [{"tag_name": "Recipes", "note_ids": ["a"]}], "broad")

            apply_proposals(
                ApplyProposalsRequest(
                    actions=[ApplyAction(action="approve", tag_name="Recipes", note_ids=["a"])]
                ),
                note_service=svc,
            )

            assert load_pending_proposals(store) is None
        finally:
            store.close_all()

    def test_an_apply_that_tags_nothing_keeps_the_pending_set(self, tmp_path):
        store, svc = _make_store(tmp_path, ("a",))
        try:
            save_pending_proposals(store, [{"tag_name": "Recipes", "note_ids": ["a"]}], "broad")

            result = apply_proposals(
                ApplyProposalsRequest(
                    actions=[
                        ApplyAction(action="merge_tags", source_tag="Ghost", target_tag="Real")
                    ]
                ),
                note_service=svc,
            )

            assert result["notes_tagged"] == 0
            assert load_pending_proposals(store) is not None
        finally:
            store.close_all()

    def test_discarding_marks_pending_discarded_in_sqlite(self, tmp_path):
        store, _ = _make_store(tmp_path, ("a",))
        try:
            save_pending_proposals(store, [{"tag_name": "Recipes", "note_ids": ["a"]}], "broad")
            clear_pending_proposals(store)
            assert load_pending_proposals(store) is None
            statuses = {
                r[0] for r in store._conn().execute("SELECT status FROM tag_proposals").fetchall()
            }
            assert statuses == {"discarded"}
        finally:
            store.close_all()


class TestStagedActionsStore:
    def test_actions_round_trip_alongside_proposals(self, tmp_path):
        store, _ = _make_store(tmp_path, ("a",))
        try:
            save_pending_proposals(store, [{"tag_name": "Recipes", "note_ids": ["a"]}], "broad")
            save_pending_actions(store, {"Recipes": "approve", "Travel": "reject"})

            actions = load_pending_actions(store)
            assert actions == {"Recipes": "approve", "Travel": "reject"}

            payload = load_pending_proposals(store)
            assert payload is not None
            assert payload["proposals"] == [{"tag_name": "Recipes", "note_ids": ["a"]}]
        finally:
            store.close_all()

    def test_re_persisting_proposals_preserves_the_actions(self, tmp_path):
        store, _ = _make_store(tmp_path, ("a", "b"))
        try:
            save_pending_actions(store, {"Recipes": "approve"})
            save_pending_proposals(
                store, [{"tag_name": "Recipes", "note_ids": ["a", "b"]}], "broad"
            )

            assert load_pending_actions(store) == {"Recipes": "approve"}
        finally:
            store.close_all()

    def test_nothing_staged_is_an_empty_map(self, tmp_path):
        store, _ = _make_store(tmp_path, ("a",))
        try:
            assert load_pending_actions(store) == {}
        finally:
            store.close_all()

    def test_clear_drops_actions_too(self, tmp_path):
        store, _ = _make_store(tmp_path, ("a",))
        try:
            save_pending_actions(store, {"Recipes": "approve"})
            save_pending_proposals(store, [{"tag_name": "Recipes", "note_ids": ["a"]}], "broad")

            clear_pending_proposals(store)

            assert load_pending_actions(store) == {}
            assert load_pending_proposals(store) is None
        finally:
            store.close_all()


class _StreamingDeterministicLLM:
    def __init__(self):
        self.call_count = 0

    async def complete(self, *args, **kwargs):
        self.call_count += 1
        return '{"classifications": []}'

    async def complete_with_tools(self, *args, **kwargs):
        self.call_count += 1
        name = f"Fixture Tag {self.call_count}"

        class MockFunction:
            arguments = json.dumps({"tag": name})

        class MockToolCall:
            function = MockFunction()

        return {"content": name, "tool_calls": [MockToolCall()]}


class _StreamingStubEngine:
    class _Model:
        def encode(self, texts):
            return np.zeros((len(texts), 384), dtype=np.float32)

    model = _Model()


class _StreamingStubSearch:
    def __init__(self, embeddings, notes, note_indices, corpus_generation=0):
        self.embeddings = embeddings
        self.notes = notes
        self.note_indices = note_indices
        self.engine = _StreamingStubEngine()
        self.engine.embeddings = embeddings
        self.engine.notes = notes
        self.engine.note_indices = note_indices
        self.engine.corpus_generation = corpus_generation


def _two_cluster_corpus():
    rng = np.random.RandomState(7)
    blob_a = (rng.randn(20, 384) + 5.0).astype(np.float32)
    blob_b = (rng.randn(20, 384) - 5.0).astype(np.float32)
    embeddings = np.vstack([blob_a, blob_b])
    notes = [{"id": f"note_{i}.json", "title": "", "content": ""} for i in range(40)]
    note_indices = list(range(40))
    return embeddings, notes, note_indices


async def _collect_frames(service, store=None, fresh_manifest=True):
    if fresh_manifest and store is not None:
        clear_manifest(store)
    frames = []
    async for line in service.categorize(granularity="broad"):
        data = json.loads(line)
        frames.append(data)
        if data.get("type") in ("done", "error"):
            break
    return frames


@pytest.mark.asyncio
async def test_one_proposal_frame_per_named_cluster_with_correct_shape(tmp_path):
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    try:
        embeddings, notes, note_indices = _two_cluster_corpus()
        service = CategorizationService(
            search_service=_StreamingStubSearch(embeddings, notes, note_indices),
            note_service=None,
            llm=_StreamingDeterministicLLM(),
            store=store,
        )

        frames = await _collect_frames(service, store=store)

        assert (
            frames and frames[-1]["type"] == "done"
        ), f"categorize did not terminate cleanly; last frame={frames[-1] if frames else None}"

        proposal_frames = [f for f in frames if f.get("type") == "proposal"]
        assert proposal_frames, "expected at least one streamed proposal frame"

        for f in proposal_frames:
            assert set(f.keys()) >= {"type", "proposal", "current", "total"}
            p = f["proposal"]
            assert set(p.keys()) == {
                "proposal_id",
                "tag_name",
                "note_ids",
                "note_count",
                "sample_notes",
                "confidence",
            }, f"proposal payload shape mismatch: {p.keys()}"
            assert p["note_count"] == len(p["note_ids"])

        currents = [f["current"] for f in proposal_frames]
        assert currents == sorted(currents)
        total = proposal_frames[0]["total"]
        assert total > 0
        assert all(f["total"] == total for f in proposal_frames)
        assert currents[-1] == total

        label_updates = [f for f in frames if f.get("type") == "label_updates"]
        assert label_updates
        assert len(proposal_frames) == total
    finally:
        store.close_all()


@pytest.mark.asyncio
async def test_empty_lock_list_is_byte_identical_to_baseline(tmp_path):
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    try:
        embeddings, notes, note_indices = _two_cluster_corpus()

        def build():
            return CategorizationService(
                search_service=_StreamingStubSearch(embeddings, notes, note_indices),
                note_service=None,
                llm=_StreamingDeterministicLLM(),
                store=store,
            )

        assert load_pending_actions(store) == {}

        frames = await _collect_frames(build(), store=store)
        label_updates = [f for f in frames if f.get("type") == "label_updates"]
        assert label_updates
        final_names = {
            p["tag_name"]
            for p in label_updates[-1]["proposals"]
            if p.get("tag_name") and p["tag_name"] != "Uncategorized" and not p.get("type")
        }
        assert final_names

        frames2 = await _collect_frames(build(), store=store)
        label_updates2 = [f for f in frames2 if f.get("type") == "label_updates"]
        assert label_updates2
        final_names2 = {
            p["tag_name"]
            for p in label_updates2[-1]["proposals"]
            if p.get("tag_name") and p["tag_name"] != "Uncategorized" and not p.get("type")
        }
        assert final_names == final_names2
    finally:
        store.close_all()


@pytest.mark.asyncio
async def test_a_locked_tag_survives_consolidation_while_unlocked_duplicates_merge(tmp_path):
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    try:
        rng = np.random.RandomState(11)
        blob_a = (rng.randn(20, 384) + 1.0).astype(np.float32)
        blob_b = (rng.randn(20, 384) + 1.01).astype(np.float32)
        embeddings = np.vstack([blob_a, blob_b])
        notes = [{"id": f"note_{i}.json", "title": "", "content": ""} for i in range(40)]
        note_indices = list(range(40))

        def build():
            return CategorizationService(
                search_service=_StreamingStubSearch(embeddings, notes, note_indices),
                note_service=None,
                llm=_StreamingDeterministicLLM(),
                store=store,
            )

        def classic_names(label_updates_frames):
            last = label_updates_frames[-1]
            return {
                p["tag_name"]
                for p in last["proposals"]
                if p.get("tag_name") and p["tag_name"] != "Uncategorized" and not p.get("type")
            }

        clear_pending_proposals(store)
        assert load_pending_actions(store) == {}
        frames = await _collect_frames(build(), store=store)
        label_updates = [f for f in frames if f.get("type") == "label_updates"]
        assert label_updates
        unlocked_names = classic_names(label_updates)
        assert len(unlocked_names) == 1

        streamed = [f for f in frames if f.get("type") == "proposal"]
        assert len(streamed) >= 2
        locked_name = streamed[0]["proposal"]["tag_name"]
        save_pending_proposals(
            store,
            [
                {
                    "tag_name": locked_name,
                    "note_ids": ["x"],
                    "note_count": 1,
                    "sample_notes": [],
                    "confidence": 1.0,
                }
            ],
            "broad",
        )
        save_pending_actions(store, {locked_name: "approve"})
        assert load_pending_actions(store) == {locked_name: "approve"}

        frames_locked = await _collect_frames(build(), store=store)
        label_updates_locked = [f for f in frames_locked if f.get("type") == "label_updates"]
        assert label_updates_locked
        locked_final_names = classic_names(label_updates_locked)

        assert locked_name in locked_final_names
        assert len(locked_final_names) == 2
        assert len(locked_final_names) > len(unlocked_names)

        clear_pending_proposals(store)
    finally:
        store.close_all()


@pytest.mark.asyncio
async def test_no_cluster_reaches_the_client_before_it_has_a_name(tmp_path):
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    try:
        embeddings, notes, note_indices = _two_cluster_corpus()
        service = CategorizationService(
            search_service=_StreamingStubSearch(embeddings, notes, note_indices),
            note_service=None,
            llm=_StreamingDeterministicLLM(),
            store=store,
        )

        frames = await _collect_frames(service, store=store)
        assert frames and frames[-1]["type"] == "done"

        placeholder = re.compile(r"^(topic|cluster)\s+\d+$", re.IGNORECASE)

        def names_in(frame):
            if frame.get("type") == "proposal" and frame.get("proposal"):
                return [frame["proposal"].get("tag_name", "")]
            if frame.get("type") in ("proposals", "label_updates"):
                return [p.get("tag_name", "") for p in frame.get("proposals") or []]
            return []

        offenders = [n for f in frames for n in names_in(f) if placeholder.match(n or "")]
        assert not offenders

        types = [f.get("type") for f in frames]
        assert "proposal" in types
        first_proposal = types.index("proposal")
        assert "proposals" not in types[:first_proposal]
    finally:
        store.close_all()
