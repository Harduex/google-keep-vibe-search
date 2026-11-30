"""Tests for the SQLite vector repository and compatibility adapter (RM-12 Task 003).

All data here is synthetic — invented ids, hashes, and vectors generated inline.
Nothing touches real user notes, caches, or libraries.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

from app.store import SQLiteStore, VectorStore
from app.store.vector_repo import EmbeddingProfile, SQLiteVectorStore


def _vec(seed: int, dim: int = 8) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.standard_normal(dim).astype(np.float32)


@pytest.fixture
def library(tmp_path: Path) -> SQLiteStore:
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    yield store
    store.close_all()


class TestSQLiteVectorStoreProfiles:
    def test_profile_registration_and_isolation(self, library: SQLiteStore):
        prof_a = EmbeddingProfile(
            purpose="note",
            model_id="stub-model",
            model_revision="rev1",
            preprocessing_version="v1",
            dimension=4,
        )
        prof_b_purpose = EmbeddingProfile(
            purpose="chunk",
            model_id="stub-model",
            model_revision="rev1",
            preprocessing_version="v1",
            dimension=4,
        )
        prof_c_model = EmbeddingProfile(
            purpose="note",
            model_id="other-model",
            model_revision="rev1",
            preprocessing_version="v1",
            dimension=4,
        )
        prof_d_rev = EmbeddingProfile(
            purpose="note",
            model_id="stub-model",
            model_revision="rev2",
            preprocessing_version="v1",
            dimension=4,
        )
        prof_e_preproc = EmbeddingProfile(
            purpose="note",
            model_id="stub-model",
            model_revision="rev1",
            preprocessing_version="v2",
            dimension=4,
        )
        prof_f_dim = EmbeddingProfile(
            purpose="note",
            model_id="stub-model",
            model_revision="rev1",
            preprocessing_version="v1",
            dimension=8,
        )

        vs_a = SQLiteVectorStore(library, profile=prof_a)
        vs_b = SQLiteVectorStore(library, profile=prof_b_purpose)
        vs_c = SQLiteVectorStore(library, profile=prof_c_model)
        vs_d = SQLiteVectorStore(library, profile=prof_d_rev)
        vs_e = SQLiteVectorStore(library, profile=prof_e_preproc)
        vs_f = SQLiteVectorStore(library, profile=prof_f_dim)

        profile_ids = {
            vs_a.profile_id,
            vs_b.profile_id,
            vs_c.profile_id,
            vs_d.profile_id,
            vs_e.profile_id,
            vs_f.profile_id,
        }
        assert len(profile_ids) == 6

        vs_a.upsert({"digest-1": np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32)})
        assert "digest-1" in vs_a
        for other in (vs_b, vs_c, vs_d, vs_e, vs_f):
            assert "digest-1" not in other
            assert other.get(["digest-1"]) == {}

    def test_float32_blob_round_trip_and_validation(self, library: SQLiteStore):
        vs = SQLiteVectorStore(
            library,
            purpose="note",
            model_id="stub",
            preprocessing_version="v1",
            dim=4,
        )
        v = np.array([0.25, -0.5, 1.75, 2.0], dtype=np.float32)
        assert vs.upsert({"h1": v}) == 1
        got = vs.get(["h1", "missing"])
        assert set(got.keys()) == {"h1"}
        assert got["h1"].dtype == np.float32
        assert got["h1"].tolist() == [0.25, -0.5, 1.75, 2.0]
        assert vs.all_digests() == ["h1"]
        assert vs.size == 1

        with pytest.raises(ValueError):
            vs.upsert({"bad": np.zeros(3, dtype=np.float32)})

    def test_batch_get_over_1000_ids_succeeds(self, library: SQLiteStore):
        vs = SQLiteVectorStore(
            library,
            purpose="note",
            model_id="stub",
            preprocessing_version="v1",
            dim=4,
        )
        vecs = {f"h-{i:04d}": _vec(i, dim=4) for i in range(1250)}
        vs.upsert(vecs)
        got = vs.get(list(vecs.keys()))
        assert len(got) == 1250
        assert got["h-1249"].tolist() == vecs["h-1249"].tolist()


class TestVectorRefsAndGC:
    def test_shared_vector_refs_and_garbage_collection(self, library: SQLiteStore):
        vs = SQLiteVectorStore(
            library,
            purpose="note",
            model_id="stub",
            preprocessing_version="v1",
            dim=4,
        )
        shared_digest = "shared-digest-001"
        vs.upsert({shared_digest: np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)})
        vs.bind_refs("doc", {"d1": shared_digest, "d2": shared_digest})

        conn = library._conn()
        assert (
            conn.execute(
                "SELECT count(*) FROM vectors WHERE profile_id=?", (vs.profile_id,)
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM vector_refs WHERE profile_id=?", (vs.profile_id,)
            ).fetchone()[0]
            == 2
        )

        # Dropping one owner leaves the shared vector intact for the second owner.
        vs.drop_owners("doc", ["d1"])
        assert shared_digest in vs
        assert (
            conn.execute(
                "SELECT count(*) FROM vector_refs WHERE profile_id=?", (vs.profile_id,)
            ).fetchone()[0]
            == 1
        )

        # Dropping the final owner removes the last ref AND GCs the unreferenced vector.
        vs.drop_owners("doc", ["d2"])
        assert shared_digest not in vs
        assert (
            conn.execute(
                "SELECT count(*) FROM vectors WHERE profile_id=?", (vs.profile_id,)
            ).fetchone()[0]
            == 0
        )


class TestGenerationAndBuildLifecycle:
    def test_publish_index_rejects_stale_worker_generation(self, library: SQLiteStore):
        vs = SQLiteVectorStore(
            library,
            purpose="note",
            model_id="stub",
            preprocessing_version="v1",
            dim=4,
        )
        gen0 = library.corpus_generation()
        assert vs.publish_index(
            "vibe_search",
            gen0,
            content_hash="hash-gen0",
            row_count=1,
            vectors={"d0": np.ones(4, dtype=np.float32)},
            owner_type="doc",
            owner_to_digest={"doc0": "d0"},
            replace_owners=True,
        )

        # Simulate another writer advancing corpus_generation while a slow worker ran.
        gen1 = library.bump_corpus_generation()
        assert gen1 > gen0

        published = vs.publish_index(
            "vibe_search",
            gen0,
            content_hash="stale-hash",
            row_count=99,
            vectors={"stale": np.zeros(4, dtype=np.float32)},
            owner_type="doc",
            owner_to_digest={"doc0": "stale"},
            replace_owners=True,
        )
        assert published is False

        state = library.get_index_state("vibe_search")
        assert state["content_hash"] == "hash-gen0"
        assert state["corpus_generation"] == gen0
        assert "stale" not in vs
        assert "d0" in vs

    def test_interrupted_build_and_profile_change_trigger_rebuild(self, library: SQLiteStore):
        vs = SQLiteVectorStore(
            library,
            purpose="note",
            model_id="stub-v1",
            preprocessing_version="v1",
            dim=4,
        )
        gen = library.corpus_generation()
        assert vs.needs_rebuild("vibe_search") is True

        vs.mark_index_building("vibe_search", gen)
        assert library.get_index_state("vibe_search")["status"] == "building"
        assert vs.needs_rebuild("vibe_search") is True

        vs.mark_index_failed("vibe_search", gen)
        assert library.get_index_state("vibe_search")["status"] == "failed"
        assert vs.needs_rebuild("vibe_search") is True

        assert vs.publish_index(
            "vibe_search",
            gen,
            content_hash="ready-hash",
            row_count=0,
        )
        assert vs.needs_rebuild("vibe_search") is False

        # Bumping corpus generation or switching embedding profile marks rebuild needed.
        vs_new_profile = SQLiteVectorStore(
            library,
            purpose="note",
            model_id="stub-v2",
            preprocessing_version="v1",
            dim=4,
        )
        assert vs_new_profile.needs_rebuild("vibe_search") is True

        library.bump_corpus_generation()
        assert vs.needs_rebuild("vibe_search") is True

        # Stale worker at generation `gen` must not clobber newer generation `gen2` building/failed state.
        gen2 = library.corpus_generation()
        vs.mark_index_building("vibe_search", gen2)
        vs.mark_index_failed("vibe_search", gen)
        vs.mark_index_building("vibe_search", gen)
        state = library.get_index_state("vibe_search")
        assert state is not None
        assert int(state["corpus_generation"]) == gen2
        assert state["status"] == "building"


class TestVectorStoreCompatAdapter:
    def test_compat_adapter_writes_zero_npy_or_meta_files(self, tmp_path: Path):
        base = tmp_path / "compat_vecs"
        vs = VectorStore(base, dim=4)
        vs.upsert({"h1": np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32)})
        vs.close()

        sidecars = [
            p.name
            for p in tmp_path.iterdir()
            if p.name.endswith(".npy") or p.name.endswith(".meta.json")
        ]
        assert sidecars == []

        vs2 = VectorStore(base, dim=4)
        try:
            assert vs2.get(["h1"])["h1"].tolist() == [1.0, 2.0, 3.0, 4.0]
        finally:
            vs2.close()

    def test_compat_adapter_5000_vectors_no_memmap_error(self, tmp_path: Path):
        vs = VectorStore(tmp_path / "scale", dim=16)
        try:
            vecs = {
                hashlib.blake2s(f"v{i}".encode(), digest_size=8).hexdigest(): _vec(i, dim=16)
                for i in range(5000)
            }
            assert vs.upsert(vecs) == 5000
            assert vs.upsert(vecs) == 5000
            assert vs.size == 5000
        finally:
            vs.close()
