"""Note-chunk embeddings persisted in SQLite (RM-12 Task 003)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from sentence_transformers import SentenceTransformer

from app.core.config import settings
from app.domain import ChangeSet, Document
from app.services.tagging.preprocess import prepare_note_text
from app.store.vector_repo import SQLiteVectorStore
from app.store.vectors import VectorStore


class NoteChunk:
    __slots__ = (
        "note_id",
        "chunk_index",
        "text",
        "title",
        "created",
        "edited",
        "tag",
        "start_offset",
        "end_offset",
    )

    def __init__(
        self,
        note_id: str,
        chunk_index: int,
        text: str,
        title: str,
        created: str = "",
        edited: str = "",
        tag: str = "",
        start_offset: int = 0,
        end_offset: int = 0,
    ):
        self.note_id = note_id
        self.chunk_index = chunk_index
        self.text = text
        self.title = title
        self.created = created
        self.edited = edited
        self.tag = tag
        self.start_offset = start_offset
        self.end_offset = end_offset

    def to_dict(self) -> Dict[str, Any]:
        return {
            "note_id": self.note_id,
            "chunk_index": self.chunk_index,
            "text": self.text,
            "title": self.title,
            "created": self.created,
            "edited": self.edited,
            "tag": self.tag,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
        }


MIN_CHUNK_LENGTH = 100
MAX_CHUNK_LENGTH = 1500
SHORT_NOTE_THRESHOLD = 500


class ChunkingService:
    """Note-chunk embeddings persisted in SQLite (`document_chunks` + `vectors`)."""

    INDEX_NAME = "chunk_index"
    CHUNKING_VERSION = "v1"

    def __init__(self, model: SentenceTransformer):
        self.model = model
        self.chunks: List[NoteChunk] = []
        self.chunk_embeddings: Optional[np.ndarray] = None
        self._note_id_to_note: Dict[str, Dict[str, Any]] = {}
        self.vector_store: Optional[VectorStore] = None
        self.sqlite_store = None
        self._doc_chunk_ids: Dict[str, List[str]] = {}

    # ------------------------------------------------------------------ #
    # In-memory chunking helpers (pure)
    # ------------------------------------------------------------------ #

    def build_chunks(self, notes: List[Dict[str, Any]]) -> None:
        self.chunks = []
        self._note_id_to_note = {}
        self._doc_chunk_ids = {}

        for note in notes:
            note_id = note.get("id", "")
            if not note_id:
                continue

            self._note_id_to_note[note_id] = note
            title = note.get("title", "")
            content = note.get("content", "")
            full_text = note.get("cleaned_text") or prepare_note_text(title, content)
            created = note.get("created", "")
            edited = note.get("edited", "")
            tag = note.get("tag", "")
            for idx, text, start_off, end_off in self._derive_chunk_spans(
                title, content, full_text
            ):
                self.chunks.append(
                    NoteChunk(
                        note_id=note_id,
                        chunk_index=idx,
                        text=text,
                        title=title,
                        created=created,
                        edited=edited,
                        tag=tag,
                        start_offset=start_off,
                        end_offset=end_off,
                    )
                )

        print(f"Created {len(self.chunks)} chunks from {len(notes)} notes")

    def _derive_chunk_spans(
        self, title: str, body: str, full_text: str
    ) -> List[Tuple[int, str, int, int]]:
        """Split a note into ``(chunk_index, text, start_offset, end_offset)`` spans."""
        if not full_text:
            return []
        if len(full_text) <= SHORT_NOTE_THRESHOLD:
            return [(0, full_text, 0, len(full_text))]
        paragraphs = self._split_into_paragraphs(body)
        chunk_texts = self._merge_paragraphs(paragraphs)
        spans: List[Tuple[int, str, int, int]] = []
        cursor = 0
        for i, chunk_text in enumerate(chunk_texts):
            text = f"{title} {chunk_text}" if i == 0 else chunk_text
            start_off = body.find(chunk_text, cursor)
            if start_off < 0:
                start_off = cursor
            end_off = start_off + len(chunk_text)
            cursor = end_off
            spans.append((i, text, start_off, end_off))
        return spans

    def _split_into_paragraphs(self, text: str) -> List[str]:
        blocks = re.split(r"\n\s*\n|\n(?=#{1,3}\s)|\n(?=[-*]\s)", text)
        return [b.strip() for b in blocks if b.strip()]

    def _merge_paragraphs(self, paragraphs: List[str]) -> List[str]:
        if not paragraphs:
            return []

        chunks = []
        current = paragraphs[0]

        for para in paragraphs[1:]:
            combined = f"{current}\n\n{para}"
            if len(combined) <= MAX_CHUNK_LENGTH:
                current = combined
            else:
                if len(current) >= MIN_CHUNK_LENGTH:
                    chunks.append(current)
                    current = para
                else:
                    current = combined

        if current.strip():
            if chunks and len(current) < MIN_CHUNK_LENGTH:
                chunks[-1] = f"{chunks[-1]}\n\n{current}"
            else:
                chunks.append(current)

        return chunks

    def load_or_compute_embeddings(self) -> None:
        if not self.chunks:
            from app.search import _model_dim

            self.chunk_embeddings = np.zeros((0, _model_dim(self.model)), dtype=np.float32)
            return
        if self.vector_store is not None:
            self._rebuild_chunk_embeddings_from_store()
            return
        texts = [c.text for c in self.chunks]
        self.chunk_embeddings = np.asarray(
            self.model.encode(texts, show_progress_bar=False), dtype=np.float32
        )

    def search_chunks(
        self, query: str, max_results: int = 10, threshold: float = 0.0
    ) -> List[Dict[str, Any]]:
        if self.chunk_embeddings is None or len(self.chunks) == 0:
            return []

        from sklearn.metrics.pairwise import cosine_similarity

        query_embedding = self.model.encode([query])
        similarities = cosine_similarity(query_embedding, self.chunk_embeddings)[0]

        note_best: Dict[str, Tuple[float, int]] = {}
        for i, score in enumerate(similarities):
            if score < threshold:
                continue
            note_id = self.chunks[i].note_id
            if note_id not in note_best or score > note_best[note_id][0]:
                note_best[note_id] = (float(score), i)

        ranked = sorted(note_best.items(), key=lambda x: x[1][0], reverse=True)

        results = []
        for note_id, (score, chunk_idx) in ranked[:max_results]:
            note = self._note_id_to_note.get(note_id)
            if not note:
                continue
            result = note.copy()
            result["score"] = score
            result["matched_chunk"] = self.chunks[chunk_idx].text
            result["chunk_index"] = self.chunks[chunk_idx].chunk_index
            results.append(result)

        return results

    # ------------------------------------------------------------------ #
    # Store-backed incremental interface (build / apply)
    # ------------------------------------------------------------------ #

    def _ensure_vector_store(self) -> None:
        if self.vector_store is None and self.sqlite_store is not None:
            from app.search import _model_dim

            self.vector_store = SQLiteVectorStore(
                self.sqlite_store,
                purpose="chunk",
                model_id=settings.embedding_model,
                preprocessing_version=f"chunk_{self.CHUNKING_VERSION}",
                dimension=_model_dim(self.model),
            )
        if self.vector_store is None:
            raise RuntimeError("ChunkingService requires a vector_store or sqlite_store.")

    def build(
        self,
        documents: List[Document],
        vector_store: Optional[VectorStore] = None,
        sqlite_store=None,
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Build or reload chunks & chunk vectors from SQLite."""
        if vector_store is not None:
            self.vector_store = vector_store
        if sqlite_store is not None:
            self.sqlite_store = sqlite_store
        self._ensure_vector_store()

        gen = (
            expected_generation
            if expected_generation is not None
            else (self.sqlite_store.corpus_generation() if self.sqlite_store is not None else None)
        )
        if gen is not None and self.sqlite_store is not None:
            if self.sqlite_store.corpus_generation() != int(gen):
                return False

        # Fast-path reload from SQLite when index_state is ready at current generation.
        if (
            self.sqlite_store is not None
            and expected_generation is None
            and hasattr(self.vector_store, "needs_rebuild")
            and not self.vector_store.needs_rebuild(self.INDEX_NAME)
        ):
            if self._load_from_sqlite(documents):
                return True

        self.chunks = []
        self._note_id_to_note = {}
        self._doc_chunk_ids = {}

        chunks_by_doc: Dict[str, List[Dict[str, Any]]] = {}
        for doc in documents:
            doc_rows = self._index_document_chunks(doc)
            if doc.id and doc_rows:
                chunks_by_doc[doc.id] = doc_rows

        return self._rebuild_chunk_embeddings_from_store(
            expected_generation=gen,
            chunks_by_doc=chunks_by_doc,
            replace_all=True,
        )

    def apply(
        self,
        change_set: ChangeSet,
        vector_store: Optional[VectorStore] = None,
        sqlite_store=None,
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Incremental update for ``added ∪ updated`` and ``removed`` documents."""
        if vector_store is not None:
            self.vector_store = vector_store
        if sqlite_store is not None:
            self.sqlite_store = sqlite_store
        self._ensure_vector_store()

        gen = (
            expected_generation
            if expected_generation is not None
            else (self.sqlite_store.corpus_generation() if self.sqlite_store is not None else None)
        )
        if gen is not None and self.sqlite_store is not None:
            if self.sqlite_store.corpus_generation() != int(gen):
                return False

        removed_doc_ids = [doc.id for doc in change_set.removed if doc.id]
        updated_doc_ids = [doc.id for doc in change_set.updated if doc.id]
        dropped_chunk_ids: List[str] = []
        for doc_id in [*removed_doc_ids, *updated_doc_ids]:
            dropped_chunk_ids.extend(self._drop_document_chunks_in_memory(doc_id))

        chunks_by_doc: Dict[str, List[Dict[str, Any]]] = {}
        for doc in [*change_set.added, *change_set.updated]:
            doc_rows = self._index_document_chunks(doc)
            if doc.id:
                chunks_by_doc[doc.id] = doc_rows

        return self._rebuild_chunk_embeddings_from_store(
            expected_generation=gen,
            chunks_by_doc=chunks_by_doc,
            removed_doc_ids=removed_doc_ids,
            dropped_chunk_ids=dropped_chunk_ids,
            replace_all=False,
        )

    def _load_from_sqlite(self, documents: List[Document]) -> bool:
        """Hydrate ``self.chunks`` and ``self.chunk_embeddings`` from SQLite."""
        rows = self.sqlite_store.list_document_chunks(chunking_version=self.CHUNKING_VERSION)
        doc_by_id = {d.id: d for d in documents if d.id}
        self.chunks = []
        self._note_id_to_note = {}
        self._doc_chunk_ids = {}
        digests: List[str] = []

        for r in rows:
            doc_id = str(r["doc_id"])
            if doc_id not in self._note_id_to_note:
                doc_obj = doc_by_id.get(doc_id)
                if doc_obj is not None:
                    self._note_id_to_note[doc_id] = _doc_to_note_dict(doc_obj)
                else:
                    self._note_id_to_note[doc_id] = {
                        "id": doc_id,
                        "title": str(r.get("doc_title") or ""),
                        "content": "",
                        "created": str(r.get("doc_created_at") or ""),
                        "edited": str(r.get("doc_edited_at") or ""),
                        "tag": "",
                        "labels": [],
                    }
            chunk = NoteChunk(
                note_id=doc_id,
                chunk_index=int(r["chunk_index"]),
                text=str(r["text"]),
                title=self._note_id_to_note[doc_id].get("title", ""),
                created=self._note_id_to_note[doc_id].get("created", ""),
                edited=self._note_id_to_note[doc_id].get("edited", ""),
                start_offset=int(r.get("start_offset", 0)),
                end_offset=int(r.get("end_offset", 0)),
            )
            self.chunks.append(chunk)
            self._doc_chunk_ids.setdefault(doc_id, []).append(str(r["id"]))
            digests.append(str(r["text_digest"]))

        if not self.chunks:
            self.chunk_embeddings = np.zeros((0, self.vector_store.dim), dtype=np.float32)
            return True

        cached = self.vector_store.get(digests)
        if any(d not in cached for d in digests):
            return False
        self.chunk_embeddings = np.stack([cached[d] for d in digests]).astype(np.float32)
        return True

    def _index_document_chunks(self, doc: Document) -> List[Dict[str, Any]]:
        """Derive chunks for a document, append to ``self.chunks``, and return row dicts."""
        if not doc.id:
            return []
        note_dict = _doc_to_note_dict(doc)
        self._note_id_to_note[doc.id] = note_dict

        title = doc.title or ""
        body = doc.body or ""
        full_text = prepare_note_text(title, body)
        doc_rows = [
            self._append_chunk(doc.id, idx, text, title, note_dict, start_off, end_off)
            for idx, text, start_off, end_off in self._derive_chunk_spans(title, body, full_text)
        ]

        if doc_rows:
            self._doc_chunk_ids[doc.id] = [r["id"] for r in doc_rows]
        return doc_rows

    def _append_chunk(
        self,
        doc_id: str,
        chunk_index: int,
        text: str,
        title: str,
        note_dict: Dict[str, Any],
        start_offset: int,
        end_offset: int,
    ) -> Dict[str, Any]:
        from app.search import _hash_text

        chunk_id = f"{doc_id}:{self.CHUNKING_VERSION}:{chunk_index}"
        text_digest = _hash_text(text)
        self.chunks.append(
            NoteChunk(
                note_id=doc_id,
                chunk_index=chunk_index,
                text=text,
                title=title,
                created=note_dict.get("created", ""),
                edited=note_dict.get("edited", ""),
                tag=note_dict.get("tag", ""),
                start_offset=start_offset,
                end_offset=end_offset,
            )
        )
        return {
            "id": chunk_id,
            "chunk_index": chunk_index,
            "start_offset": start_offset,
            "end_offset": end_offset,
            "text": text,
            "text_digest": text_digest,
        }

    def _drop_document_chunks_in_memory(self, doc_id: str) -> List[str]:
        chunk_ids = self._doc_chunk_ids.pop(doc_id, [])
        if not chunk_ids:
            chunk_ids = [
                f"{c.note_id}:{self.CHUNKING_VERSION}:{c.chunk_index}"
                for c in self.chunks
                if c.note_id == doc_id
            ]
        self.chunks = [c for c in self.chunks if c.note_id != doc_id]
        self._note_id_to_note.pop(doc_id, None)
        return chunk_ids

    def _rebuild_chunk_embeddings_from_store(
        self,
        *,
        expected_generation: Optional[int] = None,
        chunks_by_doc: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        removed_doc_ids: List[str] = (),  # type: ignore[assignment]
        dropped_chunk_ids: List[str] = (),  # type: ignore[assignment]
        replace_all: bool = False,
    ) -> bool:
        """Compute missing chunk embeddings outside DB tx, then publish atomically."""
        if expected_generation is not None and self.sqlite_store is not None:
            if self.sqlite_store.corpus_generation() != int(expected_generation):
                return False

        from app.search import _hash_text

        owner_to_digest: Dict[str, str] = {}
        digests: List[str] = []
        for c in self.chunks:
            chunk_id = f"{c.note_id}:{self.CHUNKING_VERSION}:{c.chunk_index}"
            digest = _hash_text(c.text)
            digests.append(digest)
            owner_to_digest[chunk_id] = digest

        new_vecs_dict: Dict[str, np.ndarray] = {}
        if not self.chunks:
            self.chunk_embeddings = np.zeros((0, self.vector_store.dim), dtype=np.float32)
        else:
            unique_digests = list(dict.fromkeys(digests))
            cached = self.vector_store.get(unique_digests)
            missing_by_digest: Dict[str, str] = {}
            for chunk, digest in zip(self.chunks, digests):
                if digest not in cached and digest not in missing_by_digest:
                    missing_by_digest[digest] = chunk.text

            if missing_by_digest:
                if (
                    expected_generation is not None
                    and self.sqlite_store is not None
                    and hasattr(self.vector_store, "mark_index_building")
                ):
                    self.vector_store.mark_index_building(self.INDEX_NAME, expected_generation)
                missing_digests = list(missing_by_digest.keys())
                missing_texts = [missing_by_digest[d] for d in missing_digests]
                try:
                    new_vecs = np.asarray(self.model.encode(missing_texts), dtype=np.float32)
                except Exception:
                    if (
                        expected_generation is not None
                        and self.sqlite_store is not None
                        and hasattr(self.vector_store, "mark_index_failed")
                    ):
                        self.vector_store.mark_index_failed(self.INDEX_NAME, expected_generation)
                    raise
                for d, v in zip(missing_digests, new_vecs):
                    cached[d] = v
                    new_vecs_dict[d] = v

            self.chunk_embeddings = np.stack([cached[d] for d in digests]).astype(np.float32)

        chunk_corpus_hash = _hash_text("\n".join(sorted(c.text for c in self.chunks)))
        if (
            self.sqlite_store is not None
            and expected_generation is not None
            and hasattr(self.vector_store, "publish_index")
        ):
            with self.sqlite_store.transaction():
                if self.sqlite_store.corpus_generation() != int(expected_generation):
                    return False
                stale_chunk_ids = {cid for cid in dropped_chunk_ids if cid not in owner_to_digest}
                if not replace_all and chunks_by_doc is not None:
                    affected_docs = list(dict.fromkeys([*removed_doc_ids, *chunks_by_doc.keys()]))
                    if affected_docs:
                        for r in self.sqlite_store.list_document_chunks(
                            chunking_version=self.CHUNKING_VERSION,
                            doc_ids=affected_docs,
                        ):
                            cid = str(r["id"])
                            if cid not in owner_to_digest:
                                stale_chunk_ids.add(cid)
                        if removed_doc_ids:
                            # Include soft-deleted docs' persisted chunks (list_document_chunks filters deleted_at IS NULL).
                            conn = self.sqlite_store._conn()
                            for batch in self.sqlite_store._sql_chunks(list(removed_doc_ids)):
                                ph = ",".join("?" * len(batch))
                                for r in conn.execute(
                                    f"SELECT id FROM document_chunks WHERE chunking_version = ? AND doc_id IN ({ph})",
                                    [self.CHUNKING_VERSION, *batch],
                                ).fetchall():
                                    stale_chunk_ids.add(str(r[0]))
                ok = self.vector_store.publish_index(
                    self.INDEX_NAME,
                    int(expected_generation),
                    content_hash=chunk_corpus_hash,
                    row_count=len(self.chunks),
                    vectors=new_vecs_dict or None,
                    owner_type="chunk",
                    owner_to_digest=owner_to_digest,
                    removed_owner_ids=stale_chunk_ids,
                    replace_owners=replace_all,
                )
                if not ok:
                    return False
                if chunks_by_doc is not None:
                    return self.sqlite_store.publish_document_chunks(
                        int(expected_generation),
                        self.CHUNKING_VERSION,
                        chunks_by_doc,
                        replace_all=replace_all,
                        removed_doc_ids=removed_doc_ids,
                        profile_id=getattr(self.vector_store, "profile_id", None),
                        content_hash=chunk_corpus_hash,
                        index_name=self.INDEX_NAME,
                    )
                return True

        stale_in_mem = [cid for cid in dropped_chunk_ids if cid not in owner_to_digest]
        if new_vecs_dict:
            self.vector_store.upsert(new_vecs_dict)
        if replace_all and hasattr(self.vector_store, "replace_owner_refs"):
            self.vector_store.replace_owner_refs("chunk", owner_to_digest)
        else:
            if owner_to_digest and hasattr(self.vector_store, "bind_refs"):
                self.vector_store.bind_refs("chunk", owner_to_digest)
            if stale_in_mem and hasattr(self.vector_store, "drop_owners"):
                self.vector_store.drop_owners("chunk", stale_in_mem)
        return True


def _doc_to_note_dict(doc: Document) -> Dict[str, Any]:
    """Convert a Document to the dict shape ChunkingService consumes."""
    return {
        "id": doc.id,
        "title": doc.title or "",
        "content": doc.body or "",
        "content_hash": doc.content_hash,
        "created": doc.created_at.isoformat() if doc.created_at else "",
        "edited": doc.edited_at.isoformat() if doc.edited_at else "",
        "tag": "",
        "labels": list(doc.labels),
    }
