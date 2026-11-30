"""SQLite-backed content-addressed vector repository (RM-12 D5).

Stores float32 vectors as typed BLOBs in ``vectors`` keyed by
``(profile_id, input_digest)`` with explicit owner references in ``vector_refs``
and build lifecycle state in ``index_state``.

All inference happens outside SQLite write transactions; callers pass
``expected_generation`` to :meth:`SQLiteVectorStore.publish_index` so a stale
worker cannot overwrite a newer committed corpus generation.

No note text is ever stored or logged here — only dense float32 BLOBs and
structural digests/counts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Iterable, Optional

import numpy as np

if TYPE_CHECKING:
    from .sqlite import SQLiteStore

log = logging.getLogger(__name__)

_SQL_CHUNK_SIZE = 900


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _chunks(seq: list[str], size: int = _SQL_CHUNK_SIZE) -> Iterable[list[str]]:
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


@dataclass(frozen=True)
class EmbeddingProfile:
    """Immutable descriptor isolating incompatible embedding spaces."""

    purpose: str
    model_id: str
    dimension: int
    preprocessing_version: str = "v1"
    model_revision: str = ""
    representation: str = "float32"

    def __post_init__(self) -> None:
        if not self.purpose:
            raise ValueError("embedding profile purpose must be non-empty")
        if not self.model_id:
            raise ValueError("embedding profile model_id must be non-empty")
        if int(self.dimension) <= 0:
            raise ValueError(f"dimension must be positive, got {self.dimension}")
        if self.representation != "float32":
            raise ValueError(f"unsupported vector representation: {self.representation}")


def encode_vector(vec: np.ndarray, expected_dim: int) -> bytes:
    """Validate shape and pack a 1-D vector into little-endian float32 bytes."""
    arr = np.asarray(vec, dtype="<f4")
    if arr.shape != (expected_dim,):
        raise ValueError(f"vector has shape {arr.shape}, expected ({expected_dim},)")
    return np.ascontiguousarray(arr).tobytes()


def decode_vector(blob: bytes | memoryview, expected_dim: int) -> np.ndarray:
    """Unpack little-endian float32 bytes into a fresh writable numpy array."""
    raw = bytes(blob)
    expected_bytes = expected_dim * 4
    if len(raw) != expected_bytes:
        raise ValueError(f"vector blob has {len(raw)} bytes, expected {expected_bytes}")
    return np.frombuffer(raw, dtype="<f4").astype(np.float32, copy=True)


class SQLiteVectorStore:
    """Content-addressed float32 BLOB vector store backed by :class:`SQLiteStore`."""

    def __init__(
        self,
        store: "SQLiteStore",
        *,
        profile: Optional[EmbeddingProfile] = None,
        purpose: str = "note",
        model_id: str = "compat",
        model_revision: str = "",
        preprocessing_version: str = "v1",
        dimension: Optional[int] = None,
        dim: Optional[int] = None,
        representation: str = "float32",
        owns_store: bool = False,
    ):
        if profile is None:
            resolved_dim = dimension if dimension is not None else dim
            if resolved_dim is None:
                raise ValueError("dimension (or profile) is required")
            profile = EmbeddingProfile(
                purpose=purpose,
                model_id=model_id or "compat",
                dimension=int(resolved_dim),
                preprocessing_version=preprocessing_version,
                model_revision=model_revision,
                representation=representation,
            )
        self._store = store
        self._profile = profile
        self._owns_store = owns_store
        self._profile_id = self._ensure_profile()

    def _ensure_profile(self) -> int:
        p = self._profile
        with self._store.transaction():
            conn = self._store._conn()
            conn.execute(
                "INSERT INTO embedding_profiles("
                "purpose, model_id, model_revision, preprocessing_version, dimension, representation, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(purpose, model_id, model_revision, preprocessing_version, dimension, representation) "
                "DO NOTHING",
                (
                    p.purpose,
                    p.model_id,
                    p.model_revision,
                    p.preprocessing_version,
                    p.dimension,
                    p.representation,
                    _utc_now(),
                ),
            )
            row = conn.execute(
                "SELECT id FROM embedding_profiles WHERE purpose=? AND model_id=? "
                "AND model_revision=? AND preprocessing_version=? AND dimension=? AND representation=?",
                (
                    p.purpose,
                    p.model_id,
                    p.model_revision,
                    p.preprocessing_version,
                    p.dimension,
                    p.representation,
                ),
            ).fetchone()
            assert row is not None
            return int(row[0])

    @property
    def store(self) -> "SQLiteStore":
        return self._store

    @property
    def profile(self) -> EmbeddingProfile:
        return self._profile

    @property
    def profile_id(self) -> int:
        return self._profile_id

    @property
    def dim(self) -> int:
        return self._profile.dimension

    @property
    def size(self) -> int:
        row = (
            self._store._conn()
            .execute("SELECT COUNT(*) FROM vectors WHERE profile_id = ?", (self._profile_id,))
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    @property
    def capacity(self) -> int:
        return self.size

    def close(self) -> None:
        if self._owns_store:
            self._store.close_all()

    def compact(self) -> int:
        return self.size

    def maybe_compact(self) -> Optional[int]:
        return self.size

    def __contains__(self, digest: str) -> bool:
        row = (
            self._store._conn()
            .execute(
                "SELECT 1 FROM vectors WHERE profile_id = ? AND input_digest = ? LIMIT 1",
                (self._profile_id, digest),
            )
            .fetchone()
        )
        return row is not None

    def all_digests(self) -> list[str]:
        rows = (
            self._store._conn()
            .execute(
                "SELECT input_digest FROM vectors WHERE profile_id = ? ORDER BY input_digest",
                (self._profile_id,),
            )
            .fetchall()
        )
        return [str(r[0]) for r in rows]

    def get(self, ids: Iterable[str]) -> dict[str, np.ndarray]:
        """Return ``{input_digest: float32_vector}`` for stored digests."""
        unique = list(dict.fromkeys(str(i) for i in ids if i))
        if not unique:
            return {}
        conn = self._store._conn()
        out: dict[str, np.ndarray] = {}
        expected_dim = self._profile.dimension
        for batch in _chunks(unique):
            ph = ",".join("?" * len(batch))
            rows = conn.execute(
                f"SELECT input_digest, vector FROM vectors "
                f"WHERE profile_id = ? AND input_digest IN ({ph})",
                [self._profile_id, *batch],
            ).fetchall()
            for r in rows:
                out[str(r["input_digest"])] = decode_vector(r["vector"], expected_dim)
        return out

    def upsert(self, id_to_vec: dict[str, np.ndarray]) -> int:
        """Persist ``{input_digest: vector}`` atomically for this profile."""
        if not id_to_vec:
            return 0
        now = _utc_now()
        expected_dim = self._profile.dimension
        rows = [
            (self._profile_id, str(digest), encode_vector(vec, expected_dim), now)
            for digest, vec in id_to_vec.items()
        ]
        with self._store.transaction():
            self._upsert_rows_impl(rows)
        return len(rows)

    def _upsert_rows_impl(self, rows: list[tuple[int, str, bytes, str]]) -> None:
        if not rows:
            return
        self._store._conn().executemany(
            "INSERT INTO vectors(profile_id, input_digest, vector, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(profile_id, input_digest) DO UPDATE SET "
            "vector = excluded.vector, updated_at = excluded.updated_at",
            rows,
        )

    def drop(self, ids: Iterable[str]) -> int:
        """Delete vectors by ``input_digest`` for this profile."""
        unique = list(dict.fromkeys(str(i) for i in ids if i))
        if not unique:
            return 0
        removed = 0
        with self._store.transaction():
            conn = self._store._conn()
            for batch in _chunks(unique):
                ph = ",".join("?" * len(batch))
                cur = conn.execute(
                    f"DELETE FROM vectors WHERE profile_id = ? AND input_digest IN ({ph})",
                    [self._profile_id, *batch],
                )
                removed += cur.rowcount or 0
        return removed

    def _gc_unreferenced_impl(self, digests: Iterable[str]) -> int:
        unique = list(dict.fromkeys(str(d) for d in digests if d))
        if not unique:
            return 0
        removed = 0
        conn = self._store._conn()
        for batch in _chunks(unique):
            ph = ",".join("?" * len(batch))
            cur = conn.execute(
                f"DELETE FROM vectors WHERE profile_id = ? AND input_digest IN ({ph}) "
                "AND NOT EXISTS ("
                "SELECT 1 FROM vector_refs r "
                "WHERE r.profile_id = vectors.profile_id AND r.input_digest = vectors.input_digest"
                ")",
                [self._profile_id, *batch],
            )
            removed += cur.rowcount or 0
        return removed

    def bind_refs(
        self,
        owner_type: str,
        owner_to_digest: dict[str, str],
        *,
        corpus_generation: Optional[int] = None,
    ) -> int:
        """Upsert owner references and GC any displaced unreferenced vectors."""
        if not owner_to_digest:
            return 0
        with self._store.transaction():
            return self._bind_refs_impl(owner_type, owner_to_digest, corpus_generation)

    def _bind_refs_impl(
        self,
        owner_type: str,
        owner_to_digest: dict[str, str],
        corpus_generation: Optional[int],
    ) -> int:
        if not owner_to_digest:
            return 0
        conn = self._store._conn()
        gen = (
            self._store.corpus_generation() if corpus_generation is None else int(corpus_generation)
        )
        owners = list(owner_to_digest.keys())
        old_digests: set[str] = set()
        for batch in _chunks(owners):
            ph = ",".join("?" * len(batch))
            for r in conn.execute(
                f"SELECT input_digest FROM vector_refs "
                f"WHERE profile_id = ? AND owner_type = ? AND owner_id IN ({ph})",
                [self._profile_id, owner_type, *batch],
            ).fetchall():
                old_digests.add(str(r[0]))

        rows = [
            (self._profile_id, owner_type, str(owner_id), str(digest), gen)
            for owner_id, digest in owner_to_digest.items()
        ]
        conn.executemany(
            "INSERT INTO vector_refs(profile_id, owner_type, owner_id, input_digest, corpus_generation) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(profile_id, owner_type, owner_id) DO UPDATE SET "
            "input_digest = excluded.input_digest, corpus_generation = excluded.corpus_generation",
            rows,
        )
        new_digests = {str(d) for d in owner_to_digest.values()}
        displaced = old_digests - new_digests
        if displaced:
            self._gc_unreferenced_impl(displaced)
        return len(rows)

    def replace_owner_refs(
        self,
        owner_type: str,
        owner_to_digest: dict[str, str],
        *,
        corpus_generation: Optional[int] = None,
    ) -> int:
        """Replace every ref for ``(profile_id, owner_type)`` and GC stale vectors."""
        with self._store.transaction():
            return self._replace_owner_refs_impl(owner_type, owner_to_digest, corpus_generation)

    def _replace_owner_refs_impl(
        self,
        owner_type: str,
        owner_to_digest: dict[str, str],
        corpus_generation: Optional[int],
    ) -> int:
        conn = self._store._conn()
        gen = (
            self._store.corpus_generation() if corpus_generation is None else int(corpus_generation)
        )
        old_digests = {
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT input_digest FROM vector_refs WHERE profile_id = ? AND owner_type = ?",
                (self._profile_id, owner_type),
            ).fetchall()
        }
        conn.execute(
            "DELETE FROM vector_refs WHERE profile_id = ? AND owner_type = ?",
            (self._profile_id, owner_type),
        )
        rows = [
            (self._profile_id, owner_type, str(owner_id), str(digest), gen)
            for owner_id, digest in owner_to_digest.items()
        ]
        if rows:
            conn.executemany(
                "INSERT INTO vector_refs(profile_id, owner_type, owner_id, input_digest, corpus_generation) "
                "VALUES (?, ?, ?, ?, ?)",
                rows,
            )
        new_digests = {str(d) for d in owner_to_digest.values()}
        displaced = old_digests - new_digests
        if displaced:
            self._gc_unreferenced_impl(displaced)
        return len(rows)

    def drop_owners(self, owner_type: str, owner_ids: Iterable[str]) -> int:
        """Delete refs for ``owner_ids`` and GC vectors whose ref count reaches zero."""
        unique = list(dict.fromkeys(str(oid) for oid in owner_ids if oid))
        if not unique:
            return 0
        with self._store.transaction():
            return self._drop_owners_impl(owner_type, unique)

    def _drop_owners_impl(self, owner_type: str, owner_ids: list[str]) -> int:
        if not owner_ids:
            return 0
        conn = self._store._conn()
        candidate_digests: set[str] = set()
        deleted = 0
        for batch in _chunks(owner_ids):
            ph = ",".join("?" * len(batch))
            for r in conn.execute(
                f"SELECT input_digest FROM vector_refs "
                f"WHERE profile_id = ? AND owner_type = ? AND owner_id IN ({ph})",
                [self._profile_id, owner_type, *batch],
            ).fetchall():
                candidate_digests.add(str(r[0]))
            cur = conn.execute(
                f"DELETE FROM vector_refs "
                f"WHERE profile_id = ? AND owner_type = ? AND owner_id IN ({ph})",
                [self._profile_id, owner_type, *batch],
            )
            deleted += cur.rowcount or 0
        if candidate_digests:
            self._gc_unreferenced_impl(candidate_digests)
        return deleted

    def mark_index_building(
        self,
        name: str,
        expected_generation: int,
        *,
        index_version: int = 1,
    ) -> None:
        with self._store.transaction():
            if self._store.corpus_generation() != int(expected_generation):
                return
            existing = self._store.get_index_state(name)
            if existing is not None and int(existing.get("corpus_generation", 0)) > int(
                expected_generation
            ):
                return
            self._store.set_index_state(
                name,
                content_hash=None,
                row_count=0,
                index_version=index_version,
                profile_id=self._profile_id,
                corpus_generation=int(expected_generation),
                status="building",
            )

    def mark_index_failed(
        self,
        name: str,
        expected_generation: int,
        *,
        index_version: int = 1,
    ) -> None:
        with self._store.transaction():
            if self._store.corpus_generation() != int(expected_generation):
                return
            existing = self._store.get_index_state(name)
            if existing is not None and int(existing.get("corpus_generation", 0)) > int(
                expected_generation
            ):
                return
            self._store.set_index_state(
                name,
                content_hash=existing.get("content_hash") if existing else None,
                row_count=int(existing.get("row_count", 0)) if existing else 0,
                index_version=index_version,
                profile_id=self._profile_id,
                corpus_generation=int(expected_generation),
                status="failed",
            )

    def publish_index(
        self,
        name: str,
        expected_generation: int,
        *,
        content_hash: Optional[str] = None,
        row_count: int = 0,
        index_version: int = 1,
        vectors: Optional[dict[str, np.ndarray]] = None,
        owner_type: Optional[str] = None,
        owner_to_digest: Optional[dict[str, str]] = None,
        removed_owner_ids: Optional[Iterable[str]] = None,
        replace_owners: bool = False,
    ) -> bool:
        """Atomically publish vectors, refs, and ``index_state`` if generation matches."""
        now = _utc_now()
        expected_dim = self._profile.dimension
        encoded_rows: list[tuple[int, str, bytes, str]] = []
        if vectors:
            encoded_rows = [
                (self._profile_id, str(digest), encode_vector(vec, expected_dim), now)
                for digest, vec in vectors.items()
            ]
        drop_ids = (
            list(dict.fromkeys(str(oid) for oid in removed_owner_ids if oid))
            if removed_owner_ids
            else []
        )
        with self._store.transaction():
            if self._store.corpus_generation() != int(expected_generation):
                log.debug(
                    "publish_index rejected stale worker: name=%s expected_gen=%d live_gen=%d",
                    name,
                    expected_generation,
                    self._store.corpus_generation(),
                )
                return False
            self._upsert_rows_impl(encoded_rows)
            if owner_type is not None:
                if replace_owners:
                    self._replace_owner_refs_impl(
                        owner_type, owner_to_digest or {}, expected_generation
                    )
                else:
                    if owner_to_digest:
                        self._bind_refs_impl(owner_type, owner_to_digest, expected_generation)
                    active_owners = set(owner_to_digest.keys()) if owner_to_digest else set()
                    filtered_drops = [oid for oid in drop_ids if oid not in active_owners]
                    if filtered_drops:
                        self._drop_owners_impl(owner_type, filtered_drops)
            self._store.set_index_state(
                name,
                content_hash=content_hash,
                row_count=row_count,
                index_version=index_version,
                profile_id=self._profile_id,
                corpus_generation=int(expected_generation),
                status="ready",
            )
            return True

    def needs_rebuild(self, name: str, *, index_version: int = 1) -> bool:
        """Return True if the index is absent, incomplete, or mismatched."""
        state = self._store.get_index_state(name)
        if state is None:
            return True
        if state.get("status") != "ready":
            return True
        if state.get("profile_id") != self._profile_id:
            return True
        if int(state.get("index_version", 1)) != int(index_version):
            return True
        if int(state.get("corpus_generation", -1)) != self._store.corpus_generation():
            return True
        return False
