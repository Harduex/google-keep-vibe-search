"""Generated attachment bytes never depend on personal exports."""

import pytest

from app.domain import attachments_to_api
from app.ingest import IngestService
from tests.test_replacement_import import library as library_fixture
from tests.test_replacement_import import note, snapshot

library = library_fixture


def test_original_bytes_deduplicate_and_survive_source_removal(tmp_path, library):
    payload = b"synthetic attachment" * 100000
    folder = snapshot(
        tmp_path,
        "source",
        {
            "a.json": note(
                attachments=[dict(filePath="photo.bin", mimetype="application/octet-stream")]
            ),
            "b.json": note(
                created=1700000000000003,
                attachments=[dict(filePath="photo.bin", mimetype="application/octet-stream")],
            ),
        },
    )
    (folder / "photo.bin").write_bytes(payload)
    service = IngestService(library, None, None)
    added = service.ingest("keep", "keep-takeout", folder).added
    attachments = library.get(added[0].id).attachments
    assert getattr(attachments[0], "id", ""), "opaque attachment identity missing"
    aid = attachments[0].id
    assert library.attachment_info(aid)["byte_size"] == len(payload)
    (folder / "photo.bin").unlink()
    assert b"".join(library.iter_attachment(aid)) == payload
    assert library._conn().execute("SELECT count(*) FROM attachment_payloads").fetchone()[0] == 1
    api = attachments_to_api(attachments)[0]
    assert api["url"] == f"/api/attachments/{aid}"
    assert api["filePath"] == aid


@pytest.mark.parametrize("path", ["../outside.bin", "missing.bin"])
def test_invalid_attachment_rolls_back_entire_import(tmp_path, library, path):
    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    second = snapshot(
        tmp_path, "second", {"a.json": note("Edited", attachments=[dict(filePath=path)])}
    )
    (tmp_path / "outside.bin").write_bytes(b"outside")
    with pytest.raises((ValueError, OSError)):
        service.ingest("keep", "keep-takeout", second)
    assert library.get(original.id).body == "Invented body"
    assert len(library.list_imports()) == 1


def test_image_only_update_keeps_attachment_id(tmp_path, library):
    service = IngestService(library, None, None)
    folder = snapshot(tmp_path, "source", {"a.json": note(attachments=[dict(filePath="p.bin")])})
    (folder / "p.bin").write_bytes(b"first")
    original = service.ingest("keep", "keep-takeout", folder).added[0]
    before = library.get(original.id).attachments[0]
    (folder / "p.bin").write_bytes(b"second")
    change = service.ingest("keep", "keep-takeout", folder)
    assert len(getattr(change, "attachments_updated", [])) == 1
    assert not change.updated
    after = library.get(original.id).attachments[0]
    assert after.id == before.id
    assert b"".join(library.iter_attachment(after.id)) == b"second"


def test_metadata_and_image_refresh_reuse_text_vectors(tmp_path, library):
    from app.store import VectorStore
    from tests.test_ingest import FakeEmbedder

    vectors = VectorStore(tmp_path / "vectors", dim=16)
    embedder = FakeEmbedder()
    service = IngestService(library, vectors, embedder)
    folder = snapshot(
        tmp_path, "source", {"a.json": note(isPinned=False, attachments=[dict(filePath="p.bin")])}
    )
    (folder / "p.bin").write_bytes(b"first")
    try:
        service.ingest("keep", "keep-takeout", folder)
        assert embedder.embedded_count == 1
        embedder.calls.clear()
        import json

        payload = note(isPinned=True, attachments=[dict(filePath="p.bin")])
        (folder / "a.json").write_text(json.dumps(payload))
        (folder / "p.bin").write_bytes(b"second")
        change = service.ingest("keep", "keep-takeout", folder)
        assert len(change.metadata_updated) == len(change.attachments_updated) == 1
        assert embedder.embedded_count == 0
        again = service.ingest("keep", "keep-takeout", folder)
        assert len(again.unchanged) == 1
        assert embedder.embedded_count == 0
    finally:
        vectors.close()


def test_conflict_attachment_can_be_resolved_without_export(tmp_path, library):
    import shutil

    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    second = snapshot(
        tmp_path, "second", {"b.json": note("Changed", attachments=[dict(filePath="p.bin")])}
    )
    (second / "p.bin").write_bytes(b"invented-conflict-payload")
    change = service.ingest("keep", "keep-takeout", second)
    assert len(change.ambiguous) == 1
    conflict_id = library.list_import_conflicts()[0]["id"]
    shutil.rmtree(second)
    library.resolve_import_conflict(conflict_id, "resolve_match", original.id)
    attachment_id = library.get(original.id).attachments[0].id
    assert b"".join(library.iter_attachment(attachment_id)) == b"invented-conflict-payload"


def test_stream_keeps_captured_payload_when_attachment_is_replaced(tmp_path, library):
    service = IngestService(library, None, None)
    folder = snapshot(tmp_path, "source", {"a.json": note(attachments=[dict(filePath="p.bin")])})
    (folder / "p.bin").write_bytes(b"first" * 100000)
    original = service.ingest("keep", "keep-takeout", folder).added[0]
    attachment_id = library.get(original.id).attachments[0].id
    info = library.attachment_info(attachment_id)
    stream = library.iter_attachment(attachment_id, chunk_size=10000, info=info)
    (folder / "p.bin").write_bytes(b"replacement")
    service.ingest("keep", "keep-takeout", folder)
    chunks = list(stream)
    assert max(map(len, chunks)) == 10000
    assert b"".join(chunks) == b"first" * 100000


def test_api_attachment_fallback_never_exposes_source_path():
    from app.domain import Attachment

    result = attachments_to_api([Attachment(path="private/nested/picture.bin")])[0]
    assert result["filePath"] == "picture.bin"
    assert result["originalName"] == "picture.bin"


def test_symlink_attachment_escape_aborts_import(tmp_path, library):
    service = IngestService(library, None, None)
    folder = snapshot(tmp_path, "source", {"a.json": note(attachments=[dict(filePath="link.bin")])})
    target = tmp_path / "outside.bin"
    target.write_bytes(b"synthetic outside")
    try:
        (folder / "link.bin").symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(ValueError):
        service.ingest("keep", "keep-takeout", folder)
    assert library.list_ids("keep") == []
    assert library.list_imports() == []


def test_unreadable_attachment_preserves_committed_state(tmp_path, library, monkeypatch):
    from pathlib import Path

    service = IngestService(library, None, None)
    first = snapshot(tmp_path, "first", {"a.json": note()})
    original = service.ingest("keep", "keep-takeout", first).added[0]
    second = snapshot(
        tmp_path, "second", {"a.json": note("Changed", attachments=[dict(filePath="p.bin")])}
    )
    target = second / "p.bin"
    target.write_bytes(b"synthetic inaccessible")
    original_open = Path.open

    def fail_synthetic_attachment(path, *args, **kwargs):
        if path == target.resolve():
            raise PermissionError("synthetic attachment inaccessible")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_synthetic_attachment)
    with pytest.raises(PermissionError):
        service.ingest("keep", "keep-takeout", second)
    assert library.get(original.id).body == "Invented body"
    assert len(library.list_imports()) == 1
