"""Synthetic replacement-export acceptance through the production importer."""

import json

import pytest

from app.ingest import IngestService
from app.store import SQLiteStore


def snapshot(root, name, notes):
    folder = root / name
    folder.mkdir()
    for filename, payload in notes.items():
        (folder / filename).write_text(json.dumps(payload), encoding="utf-8")
    return folder


def note(text="Invented body", created=1700000000000001, **extra):
    return dict(
        title="Synthetic title",
        textContent=text,
        createdTimestampUsec=created,
        userEditedTimestampUsec=1700000000000002,
        **extra,
    )


@pytest.fixture
def library(tmp_path):
    store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
    yield store
    store.close_all()


def test_rename_and_edit_keep_identity_and_pin(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"old.json": note(id="synthetic-native", isPinned=True)})
    second = snapshot(
        tmp_path,
        "second",
        {"renamed.json": note("Edited invented body", id="synthetic-native", isPinned=True)},
    )
    original = service.ingest("keep", "keep-takeout", first).added[0]
    changed = service.ingest("keep", "keep-takeout", second)
    assert [d.id for d in changed.updated] == [original.id]
    assert not changed.added and not changed.removed
    assert library.get(original.id).extra["isPinned"] is True
    again = service.ingest("keep", "keep-takeout", second)
    assert again.unchanged == [original.id]


def test_metadata_refresh_is_independent_of_text(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note(isPinned=False)})
    second = snapshot(tmp_path, "second", {"a.json": note(isPinned=True)})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    changed = service.ingest("keep", "keep-takeout", second)
    assert len(getattr(changed, "metadata_updated", [])) == 1
    assert not changed.updated
    assert library.get(original.id).extra["isPinned"] is True


def test_ambiguous_timestamp_collision_preserves_live_documents(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note(), "b.json": note()})
    second = snapshot(tmp_path, "second", {"c.json": note(), "d.json": note()})
    service.ingest("keep", "keep-takeout", first)
    ids = library.list_ids("keep")
    changed = service.ingest("keep", "keep-takeout", second)
    assert len(getattr(changed, "ambiguous", [])) == 2
    assert library.list_ids("keep") == ids
    assert len(library.list_import_conflicts()) == 2
    service.ingest("keep", "keep-takeout", second)
    assert len(library.list_import_conflicts()) == 2


