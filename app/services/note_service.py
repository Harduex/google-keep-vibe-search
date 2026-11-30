"""Note loading and tag management backed exclusively by SQLiteStore (RM-12)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from app.core.config import settings
from app.domain import Document, attachments_to_api
from app.ingest import IngestService
from app.services.tagging.preprocess import clean_note
from app.store import SQLiteStore, VectorStore


class NoteService:
    def __init__(self, store: SQLiteStore):
        if store is None:
            raise ValueError("NoteService requires an explicit SQLiteStore")
        self.store = store
        self.notes: List[Dict[str, Any]] = []
        self.note_tags: Dict[str, List[str]] = {}
        self.excluded_tags: Set[str] = set()
        self._id_index: Optional[Dict[str, str]] = None
        self._id_index_size: int = -1
        # Buffered deferred tag writes: provenance -> {doc_id: [tag_names]}
        self._pending_tag_writes: Dict[str, Dict[str, List[str]]] = {}

    def _refresh_tag_cache(self) -> None:
        self.note_tags = self.store.load_all_tags()
        self.excluded_tags = set(self.store.get_excluded_tags())

    def load_notes(
        self,
        force_refresh: bool = False,
        vector_store: Optional[VectorStore] = None,
        embedder=None,
        *,
        allow_ingest: bool = True,
    ) -> List[Dict[str, Any]]:
        """Load notes into self.notes from SQLiteStore.

        When ``allow_ingest`` is False (default production startup), reads strictly
        from the committed SQLite database without triggering a source import.
        """
        source_key = getattr(settings, "default_source_key", "keep")
        ids = self.store.list_ids(source_key)

        if allow_ingest and (force_refresh or not ids):
            pipeline = IngestService(self.store, vector_store, embedder)
            pipeline.ingest(
                source_key=source_key,
                importer_key="keep-takeout",
                path=settings.google_keep_path,
            )
            ids = self.store.list_ids(source_key)

        docs = self.store.get_many(ids)
        self.notes = [self._doc_to_dict(doc) for doc in docs]
        self.invalidate_id_index()
        return self.notes

    @staticmethod
    def _doc_to_dict(doc: Document) -> Dict[str, Any]:
        title = doc.title or ""
        body = doc.body or ""
        cleaned = clean_note(f"{title} {body}".strip())
        out = {
            "id": doc.id,
            "external_id": doc.external_id,
            "title": title,
            "content": body,
            "cleaned_text": cleaned,
            "created": doc.created_at.isoformat() if doc.created_at else "",
            "edited": doc.edited_at.isoformat() if doc.edited_at else "",
            "labels": list(doc.labels),
            # The client filters on attachment.mimetype and builds URLs from
            # attachment.filePath; handing it the raw dataclass (path/mime) made every
            # image silently disappear from the note cards.
            "attachments": attachments_to_api(getattr(doc, "attachments", []) or []),
        }
        if doc.extra:
            for k, v in doc.extra.items():
                if k not in out:
                    out[k] = v
            out["archived"] = doc.extra.get("archived", doc.extra.get("isArchived", False))
            out["pinned"] = doc.extra.get("pinned", doc.extra.get("isPinned", False))
        else:
            out["archived"] = False
            out["pinned"] = False
        return out

    def load_tags(self) -> None:
        self._refresh_tag_cache()
        print(f"Loaded {len(self.note_tags)} note tags and {len(self.excluded_tags)} excluded tags")

    def seed_tags_from_labels(self) -> int:
        doc_labels: Dict[str, List[str]] = {}
        for note in self.notes:
            labels = [lbl for lbl in (note.get("labels") or []) if lbl]
            note_id = note.get("id")
            if note_id and labels:
                doc_labels[note_id] = labels

        if not doc_labels:
            return 0

        notes_seeded = self.store.seed_source_labels(doc_labels)
        if notes_seeded:
            self._refresh_tag_cache()
        return notes_seeded

    def excluded_note_count(self) -> int:
        if not self.excluded_tags:
            return 0
        return sum(
            1 for tags in self.note_tags.values() if any(t in self.excluded_tags for t in tags)
        )

    def filter_by_excluded_tags(self, notes_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not self.excluded_tags:
            return notes_list
        return [
            note
            for note in notes_list
            if not any(t in self.excluded_tags for t in self.note_tags.get(note.get("id"), []))
        ]

    def _build_id_index(self) -> None:
        """Map both id and external_id to the canonical id, in one pass."""
        index: Dict[str, str] = {}
        for n in self.notes:
            canonical = n.get("id")
            if not canonical:
                continue
            index[canonical] = canonical
            ext = n.get("external_id")
            if ext:
                index.setdefault(ext, canonical)
        self._id_index = index
        self._id_index_size = len(self.notes)

    def invalidate_id_index(self) -> None:
        """Drop the id index. Call after replacing or mutating ``notes``."""
        self._id_index = None
        self._id_index_size = -1

    def _resolve_note_id(self, nid: str) -> Optional[str]:
        """Canonical id for an id or external_id, or None."""
        if self._id_index is None or self._id_index_size != len(self.notes):
            self._build_id_index()
        resolved = self._id_index.get(nid) if self._id_index else None
        if resolved is None and not self.notes:
            resolved = self.store.resolve_live_doc_ids([nid]).get(nid)
        return resolved

    def _flush_pending_writes(
        self,
        extra: Optional[Dict[str, Dict[str, List[str]]]] = None,
        *,
        record_undo: bool = True,
    ) -> None:
        merged: Dict[str, Dict[str, List[str]]] = {}
        for source in (self._pending_tag_writes, extra or {}):
            for prov, by_doc in source.items():
                target = merged.setdefault(prov, {})
                for doc_id, tags in by_doc.items():
                    lst = target.setdefault(doc_id, [])
                    for t in tags:
                        if t not in lst:
                            lst.append(t)
        if not merged:
            return
        with self.store.transaction():
            first = True
            for prov, assignments in merged.items():
                self.store.add_doc_tags(
                    assignments,
                    provenance=prov,
                    record_undo=record_undo and first,
                )
                first = False
        self._pending_tag_writes.clear()
        self._refresh_tag_cache()

    def persist_tags(self) -> None:
        """Commit buffered deferred tag assignments to SQLite in one transaction."""
        self._flush_pending_writes(record_undo=True)

    def tag_notes(
        self,
        note_ids: List[str],
        tag_name: str,
        save: bool = True,
        *,
        provenance: str = "manual",
    ) -> int:
        """Apply one tag to many notes.

        ``save=False`` buffers the assignment in memory until ``persist_tags()``
        commits all buffered mutations in one SQLite transaction.
        """
        resolved = [self._resolve_note_id(nid) for nid in note_ids]
        invalid_ids = [nid for nid, r in zip(note_ids, resolved) if r is None]
        if invalid_ids:
            raise ValueError(f"Invalid note IDs: {invalid_ids}")

        if save:
            extra: Dict[str, List[str]] = {}
            for r_id in resolved:
                if r_id is not None:
                    lst = extra.setdefault(r_id, [])
                    if tag_name not in lst:
                        lst.append(tag_name)
            self._flush_pending_writes(extra={provenance: extra}, record_undo=True)
        else:
            prov_bucket = self._pending_tag_writes.setdefault(provenance, {})
            for r_id in resolved:
                if r_id is not None:
                    buf = prov_bucket.setdefault(r_id, [])
                    if tag_name not in buf:
                        buf.append(tag_name)
                    mem = self.note_tags.setdefault(r_id, [])
                    if tag_name not in mem:
                        mem.append(tag_name)

        return len(note_ids)

    def apply_proposals(
        self, actions: List[Any], *, idempotency_key: Optional[str] = None
    ) -> Dict[str, Any]:
        result = self.store.apply_proposals_tx(
            actions,
            idempotency_key=idempotency_key,
            resolve_id=self._resolve_note_id,
        )
        self._refresh_tag_cache()
        return result

    def undo_last_tag_change(self) -> Optional[Dict[str, Any]]:
        restored = self.store.restore_latest_tag_undo_snapshot()
        if restored is not None:
            self._refresh_tag_cache()
        return restored

    def get_all_tags(self) -> List[Dict[str, Any]]:
        tag_counts: Dict[str, int] = {}
        for tag_list in self.note_tags.values():
            for tag_name in tag_list:
                tag_counts[tag_name] = tag_counts.get(tag_name, 0) + 1

        tags = [{"name": name, "count": count} for name, count in tag_counts.items()]
        tags.sort(key=lambda x: x["name"])
        return tags

    def tag_coverage(self) -> Dict[str, Any]:
        """Corpus-level tagging counts for the Organize panel's info section."""
        live_ids = {n.get("id") for n in self.notes}
        tagged = 0
        assignments = 0
        for note_id, tags in self.note_tags.items():
            if note_id not in live_ids or not tags:
                continue
            tagged += 1
            assignments += len(tags)

        total = len(self.notes)
        distinct = len({t for tags in self.note_tags.values() for t in tags})
        return {
            "total_notes": total,
            "tagged_notes": tagged,
            "untagged_notes": total - tagged,
            "distinct_tags": distinct,
            "assignments": assignments,
            "excluded_tags": len(self.excluded_tags),
            "avg_tags_per_tagged_note": round(assignments / tagged, 2) if tagged else 0.0,
            "tagged_pct": round(100 * tagged / total, 1) if total else 0.0,
        }

    def sample_notes_for_tag(self, tag_name: str, limit: int = 5) -> List[Dict[str, Any]]:
        """A few notes carrying ``tag_name``, truncated for preview."""
        tagged = {nid for nid, tags in self.note_tags.items() if tag_name in tags}
        if not tagged:
            raise KeyError(tag_name)

        samples: List[Dict[str, Any]] = []
        for note in self.notes:
            if note.get("id") not in tagged:
                continue
            samples.append(
                {
                    "id": note.get("id", ""),
                    "title": note.get("title", ""),
                    "content": (note.get("content") or "")[:200],
                }
            )
            if len(samples) >= limit:
                break
        return samples

    def get_excluded_tags(self) -> List[str]:
        return sorted(self.excluded_tags)

    def set_excluded_tags(self, excluded: List[str]) -> None:
        self.excluded_tags = set(self.store.set_excluded_tags(excluded))

    def remove_tag_from_note(self, note_id: str, tag_name: str) -> str:
        resolved_id = self._resolve_note_id(note_id) or note_id
        self.store.remove_tag_from_doc(resolved_id, tag_name, suppress=True)
        self._refresh_tag_cache()
        return tag_name

    def remove_tag_from_all(self, tag_name: str) -> int:
        notes_updated = self.store.remove_tag_from_all_docs(tag_name, suppress=True)
        self._refresh_tag_cache()
        return notes_updated

    def remove_all_tags(self) -> int:
        """Remove every tag from every note and clear excluded tags."""
        distinct = self.store.remove_all_tags()
        self._refresh_tag_cache()
        return distinct

    def enrich_with_tags(self, notes_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for note in notes_list:
            note_id = note.get("id")
            note["tags"] = self.note_tags.get(note_id, [])
        return notes_list

    def rename_tag(self, old_name: str, new_name: str) -> int:
        notes_updated = self.store.rename_tag_all(old_name, new_name)
        self._refresh_tag_cache()
        return notes_updated

    def get_all_notes_with_metadata(self) -> List[Dict[str, Any]]:
        all_notes = []
        for note in self.notes:
            note_copy = note.copy()
            note_copy.pop("score", None)
            note_id = note_copy.get("id")
            note_copy["tags"] = self.note_tags.get(note_id, [])
            note_copy.pop("matched_image", None)
            all_notes.append(note_copy)
        return self.filter_by_excluded_tags(all_notes)
