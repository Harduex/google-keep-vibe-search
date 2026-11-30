"""Tests for unified SQLite derived state (vectors, chunks, images, tagging, entities, categorization).

All fixtures use invented synthetic notes and generated image bytes in disposable
temp directories. Zero real notes, exports, or caches are read or written.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
from pathlib import Path
from typing import List

import numpy as np
import pytest
import torch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import settings
from app.domain import ChangeSet, Document, content_hash
from app.image_processor import ImageProcessor
from app.ingest import IngestService
from app.routes import search as search_routes
from app.search import VibeSearch
from app.services.categorization_service import (
    CategorizationService,
    clear_manifest,
    load_manifest,
    save_manifest,
)
from app.services.chunking_service import ChunkingService
from app.services.entity_service import EntityService
from app.services.tagging import embed as tag_embed
from app.store import SQLiteStore
from app.store.vector_repo import SQLiteVectorStore


class CountingModel:
    """Deterministic stub encoder recording every encode() / embed() call."""

    def __init__(self, dim: int = 16):
        self.dim = dim
        self.calls: List[List[str]] = []

    def encode(self, texts, *args, **kwargs):
        self.calls.append(list(texts))
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            digest = hashlib.blake2s(text.encode("utf-8"), digest_size=self.dim).digest()
            vec = np.frombuffer(digest, dtype=np.uint8).astype(np.float32) / 255.0
            norm = float(np.linalg.norm(vec))
            out[i] = vec / norm if norm > 0 else vec
        return out

    def embed(self, texts: list[str]) -> np.ndarray:
        return self.encode(texts)

    def get_embedding_dimension(self) -> int:
        return self.dim

    @property
    def encode_count(self) -> int:
        return sum(len(batch) for batch in self.calls)


@pytest.fixture
def library(tmp_path: Path) -> SQLiteStore:
    store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
    yield store
    store.close_all()


def _keep_note(title: str, body: str, created: int = 1700000000000001, **extra) -> dict:
    return {
        "title": title,
        "textContent": body,
        "createdTimestampUsec": created,
        "userEditedTimestampUsec": created + 1,
        **extra,
    }


def _make_png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _sidecar_files(root: Path) -> list[str]:
    suffixes = (".npy", ".npz", ".meta.json", ".meta")
    names = {
        "entity_index.json",
        "tag_manifest.json",
        "llm_failures.log",
        "temp_search_image",
        "chunk_hash.json",
        "image_hashes.json",
    }
    found: list[str] = []
    for p in root.rglob("*"):
        if p.is_file() and (p.name in names or p.name.endswith(suffixes)):
            found.append(str(p.relative_to(root)))
    return found


def test_ingest_then_vibesearch_build_and_restart_zero_redundant_encodes(
    tmp_path: Path, library: SQLiteStore
):
    export = tmp_path / "keep_export"
    export.mkdir()
    (export / "n1.json").write_text(
        json.dumps(_keep_note("Alpha Topic", "Invented garden plan", created=1700000000000001)),
        encoding="utf-8",
    )
    (export / "n2.json").write_text(
        json.dumps(_keep_note("Beta Topic", "Invented pantry list", created=1700000000000002)),
        encoding="utf-8",
    )

    model = CountingModel(dim=16)
    note_vectors = SQLiteVectorStore(
        library,
        purpose="note",
        model_id="stub-minilm",
        preprocessing_version="note_v1",
        dim=16,
    )
    ingest = IngestService(library, note_vectors, model)
    cs = ingest.ingest("keep", "keep-takeout", export)
    assert len(cs.added) == 2
    assert model.encode_count == 2

    # First VibeSearch build after ingest: must reuse ingested vectors (0 encodes).
    model.calls.clear()
    docs = library.get_many(library.list_ids("keep"))
    engine = VibeSearch.from_model(model, vector_store=note_vectors, sqlite_store=library)
    assert engine.build(docs) is True
    assert model.encode_count == 0

    # Simulated restart with fresh VibeSearch instance: 0 encodes, search works.
    engine2 = VibeSearch.from_model(model, vector_store=note_vectors, sqlite_store=library)
    assert engine2.build(docs) is True
    assert model.encode_count == 0
    hits = engine2.search("garden plan")
    assert hits and hits[0]["title"] == "Alpha Topic"
    assert _sidecar_files(tmp_path) == []


def test_vibesearch_rejects_stale_worker_publish(library: SQLiteStore):
    model = CountingModel(dim=8)
    note_vectors = SQLiteVectorStore(
        library,
        purpose="note",
        model_id="stub-minilm",
        preprocessing_version="note_v1",
        dim=8,
    )
    doc = Document(
        external_id="n1.json",
        title="Synthetic",
        body="Worker test body",
        id="keep:n1",
        source_key="keep",
        content_hash=content_hash("Synthetic", "Worker test body"),
    )
    library.upsert_many([doc])
    stale_gen = library.corpus_generation()
    library.bump_corpus_generation()

    engine = VibeSearch.from_model(model, vector_store=note_vectors, sqlite_store=library)
    published = engine.build([doc], expected_generation=stale_gen)
    assert published is False
    assert library.get_index_state(VibeSearch.INDEX_NAME) is None


def test_chunk_persistence_reuse_and_no_npz_sidecars(tmp_path: Path, library: SQLiteStore):
    model = CountingModel(dim=8)
    chunk_vectors = SQLiteVectorStore(
        library,
        purpose="chunk",
        model_id="stub-minilm",
        preprocessing_version="chunk_v1",
        dim=8,
    )
    long_body = "\n\n".join(f"Paragraph {i}: " + ("synthetic " * 40) for i in range(4))
    d1 = Document(
        external_id="d1.json",
        title="Long Note One",
        body=long_body,
        id="keep:d1",
        source_key="keep",
        content_hash=content_hash("Long Note One", long_body),
    )
    d2 = Document(
        external_id="d2.json",
        title="Long Note Two",
        body=long_body,
        id="keep:d2",
        source_key="keep",
        content_hash=content_hash("Long Note Two", long_body),
    )
    library.upsert_many([d1, d2])

    svc1 = ChunkingService(model)
    assert svc1.build([d1, d2], vector_store=chunk_vectors, sqlite_store=library) is True
    first_encodes = model.encode_count
    assert first_encodes > 0

    rows = (
        library._conn()
        .execute("SELECT * FROM document_chunks ORDER BY doc_id, chunk_index")
        .fetchall()
    )
    assert len(rows) == len(svc1.chunks)
    assert all(r["chunking_version"] == ChunkingService.CHUNKING_VERSION for r in rows)

    # Fresh service at same corpus_generation reloads from SQLite with 0 encodes.
    model.calls.clear()
    svc2 = ChunkingService(model)
    assert svc2.build([d1, d2], vector_store=chunk_vectors, sqlite_store=library) is True
    assert model.encode_count == 0
    assert len(svc2.chunks) == len(svc1.chunks)

    # Removing d1 drops d1's chunks/refs while keeping d2's shared chunk vectors alive.
    library.soft_delete_many([d1.id])
    assert (
        svc2.apply(ChangeSet(removed=[d1]), vector_store=chunk_vectors, sqlite_store=library)
        is True
    )
    remaining_docs = {
        r["doc_id"]
        for r in library._conn().execute("SELECT doc_id FROM document_chunks").fetchall()
    }
    assert remaining_docs == {d2.id}
    assert chunk_vectors.size > 0
    assert _sidecar_files(tmp_path) == []


class _FakeCLIPModel:
    def __init__(self):
        self.image_calls = 0
        self.image_batch_sizes = []
        self.text_calls = 0
        self.visual = type("V", (), {"output_dim": 4})()

    def encode_image(self, tensor):
        self.image_calls += 1
        self.image_batch_sizes.append(len(tensor))
        # Deterministic embedding driven by mean pixel intensity.
        means = tensor.float().reshape(len(tensor), -1).mean(dim=1).cpu()
        return torch.stack(
            (means, 1.0 - means.abs(), torch.ones_like(means) * 0.5, torch.ones_like(means) * 0.25),
            dim=1,
        )

    def encode_text(self, tokens):
        self.text_calls += 1
        return torch.tensor([[1.0, 0.0, 0.5, 0.25]], dtype=torch.float32)


def _fake_image_processor(
    library: SQLiteStore, monkeypatch
) -> tuple[ImageProcessor, _FakeCLIPModel]:
    clip_model = _FakeCLIPModel()
    monkeypatch.setattr(
        "app.image_processor.clip.load",
        lambda *a, **kw: (
            clip_model,
            lambda img: torch.from_numpy(np.asarray(img, dtype=np.float32)),
        ),
    )
    monkeypatch.setattr(
        "app.image_processor.clip.tokenize",
        lambda texts: torch.zeros((len(texts), 4), dtype=torch.long),
    )
    monkeypatch.setenv("CLIP_DOWNLOAD_ROOT", str(library.path.parent))
    img_vectors = SQLiteVectorStore(
        library,
        purpose="image",
        model_id="clip:ViT-B/32",
        preprocessing_version="image_v1",
        dim=4,
    )
    proc = ImageProcessor(store=library, vector_store=img_vectors)
    return proc, clip_model


def test_image_processor_reads_sqlite_bytes_dedups_and_invalidates_by_digest(
    tmp_path: Path, library: SQLiteStore, monkeypatch, capsys
):
    import shutil

    export = tmp_path / "export"
    export.mkdir()
    img_bytes = _make_png_bytes((20, 40, 200))
    (export / "secret-source-photo.png").write_bytes(img_bytes)
    (export / "a.json").write_text(
        json.dumps(
            _keep_note(
                "Photo A",
                "Note A",
                created=1700000000000001,
                attachments=[{"filePath": "secret-source-photo.png", "mimetype": "image/png"}],
            )
        ),
        encoding="utf-8",
    )
    (export / "b.json").write_text(
        json.dumps(
            _keep_note(
                "Photo B",
                "Note B",
                created=1700000000000002,
                attachments=[{"filePath": "secret-source-photo.png", "mimetype": "image/png"}],
            )
        ),
        encoding="utf-8",
    )

    text_model = CountingModel(dim=8)
    note_vectors = SQLiteVectorStore(
        library, purpose="note", model_id="stub", preprocessing_version="note_v1", dim=8
    )
    ingest = IngestService(library, note_vectors, text_model)
    ingest.ingest("keep", "keep-takeout", export)

    # Delete source directory completely before processing images!
    shutil.rmtree(export)
    monkeypatch.setattr(settings, "google_keep_path", str(tmp_path / "missing_keep_dir"))

    proc, clip_model = _fake_image_processor(library, monkeypatch)
    docs = library.get_many(library.list_ids("keep"))
    from app.services.note_service import NoteService

    notes = [NoteService._doc_to_dict(d) for d in docs]
    embeddings = proc.process_note_images(notes)

    att_ids = [att["id"] for n in notes for att in n["attachments"]]
    assert len(att_ids) == 2
    assert set(embeddings.keys()) == set(att_ids)
    # Identical payload_digest across two attachments -> encoded only once and stored once.
    assert clip_model.image_calls == 1
    assert proc.vector_store.size == 1

    # Source filename must never appear in stdout/stderr (L3).
    captured = capsys.readouterr()
    assert "secret-source-photo" not in captured.out + captured.err

    # Now re-import with modified image bytes only (text unchanged):
    export2 = tmp_path / "export2"
    export2.mkdir()
    (export2 / "secret-source-photo.png").write_bytes(_make_png_bytes((220, 10, 10)))
    (export2 / "a.json").write_text(
        json.dumps(
            _keep_note(
                "Photo A",
                "Note A",
                created=1700000000000001,
                attachments=[{"filePath": "secret-source-photo.png", "mimetype": "image/png"}],
            )
        ),
        encoding="utf-8",
    )
    (export2 / "b.json").write_text(
        json.dumps(
            _keep_note(
                "Photo B",
                "Note B",
                created=1700000000000002,
                attachments=[{"filePath": "secret-source-photo.png", "mimetype": "image/png"}],
            )
        ),
        encoding="utf-8",
    )
    text_model.calls.clear()
    ingest.ingest("keep", "keep-takeout", export2)
    assert text_model.encode_count == 0

    docs2 = library.get_many(library.list_ids("keep"))
    notes2 = [NoteService._doc_to_dict(d) for d in docs2]
    proc.process_note_images(notes2)
    assert clip_model.image_calls == 2  # re-encoded once for the new payload digest
    assert _sidecar_files(tmp_path) == []


def test_vibe_search_from_model_preserves_image_vectors_and_pinned(
    tmp_path: Path, library: SQLiteStore, monkeypatch
):
    from app.search import VibeSearch
    from app.services.note_service import NoteService

    export = tmp_path / "export"
    export.mkdir()
    (export / "img.png").write_bytes(_make_png_bytes((30, 60, 90)))
    (export / "a.json").write_text(
        json.dumps(
            _keep_note(
                "Pinned Photo",
                "Body with image",
                created=1700000000000001,
                isPinned=True,
                attachments=[{"filePath": "img.png", "mimetype": "image/png"}],
            )
        ),
        encoding="utf-8",
    )

    text_model = CountingModel(dim=8)
    note_vectors = SQLiteVectorStore(
        library, purpose="note", model_id="stub", preprocessing_version="note_v1", dim=8
    )
    IngestService(library, note_vectors, text_model).ingest("keep", "keep-takeout", export)
    proc, clip_model = _fake_image_processor(library, monkeypatch)
    docs = library.get_many(library.list_ids("keep"))
    notes = [NoteService._doc_to_dict(d) for d in docs]
    proc.process_note_images(notes)
    assert clip_model.image_calls == 1

    monkeypatch.setattr(settings, "enable_image_search", True)
    gen = library.corpus_generation()
    engine = VibeSearch.from_model(text_model, vector_store=note_vectors, sqlite_store=library)
    assert engine.image_processor is not None
    assert engine.build(docs, expected_generation=gen) is True
    # Startup/reload via from_model + build must reuse existing CLIP image vectors without re-encoding.
    assert clip_model.image_calls == 1
    assert len(engine.image_processor.image_embeddings) == 1
    assert engine.notes[0]["pinned"] is True

    # Stale generation on _refresh_image_index must not overwrite newer image_index state.
    library.bump_corpus_generation()
    engine.image_processor.process_note_images([], expected_generation=gen)
    state = library.get_index_state(ImageProcessor.INDEX_NAME)
    assert state is not None and int(state["row_count"]) == 1


def test_image_search_upload_uses_memory_not_temp_file(tmp_path: Path, monkeypatch):
    class _StubSearchService:
        image_processor = object()

        def __init__(self):
            self.seen_bytes = None

        def search_by_image(self, image_file):
            self.seen_bytes = image_file.read()
            return [{"id": "n1", "matched_image": "aid-1", "score": 0.9}]

    stub_svc = _StubSearchService()
    test_app = FastAPI()
    test_app.include_router(search_routes.router)
    test_app.dependency_overrides[search_routes.get_search_service] = lambda: stub_svc
    monkeypatch.setattr(settings, "enable_image_search", True)

    png_bytes = _make_png_bytes((12, 34, 56))
    with TestClient(test_app) as client:
        resp = client.post(
            "/api/search/image",
            files={"file": ("query.png", png_bytes, "image/png")},
        )
    assert resp.status_code == 200
    assert stub_svc.seen_bytes == png_bytes
    assert not (Path(settings.resolved_cache_dir) / "temp_search_image").exists()


def test_tagging_embeddings_in_sqlite_zero_npy_sidecars(tmp_path: Path, monkeypatch):
    from tests.fixtures.stubs import StubEmbedder

    stub = StubEmbedder()
    encode_calls = {"n": 0}

    class _StubSentenceTransformer:
        def __init__(self, *args, **kwargs):
            pass

        def to(self, device):
            return self

        def encode(self, texts, **kwargs):
            encode_calls["n"] += len(texts)
            return stub.encode(texts, **kwargs)

    monkeypatch.setattr(tag_embed, "SentenceTransformer", _StubSentenceTransformer)
    lib_dir = tmp_path / "tag_lib"
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "library_path", "")
    tag_embed._set_store_for_test(None)

    try:
        texts = ["synthetic note one", "synthetic note two"]
        m1 = tag_embed.embed_notes(texts)
        assert m1.shape == (2, 384)
        assert encode_calls["n"] == 2
        assert (lib_dir / "library.sqlite3").exists()

        encode_calls["n"] = 0
        m2 = tag_embed.embed_notes(texts)
        assert encode_calls["n"] == 0
        np.testing.assert_array_almost_equal(m1, m2, decimal=5)
        assert _sidecar_files(tmp_path) == []
    finally:
        tag_embed._set_store_for_test(None)


def test_entity_index_sqlite_reuse_generation_and_stale_guard(
    tmp_path: Path, library: SQLiteStore, monkeypatch
):
    nlp_calls = {"n": 0}

    class _Ent:
        def __init__(self, text, label_):
            self.text = text
            self.label_ = label_

    class _Doc:
        def __init__(self, ents):
            self.ents = ents

    def fake_nlp(text):
        nlp_calls["n"] += 1
        ents = []
        if "Paris" in text:
            ents.append(_Ent("Paris", "GPE"))
        if "Alice" in text:
            ents.append(_Ent("Alice", "PERSON"))
        return _Doc(ents)

    monkeypatch.setattr("spacy.load", lambda *a, **kw: fake_nlp)

    doc = Document(
        external_id="e1.json",
        title="Trip",
        body="Visit Paris with Alice",
        id="keep:e1",
        source_key="keep",
        content_hash=content_hash("Trip", "Visit Paris with Alice"),
    )
    library.upsert_many([doc])

    svc1 = EntityService(documents=[doc], sqlite_store=library)
    assert nlp_calls["n"] == 1
    assert svc1.find_notes(["Paris"]) == {"keep:e1"}

    # Restart at same corpus_generation: 0 spaCy calls.
    nlp_calls["n"] = 0
    svc2 = EntityService(documents=[doc], sqlite_store=library)
    assert nlp_calls["n"] == 0
    assert svc2.find_notes(["Paris"]) == {"keep:e1"}
    assert svc2.get_entity_signal("Paris") == [("keep:e1", 1.0)]

    # Stale worker publish rejected when generation moved.
    stale_gen = library.corpus_generation()
    library.bump_corpus_generation()
    assert svc2.build([doc], sqlite_store=library, expected_generation=stale_gen) is False
    assert _sidecar_files(tmp_path) == []


def test_categorization_manifest_and_redacted_logging_in_sqlite(
    tmp_path: Path, library: SQLiteStore, monkeypatch, caplog
):
    centroid = np.zeros(4, dtype=np.float32)
    centroid[0] = 1.0
    save_manifest(
        {
            "clusters": {
                "Gardening": {
                    "tag": "Gardening",
                    "size": 2,
                    "member_doc_ids": ["d1", "d2"],
                    "centroid": centroid.tolist(),
                }
            }
        },
        store=library,
        granularity="broad",
    )
    loaded = load_manifest(store=library)
    assert loaded["clusters"]["Gardening"]["tag"] == "Gardening"
    assert loaded["clusters"]["Gardening"]["size"] == 2
    assert loaded["clusters"]["Gardening"]["member_doc_ids"] == ["d1", "d2"]
    assert np.allclose(loaded["clusters"]["Gardening"]["centroid"], centroid.tolist())

    clear_manifest(store=library)
    assert load_manifest(store=library) == {}

    monkeypatch.chdir(tmp_path)
    with caplog.at_level(logging.WARNING):
        CategorizationService._log_llm_failure("RuntimeError(status=500)")
    assert "RuntimeError(status=500)" in caplog.text
    assert _sidecar_files(tmp_path) == []


def test_stale_apply_preserves_refs_and_empty_note_drops_refs(library: SQLiteStore):
    model = CountingModel(dim=8)
    note_vectors = SQLiteVectorStore(
        library,
        purpose="note",
        model_id="stub",
        preprocessing_version="note_v1",
        dim=8,
    )
    chunk_vectors = SQLiteVectorStore(
        library,
        purpose="chunk",
        model_id="stub",
        preprocessing_version="chunk_v1",
        dim=8,
    )
    doc = Document(
        external_id="a.json",
        title="Title A",
        body="Non-empty body content",
        id="keep:a",
        source_key="keep",
        content_hash=content_hash("Title A", "Non-empty body content"),
    )
    library.upsert_many([doc])
    gen0 = library.corpus_generation()

    engine = VibeSearch.from_model(model, vector_store=note_vectors, sqlite_store=library)
    assert engine.build([doc]) is True
    chunk_svc = ChunkingService(model)
    assert chunk_svc.build([doc], vector_store=chunk_vectors, sqlite_store=library) is True

    # Concurrent writer advances generation: stale apply(removed=[doc]) must NOT drop refs.
    library.bump_corpus_generation()
    assert engine.apply(ChangeSet(removed=[doc]), expected_generation=gen0) is False
    assert chunk_svc.apply(ChangeSet(removed=[doc]), expected_generation=gen0) is False
    assert note_vectors.size == 1
    assert chunk_vectors.size == 1
    assert library.list_document_chunks(chunking_version=ChunkingService.CHUNKING_VERSION)

    # Updating a note to empty text removes its doc vector_ref and GCs its vector.
    empty_doc = Document(
        external_id="a.json",
        title="",
        body="",
        id="keep:a",
        source_key="keep",
        content_hash=content_hash("", ""),
    )
    library.upsert_many([empty_doc])
    assert engine.apply(ChangeSet(updated=[empty_doc])) is True
    assert note_vectors.size == 0
    assert (
        library._conn()
        .execute(
            "SELECT COUNT(*) FROM vector_refs WHERE profile_id = ?", (note_vectors.profile_id,)
        )
        .fetchone()[0]
        == 0
    )


def test_ingest_marks_vibe_search_ready_and_image_removal_clears_refs(
    tmp_path: Path, library: SQLiteStore, monkeypatch
):
    export = tmp_path / "keep_img"
    export.mkdir()
    (export / "img.png").write_bytes(_make_png_bytes((10, 20, 30)))
    (export / "a.json").write_text(
        json.dumps(
            _keep_note(
                "Note",
                "Body with image",
                created=1700000000000001,
                attachments=[{"filePath": "img.png", "mimetype": "image/png"}],
            )
        ),
        encoding="utf-8",
    )

    model = CountingModel(dim=8)
    note_vectors = SQLiteVectorStore(
        library, purpose="note", model_id="stub", preprocessing_version="note_v1", dim=8
    )
    ingest = IngestService(library, note_vectors, model)
    ingest.ingest("keep", "keep-takeout", export)
    assert note_vectors.needs_rebuild("vibe_search") is False

    proc, _ = _fake_image_processor(library, monkeypatch)
    from app.services.note_service import NoteService

    notes = [NoteService._doc_to_dict(d) for d in library.get_many(library.list_ids("keep"))]
    proc.process_note_images(notes)
    assert proc.vector_store.size == 1

    # Remove all images from notes and reprocess -> image refs and vectors are cleared.
    (export / "a.json").write_text(
        json.dumps(_keep_note("Note", "Body without image", created=1700000000000001)),
        encoding="utf-8",
    )
    ingest.ingest("keep", "keep-takeout", export)
    notes_after = [NoteService._doc_to_dict(d) for d in library.get_many(library.list_ids("keep"))]
    proc.process_note_images(notes_after)
    assert proc.vector_store.size == 0
    assert library.get_index_state(ImageProcessor.INDEX_NAME)["row_count"] == 0
    assert library.get_index_state(ImageProcessor.INDEX_NAME)["status"] == "ready"


def test_entity_stale_failure_does_not_clobber_ready_and_purge_cleans_aliases(
    library: SQLiteStore, monkeypatch
):
    class _Ent:
        def __init__(self, text, label_):
            self.text = text
            self.label_ = label_

    class _Doc:
        def __init__(self, ents):
            self.ents = ents

    def good_nlp(text):
        return _Doc([_Ent("Berlin", "GPE")] if "Berlin" in text else [])

    monkeypatch.setattr("spacy.load", lambda *a, **kw: good_nlp)
    doc = Document(
        external_id="e1.json",
        title="Berlin",
        body="Berlin trip",
        id="keep:e1",
        source_key="keep",
        content_hash=content_hash("Berlin", "Berlin trip"),
    )
    library.upsert_many([doc])
    svc = EntityService(documents=[doc], sqlite_store=library)
    gen_old = library.corpus_generation()

    # Concurrent writer advances generation & publishes ready while worker extracts,
    # then worker fails: must NOT overwrite newer ready state.
    def failing_nlp(_text):
        new_gen = library.bump_corpus_generation()
        library.publish_entity_index(new_gen, {}, {}, index_name=EntityService.INDEX_NAME)
        raise RuntimeError("synthetic spacy crash")

    svc.nlp = failing_nlp
    with pytest.raises(RuntimeError):
        svc.build([doc], sqlite_store=library, expected_generation=gen_old)
    state = library.get_index_state(EntityService.INDEX_NAME)
    assert state["status"] == "ready"
    assert state["corpus_generation"] == gen_old + 1

    # Deleting the only doc mentioning Berlin clears canonicals & aliases too.
    svc.nlp = good_nlp
    library.soft_delete_many([doc.id])
    assert svc.apply(ChangeSet(removed=[doc]), sqlite_store=library) is True
    assert svc.alias_map == {}
    assert library._conn().execute("SELECT COUNT(*) FROM entity_canonicals").fetchone()[0] == 0
    assert library._conn().execute("SELECT COUNT(*) FROM entity_aliases").fetchone()[0] == 0


def test_chunking_apply_updated_note_preserves_unchanged_chunk_vectors(library: SQLiteStore):
    model = CountingModel(dim=8)
    chunk_vectors = SQLiteVectorStore(
        library,
        purpose="chunk",
        model_id="stub",
        preprocessing_version="chunk_v1",
        dim=8,
    )
    para_a = "First paragraph: " + ("alpha " * 200)
    para_b = "Second paragraph: " + ("beta " * 200)
    body_v1 = f"{para_a}\n\n{para_b}"
    doc_v1 = Document(
        external_id="m.json",
        title="Multi Chunk",
        body=body_v1,
        id="keep:m",
        source_key="keep",
        content_hash=content_hash("Multi Chunk", body_v1),
    )
    library.upsert_many([doc_v1])

    svc = ChunkingService(model)
    assert svc.build([doc_v1], vector_store=chunk_vectors, sqlite_store=library) is True
    assert len(svc.chunks) == 2

    # Update second paragraph while keeping first chunk unchanged:
    para_b2 = "Second paragraph revised: " + ("gamma " * 200)
    body_v2 = f"{para_a}\n\n{para_b2}"
    doc_v2 = Document(
        external_id="m.json",
        title="Multi Chunk",
        body=body_v2,
        id="keep:m",
        source_key="keep",
        content_hash=content_hash("Multi Chunk", body_v2),
    )
    library.upsert_many([doc_v2])

    model.calls.clear()
    assert (
        svc.apply(ChangeSet(updated=[doc_v2]), vector_store=chunk_vectors, sqlite_store=library)
        is True
    )
    # Only the changed second chunk is encoded; first chunk vector survived!
    assert model.encode_count == 1
    assert chunk_vectors.size == 2

    # Restart reload uses persisted chunks & surviving vectors with 0 encodes.
    model.calls.clear()
    svc2 = ChunkingService(model)
    assert svc2.build([doc_v2], vector_store=chunk_vectors, sqlite_store=library) is True
    assert model.encode_count == 0
    assert len(svc2.chunks) == 2


def _synthetic_batch_image_notes(library, tmp_path, count=35, corrupt=False):
    export = tmp_path / "batch-export"
    export.mkdir()
    attachments = []
    for index in range(count):
        filename = f"synthetic-private-image-{index}.png"
        (export / filename).write_bytes(_make_png_bytes((index, 30, 60)))
        attachments.append({"filePath": filename, "mimetype": "image/png"})
    attachments.append(attachments[0])
    if corrupt:
        (export / "synthetic-private-corrupt.png").write_bytes(b"not an image")
        attachments.append({"filePath": "synthetic-private-corrupt.png", "mimetype": "image/png"})
    (export / "note.json").write_text(
        json.dumps(_keep_note("Synthetic batch", "Synthetic body", attachments=attachments)),
        encoding="utf-8",
    )
    vectors = SQLiteVectorStore(
        library, purpose="note", model_id="stub", preprocessing_version="note_v1", dim=8
    )
    IngestService(library, vectors, CountingModel(dim=8)).ingest("keep", "keep-takeout", export)
    return [{"id": doc_id} for doc_id in library.list_ids("keep")]


def test_clip_batches_save_before_final_publication_and_reuse(
    library, tmp_path, monkeypatch, capsys
):
    notes = _synthetic_batch_image_notes(library, tmp_path, corrupt=True)
    processor, model = _fake_image_processor(library, monkeypatch)
    original = model.encode_image

    def encode(tensor):
        if model.image_calls == 1:
            assert processor.vector_store.size == 32
            assert library.get_index_state(processor.INDEX_NAME)["status"] == "building"
        return original(tensor)

    monkeypatch.setattr(model, "encode_image", encode)
    result = processor.process_note_images(notes)
    assert len(result) == 36
    assert model.image_batch_sizes == [32, 3]
    assert processor.vector_store.size == 35
    assert library.get_index_state(processor.INDEX_NAME)["status"] == "ready"
    assert all(np.isclose(np.linalg.norm(v), 1) for v in result.values())
    monkeypatch.setattr(model, "encode_image", original)
    processor.process_note_images(notes)
    assert model.image_calls == 2
    output = capsys.readouterr().out
    assert "[import] image-embed" in output
    assert "synthetic-private" not in output


def test_clip_failed_batch_resumes_saved_vectors(library, tmp_path, monkeypatch):
    notes = _synthetic_batch_image_notes(library, tmp_path)
    processor, model = _fake_image_processor(library, monkeypatch)
    original = model.encode_image

    def fail_later(tensor):
        if model.image_calls == 1:
            raise RuntimeError("synthetic batch failure")
        return original(tensor)

    monkeypatch.setattr(model, "encode_image", fail_later)
    with pytest.raises(RuntimeError, match="synthetic batch failure"):
        processor.process_note_images(notes)
    assert processor.vector_store.size == 32
    assert library.get_index_state(processor.INDEX_NAME)["status"] == "failed"
    reopened = SQLiteStore(library.path)
    try:
        resumed, resumed_model = _fake_image_processor(reopened, monkeypatch)
        assert resumed.vector_store.size == 32
        assert len(resumed.process_note_images(notes)) == 36
        assert resumed_model.image_batch_sizes == [3]
        assert resumed.vector_store.size == 35
    finally:
        reopened.close_all()


def test_clip_batch_cannot_publish_after_generation_changes(library, tmp_path, monkeypatch):
    notes = _synthetic_batch_image_notes(library, tmp_path, count=2)
    processor, model = _fake_image_processor(library, monkeypatch)
    original = model.encode_image

    def change_generation(tensor):
        result = original(tensor)
        library.bump_corpus_generation()
        return result

    monkeypatch.setattr(model, "encode_image", change_generation)
    assert processor.process_note_images(notes) == {}
    assert processor.vector_store.size == 0
    assert library.get_index_state(processor.INDEX_NAME)["status"] != "ready"