def test_reused_filename_does_not_overwrite_original(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    second = snapshot(tmp_path, "second", {"a.json": note("Different", created=1700000000000099)})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    changed = service.ingest("keep", "keep-takeout", second)
    assert len(getattr(changed, "ambiguous", [])) == 1
    assert library.get(original.id).body == "Invented body"
    assert library.get(original.id).deleted_at is None


def test_unavailable_source_does_not_remove_documents(tmp_path, library):
    service = IngestService(library, None, None)
    folder = snapshot(tmp_path, "first", {"a.json": note()})
    service.ingest("keep", "keep-takeout", folder)
    with pytest.raises(FileNotFoundError):
        service.ingest("keep", "keep-takeout", tmp_path / "absent")
    assert len(library.list_ids("keep")) == 1


def test_equal_text_new_note_with_distinct_timestamp_is_distinct(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    second = snapshot(
        tmp_path, "second", {"a.json": note(), "b.json": note(created=1700000000000099)}
    )
    original = service.ingest("keep", "keep-takeout", first).added[0]
    changed = service.ingest("keep", "keep-takeout", second)
    assert len(changed.added) == 1
    assert changed.unchanged == [original.id]
    assert not changed.ambiguous


def test_rename_and_edit_without_native_id_is_ambiguous(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    second = snapshot(tmp_path, "second", {"b.json": note("Changed")})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    changed = service.ingest("keep", "keep-takeout", second)
    assert len(changed.ambiguous) == 1
    assert library.get(original.id).body == "Invented body"
    assert not changed.removed


def test_unchanged_rename_retains_tags_and_citations(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    second = snapshot(tmp_path, "second", {"b.json": note()})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    library.set_tags(original.id, ["Synthetic tag"])
    conn = library._conn()
    conn.execute("INSERT INTO chat_sessions VALUES ('session','Synthetic','now','now')")
    conn.execute(
        "INSERT INTO chat_messages VALUES ('message','session',0,'assistant','Invented','complete','now')"
    )
    conn.execute(
        "INSERT INTO message_citations(message_id,display_ordinal,doc_id,cited_content_hash) VALUES ('message',1,?,?)",
        (original.id, original.content_hash),
    )
    change = service.ingest("keep", "keep-takeout", second)
    assert change.unchanged == [original.id]
    assert library.get_tags(original.id) == ["Synthetic tag"]
    assert conn.execute("SELECT doc_id FROM message_citations").fetchone()[0] == original.id
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("created", [None, 1700000000000001])
def test_ambiguous_review_resolves_match_idempotently(tmp_path, library, created):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note(created=created)})
    second = snapshot(tmp_path, "second", {"b.json": note("Changed", created=created)})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    service.ingest("keep", "keep-takeout", second)
    conflict = library.list_import_conflicts()[0]
    service.ingest("keep", "keep-takeout", second)
    result = library.resolve_import_conflict(conflict["id"], "resolve_match", original.id)
    assert library.get(original.id).body == "Changed"
    assert result == library.resolve_import_conflict(conflict["id"], "resolve_match", original.id)
    assert library.list_import_conflicts() == []
    assert service.ingest("keep", "keep-takeout", second).unchanged == [original.id]


@pytest.mark.parametrize("action", ["resolve_new", "dismiss"])
def test_review_new_or_dismiss_is_idempotent(tmp_path, library, action):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    second = snapshot(tmp_path, "second", {"a.json": note("Different", created=1700000000000099)})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    service.ingest("keep", "keep-takeout", second)
    conflict = library.list_import_conflicts()[0]
    result = library.resolve_import_conflict(conflict["id"], action)
    assert result == library.resolve_import_conflict(conflict["id"], action)
    assert library.get(original.id).body == "Invented body"
    assert len(library.list_ids("keep")) == (2 if action == "resolve_new" else 1)


def test_colliding_timestamp_with_same_filenames_keeps_distinct_notes(tmp_path, library):
    service = IngestService(library, None, None)
    payloads = {"a.json": note(), "b.json": note()}
    first = snapshot(tmp_path, "first", payloads)
    second = snapshot(tmp_path, "second", payloads)
    service.ingest("keep", "keep-takeout", first)
    change = service.ingest("keep", "keep-takeout", second)
    assert len(change.unchanged) == 2
    assert not change.ambiguous


def test_markdown_edit_uses_observed_filename(tmp_path, library):
    folder = tmp_path / "markdown"
    folder.mkdir()
    (folder / "a.md").write_text("# Invented\nFirst")
    service = IngestService(library, None, None)
    original = service.ingest("markdown", "markdown-dir", folder).added[0]
    (folder / "a.md").write_text("# Invented\nChanged")
    change = service.ingest("markdown", "markdown-dir", folder)
    assert [d.id for d in change.updated] == [original.id]
    assert service.ingest("markdown", "markdown-dir", folder).unchanged == [original.id]


def test_import_http_counts_and_conflict_decisions_are_atomic(tmp_path, library):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routes import imports

    first = snapshot(tmp_path, "first", {"a.json": note()})
    second = snapshot(tmp_path, "second", {"a.json": note("Different", created=1700000000000099)})
    IngestService(library, None, None).ingest("keep", "keep-takeout", first)
    app = FastAPI()
    app.state.store = library
    app.state.vectors = {}
    app.state.embedder = object()
    app.include_router(imports.router)
    with TestClient(app) as client:
        response = client.post(
            "/api/imports", json=dict(source_key="keep", importer="keep-takeout", path=str(second))
        )
        assert response.status_code == 200
        assert response.json()["counts"].get("ambiguous") == 1
        assert len(library.list_imports()) == 2
        conflicts = client.get("/api/imports/conflicts")
        assert conflicts.status_code == 200
        conflict_id = conflicts.json()["conflicts"][0]["id"]
        response = client.post(
            f"/api/imports/conflicts/{conflict_id}/resolve", json={"action": "dismiss"}
        )
        assert response.status_code == 200
        assert client.get("/api/imports/conflicts").json()["conflicts"] == []


def test_native_match_takes_precedence_over_reused_filename(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note(id="stable-native")})
    second = snapshot(
        tmp_path,
        "second",
        {
            "renamed.json": note("Edited", id="stable-native"),
            "a.json": note("New unrelated", created=1700000000000099),
        },
    )
    original = service.ingest("keep", "keep-takeout", first).added[0]
    changed = service.ingest("keep", "keep-takeout", second)
    assert [doc.id for doc in changed.updated] == [original.id]
    assert library.get(original.id).body == "Edited"
    assert len(changed.ambiguous) == 1


def test_markdown_new_filename_is_added(tmp_path, library):
    folder = tmp_path / "markdown"
    folder.mkdir()
    (folder / "a.md").write_text("# Invented\nFirst")
    service = IngestService(library, None, None)
    service.ingest("markdown", "markdown-dir", folder)
    (folder / "b.md").write_text("# Another\nSecond")
    change = service.ingest("markdown", "markdown-dir", folder)
    assert len(change.added) == 1
    assert len(change.unchanged) == 1
    assert not change.ambiguous


def test_colliding_timestamp_filename_content_swap_stays_unresolved(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note("A"), "b.json": note("B")})
    second = snapshot(tmp_path, "second", {"a.json": note("B"), "b.json": note("A")})
    service.ingest("keep", "keep-takeout", first)
    before = {doc.id: doc.body for doc in library.get_many(library.list_ids("keep"))}
    change = service.ingest("keep", "keep-takeout", second)
    assert len(change.ambiguous) == 2
    assert {doc.id: doc.body for doc in library.get_many(library.list_ids("keep"))} == before
    assert not change.removed


def test_global_bijection_resolves_rename_after_exact_anchor(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note(), "b.json": note()})
    second = snapshot(tmp_path, "second", {"a.json": note(), "c.json": note()})
    service.ingest("keep", "keep-takeout", first)
    previous_ids = set(library.list_ids("keep"))
    change = service.ingest("keep", "keep-takeout", second)
    assert set(change.unchanged) == previous_ids
    assert not change.ambiguous


def test_historical_filename_does_not_override_conflicting_content_evidence(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note("A"), "c.json": note("B")})
    second = snapshot(tmp_path, "second", {"b.json": note("A"), "c.json": note("B")})
    third = snapshot(tmp_path, "third", {"a.json": note("B")})
    service.ingest("keep", "keep-takeout", first)
    service.ingest("keep", "keep-takeout", second)
    previous_ids = set(library.list_ids("keep"))
    change = service.ingest("keep", "keep-takeout", third)
    assert len(change.ambiguous) == 1
    assert set(library.list_ids("keep")) == previous_ids
    assert not change.removed


@pytest.mark.parametrize("importer", ["keep-takeout", "markdown-dir"])
def test_directory_scan_failure_preserves_committed_snapshot(
    tmp_path, library, monkeypatch, importer
):
    import os

    folder = tmp_path / "source"
    folder.mkdir()
    if importer == "keep-takeout":
        (folder / "a.json").write_text(json.dumps(note()))
    else:
        (folder / "a.md").write_text("# Invented\nSynthetic source")
    service = IngestService(library, None, None)
    original = service.ingest("source", importer, folder).added[0]
    original_scandir = os.scandir

    def failed_scan(path):
        if os.fspath(path) == os.fspath(folder):
            raise PermissionError("synthetic scan failure")
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", failed_scan)
    with pytest.raises(PermissionError):
        service.ingest("source", importer, folder)
    assert library.get(original.id).deleted_at is None
    assert len(library.list_imports()) == 1


def test_later_snapshot_invalidates_stale_conflict_decision(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note("Original")})
    second = snapshot(tmp_path, "second", {"b.json": note("Pending older edit")})
    third = snapshot(tmp_path, "third", {"a.json": note("Latest edit")})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    service.ingest("keep", "keep-takeout", second)
    conflict = library.list_import_conflicts()[0]
    service.ingest("keep", "keep-takeout", third)
    assert library.get(original.id).body == "Latest edit"
    with pytest.raises(ValueError):
        library.resolve_import_conflict(conflict["id"], "resolve_match", original.id)
    assert library.get(original.id).body == "Latest edit"


def test_conflicting_native_claims_cannot_be_overwritten_by_filename_fallback(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note("Original", id="native-X")})
    second = snapshot(
        tmp_path,
        "second",
        {
            "b.json": note("Claim one", id="native-X"),
            "c.json": note("Claim two", id="native-X"),
            "a.json": note("Filename fallback"),
        },
    )
    original = service.ingest("keep", "keep-takeout", first).added[0]
    change = service.ingest("keep", "keep-takeout", second)
    assert len(change.ambiguous) == 3
    assert library.get(original.id).body == "Original"
    assert library.get(original.id).source_native_id == "native-X"


def test_ambiguous_rename_edit_protects_candidate_from_filename_edit(tmp_path, library):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note("Original")})
    second = snapshot(
        tmp_path,
        "second",
        {
            "a.json": note("Filename edit"),
            "b.json": note("Possible renamed edit"),
        },
    )
    original = service.ingest("keep", "keep-takeout", first).added[0]
    change = service.ingest("keep", "keep-takeout", second)
    assert len(change.ambiguous) == 2
    assert library.get(original.id).body == "Original"


@pytest.mark.parametrize(
    "importer, filename, body",
    [("keep-takeout", "a.JSON", None), ("markdown-dir", "a.MD", "# Invented\nSynthetic body")],
)
def test_uppercase_source_extensions_are_imported_and_retained(
    tmp_path, library, importer, filename, body
):
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / filename).write_text(json.dumps(note()) if body is None else body)
    service = IngestService(library, None, None)
    change = service.ingest("source", importer, folder)
    assert len(change.added) == 1
    assert service.ingest("source", importer, folder).unchanged == [change.added[0].id]


def test_repeated_pending_payload_refreshes_current_candidate_set(tmp_path, library):
    from dataclasses import replace

    from app.domain import content_hash

    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note("Original")})
    second = snapshot(tmp_path, "second", {"b.json": note("Pending edit")})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    service.ingest("keep", "keep-takeout", second)
    candidate = replace(
        original,
        id="second-candidate",
        external_id="c.json",
        body="Another candidate",
        content_hash=content_hash(original.title, "Another candidate"),
    )
    library.upsert_many([candidate])
    service.ingest("keep", "keep-takeout", second)
    conflict = library.list_import_conflicts()[0]
    assert set(conflict["candidate_doc_ids"]) == {original.id, candidate.id}


def test_existing_note_without_timestamp_does_not_block_new_notes(tmp_path, library):
    no_ts = note("Existing without timestamp")
    no_ts.pop("createdTimestampUsec", None)
    first = snapshot(tmp_path, "first", {"a.json": no_ts})
    second = snapshot(
        tmp_path,
        "second",
        {
            "a.json": no_ts,
            "new.json": note("Brand new note"),
        },
    )
    service = IngestService(library, None, None)
    original = service.ingest("keep", "keep-takeout", first).added[0]
    change = service.ingest("keep", "keep-takeout", second)
    assert change.ambiguous == []
    assert original.id in change.unchanged
    assert len(change.added) == 1
    assert change.added[0].body == "Brand new note"


def test_new_note_without_timestamp_does_not_evict_matched_notes(tmp_path, library):
    new_no_ts = note("New note without timestamp")
    new_no_ts.pop("createdTimestampUsec", None)
    first = snapshot(tmp_path, "first", {"a.json": note("Original")})
    second = snapshot(
        tmp_path,
        "second",
        {
            "a.json": note("Edited body"),
            "new.json": new_no_ts,
        },
    )
    service = IngestService(library, None, None)
    original = service.ingest("keep", "keep-takeout", first).added[0]
    change = service.ingest("keep", "keep-takeout", second)
    assert change.ambiguous == []
    assert [d.id for d in change.updated] == [original.id]
    assert library.get(original.id).body == "Edited body"
    assert len(change.added) == 1
    assert change.added[0].body == "New note without timestamp"


@pytest.mark.parametrize("replacement", ["[]", "null", "42"])
def test_invalid_note_shape_preserves_committed_snapshot(tmp_path, library, replacement):
    service = IngestService(library, None, None)
    folder = snapshot(tmp_path, "source", {"a.json": note()})
    original = service.ingest("keep", "keep-takeout", folder).added[0]
    generation = library.corpus_generation()
    (folder / "a.json").write_text(replacement, encoding="utf-8")

    with pytest.raises(ValueError, match="source scan incomplete"):
        service.ingest("keep", "keep-takeout", folder)

    assert library.list_ids("keep") == [original.id]
    assert library.corpus_generation() == generation
    assert len(library.list_imports()) == 1
