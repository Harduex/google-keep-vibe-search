"""Import normalized source documents into content-addressed storage.

The import contract is recorded in
``docs/adrs/ADR-0001-document-storage-and-indexing.md``. A same-hash document
retains its identity and vectors. A changed hash is updated. Missing live
documents remain in the library: an export is input, not a deletion mirror.
A same-hash restored document is reported in the added bucket.

Document changes commit in one SQLite transaction before missing vectors are
embedded and written. An embedding failure can therefore leave committed
documents awaiting indexing. Vectors use content hashes to avoid recomputing
embeddings already present in the selected store.

Diagnostics contain structural metadata such as counts, hashes, timings, and
exception types. Note titles, bodies, and prompts remain private.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional, Protocol

import numpy as np

from app.core.import_progress import report_import_progress
from app.core.redact import safe_exc
from app.domain import ChangeSet, Document, SourceDoc, content_hash, stable_id
from app.importers import get_importer, scan
from app.services.tagging.preprocess import note_vector_digest, prepare_note_text
from app.store import SQLiteStore, VectorStore
from app.store.matching import match_replacement
from app.store.privacy import private_temp_dir, validate_containment
from app.store.sqlite import stable_attachment_id

log = logging.getLogger(__name__)


# The text shape we hash and embed. Centralised so ingest and search
# never disagree about what "the document text" is. Never logged.
def _embed_text(doc: Document) -> str:
    return prepare_note_text(doc.title, doc.body)


class Embedder(Protocol):
    """Minimal embedder interface the ingest pipeline needs.

    Only one method: embed a batch of pre-built strings and return a dense
    ``(N, dim)`` float matrix. Real implementations wrap SentenceTransformer;
    tests pass a deterministic hash→vector fake. The shape is intentionally
    narrower than ``app.search.SemanticEmbedder`` so ingest depends on the
    least surface that satisfies the contract.
    """

    def embed(self, texts: list[str]) -> np.ndarray: ...


# --------------------------------------------------------------------------- #
# SourceDoc → Document
# --------------------------------------------------------------------------- #


def to_documents(source_key: str, docs: Iterable[SourceDoc]) -> list[Document]:
    """Lift :class:`SourceDoc` instances into store-ready :class:`Document`s.

    ``id`` and ``content_hash`` are derived from ``source_key`` + the source
    doc's own fields, so two lifts of the same input produce byte-identical
    documents — the property the idempotence regression tests assert.
    """
    out: list[Document] = []
    for d in docs:
        out.append(
            Document(
                external_id=d.external_id,
                title=d.title,
                body=d.body,
                created_at=d.created_at,
                edited_at=d.edited_at,
                created_usec=d.created_usec,
                edited_usec=d.edited_usec,
                source_native_id=d.source_native_id,
                metadata_hash=_metadata_hash(d),
                attachments_hash=_attachments_hash(d.attachments),
                labels=list(d.labels),
                attachments=list(d.attachments),
                extra=dict(d.extra),
                id=stable_id(source_key, d.external_id),
                source_key=source_key,
                content_hash=content_hash(d.title, d.body),
            )
        )
    return out


def _metadata_hash(doc):
    payload = dict(
        created_usec=doc.created_usec,
        edited_usec=doc.edited_usec,
        created_at=doc.created_at.isoformat() if doc.created_at else None,
        edited_at=doc.edited_at.isoformat() if doc.edited_at else None,
        labels=doc.labels,
        extra=doc.extra,
        source_native_id=doc.source_native_id,
    )
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _attachments_hash(attachments):
    payload = [(a.original_name or a.path, a.mime, a.digest, a.byte_size) for a in attachments]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


# --------------------------------------------------------------------------- #
# Diff (pure — no I/O)
# --------------------------------------------------------------------------- #


def compute_change_set(
    incoming: list[Document],
    existing: list[Document],
) -> ChangeSet:
    """Build the :class:`ChangeSet` for one import pass.

    ``existing`` must include soft-deleted documents for the same
    ``source_key`` (callers load them with ``include_deleted=True``) so the
    restored-as-added branch is observable.

    A same-hash soft-deleted document is reported as ``added`` on restoration.
    A changed hash is reported as ``updated``. ``ChangeSet`` exposes these
    existing buckets for both cases.
    """
    existing_by_id = {d.id: d for d in existing}
    incoming_ids = {d.id for d in incoming}

    added: list[Document] = []
    updated: list[Document] = []
    unchanged: list[str] = []
    removed: list[Document] = []
    metadata_updated: list[Document] = []
    attachments_updated: list[Document] = []
    restored: list[Document] = []

    for d in incoming:
        prev = existing_by_id.get(d.id)
        if prev is None:
            added.append(d)
        elif prev.deleted_at is not None:
            # Same content, was soft-deleted — restoring. Reported as `added`,
            # since ChangeSet has no `restored` bucket. The round-trip contract
            # test proves tags survive the cycle.
            added.append(d)
            restored.append(d)
        else:
            if prev.content_hash != d.content_hash:
                updated.append(d)
            if prev.metadata_hash != d.metadata_hash:
                metadata_updated.append(d)
            if prev.attachments_hash != d.attachments_hash:
                attachments_updated.append(d)
            if (
                prev.content_hash == d.content_hash
                and prev.metadata_hash == d.metadata_hash
                and prev.attachments_hash == d.attachments_hash
            ):
                unchanged.append(d.id)

    for prev in existing:
        # Only currently-live docs can be newly removed; an already-deleted
        # doc that's still absent stays removed, not re-counted.
        if prev.id not in incoming_ids and prev.deleted_at is None:
            removed.append(prev)

    return ChangeSet(
        added=added,
        updated=updated,
        removed=removed,
        unchanged=unchanged,
        metadata_updated=metadata_updated,
        attachments_updated=attachments_updated,
        restored=restored,
    )


# --------------------------------------------------------------------------- #
# IngestService
# --------------------------------------------------------------------------- #


class IngestService:
    """The single writer. Owns the diff + apply pass against the store.

    Constructed once with the long-lived :class:`SQLiteStore`,
    :class:`VectorStore`, and an :class:`Embedder`. Each call to
    :meth:`ingest` runs one importer over one path for one ``source_key`` and
    returns the :class:`ChangeSet` it applied (or, for ``dry_run``, the one it
    would apply).
    """

    def __init__(
        self,
        store: SQLiteStore,
        vectors: VectorStore,
        embedder: Embedder,
    ):
        self._store = store
        self._vectors = vectors
        self._embedder = embedder

    # ------------------------------------------------------------------ #
    # Public surface
    # ------------------------------------------------------------------ #

    def ingest(
        self,
        source_key: str,
        importer_key: str,
        path: str | Path,
        dry_run: bool = False,
        *,
        skip_unchanged: bool = False,
    ) -> ChangeSet:
        """Run one import; returns the :class:`ChangeSet`.

        ``dry_run=True`` computes the diff without writing — the one-screen
        preview. The store and vector files are not touched.
        """
        started = time.monotonic()
        importer = get_importer(importer_key)
        path_obj = Path(path)

        if not path_obj.is_dir():
            raise FileNotFoundError("source directory unavailable")
        report_import_progress("scan")
        result = scan(importer, path_obj)
        report_import_progress("scan", docs=len(result.docs), skipped=len(result.skips))
        if any(item.reason in ("malformed", "unreadable", "not-a-note") for item in result.skips):
            raise ValueError("source scan incomplete")
        log.debug("ingest: scanned docs=%d skips=%d", len(result.docs), len(result.skips))
        if skip_unchanged and not dry_run:
            saved_fingerprint = self._store.get_import_fingerprint(source_key, importer_key)
            if saved_fingerprint is not None and saved_fingerprint == self._source_fingerprint(
                source_key, importer_key, path_obj, result.docs
            ):
                report_import_progress("unchanged-source")
                return ChangeSet(unchanged=self._store.list_ids(source_key))
        staging = private_temp_dir(self._store.path.parent)
        try:
            staged_docs, payloads = self._stage_attachments(path_obj, result.docs, staging)
            report_import_progress("normalize", docs=len(staged_docs))
            incoming = to_documents(source_key, staged_docs)
            existing = self._store.get_many(self._store.list_ids(source_key, include_deleted=True))
            report_import_progress("match", incoming=len(incoming), existing=len(existing))
            plan = match_replacement(
                incoming,
                existing,
                markdown=importer_key == "markdown-dir",
                observations=self._store.observations(source_key),
            )
            incoming = [
                replace(
                    doc,
                    attachments=[
                        replace(a, id=stable_attachment_id(doc.id, i))
                        for i, a in enumerate(doc.attachments)
                    ],
                )
                for doc in plan.documents
            ]
            change_set = compute_change_set(incoming, existing)
            change_set = replace(
                change_set,
                ambiguous=plan.ambiguous,
                removed=[],
            )
            report_import_progress(
                "diff",
                added=len(change_set.added),
                updated=len(change_set.updated),
                removed=len(change_set.removed),
                unchanged=len(change_set.unchanged),
                pending=len(change_set.ambiguous),
            )
            if dry_run:
                report_import_progress("dry-run-complete")
                return change_set
            report_import_progress("commit", docs=len(incoming), attachments=len(payloads))
            with self._store.transaction():
                self._store.ensure_source(
                    source_key, importer_key=importer_key, last_path=str(path_obj.resolve())
                )
                for digest, (payload_path, byte_size) in payloads.items():
                    self._store.put_attachment_payload(digest, payload_path, byte_size)
                self._store.upsert_many(incoming)
                self._store.soft_delete_many([doc.id for doc in change_set.removed])
                for doc in incoming:
                    self._store.replace_attachments(doc)
                counts = {
                    name: len(getattr(change_set, name))
                    for name in (
                        "added",
                        "updated",
                        "removed",
                        "unchanged",
                        "metadata_updated",
                        "attachments_updated",
                        "ambiguous",
                        "restored",
                    )
                }
                import_id = self._store.record_import(
                    source_key,
                    datetime.fromtimestamp(time.time(), timezone.utc),
                    counts,
                    importer_key=importer_key,
                )
                self._store.observe_documents(incoming, import_id)
                self._store.save_import_conflicts(plan.ambiguous, import_id)
                self._store._conn().execute(
                    "UPDATE sources SET last_checked_at=?,last_successful_import_id=? WHERE id=?",
                    (datetime.now(timezone.utc).isoformat(), import_id, source_key),
                )
                change_set = replace(change_set, import_id=import_id)
                committed_gen = self._store.corpus_generation()
            report_import_progress("commit-complete", generation=committed_gen)
        finally:
            shutil.rmtree(staging)
        self._embed_new_hashes(change_set, expected_generation=committed_gen)
        # Use the bytes actually staged, so a source edit during hashing cannot
        # mark different attachment bytes as successfully imported.
        fingerprint = self._source_fingerprint(source_key, importer_key, path_obj, staged_docs)
        self._store.set_import_fingerprint(
            source_key, importer_key, fingerprint, expected_generation=committed_gen
        )
        elapsed = time.monotonic() - started
        report_import_progress("complete", elapsed_ms=int(elapsed * 1000))
        log.info(
            "ingest: source_key=%s added=%d updated=%d removed=%d unchanged=%d " "elapsed_ms=%d",
            source_key,
            len(change_set.added),
            len(change_set.updated),
            len(change_set.removed),
            len(change_set.unchanged),
            int(elapsed * 1000),
        )
        return change_set

    @staticmethod
    def _source_fingerprint(source_key, importer_key, root, docs):
        records = []
        for doc in docs:
            attachments = []
            for attachment in doc.attachments:
                digest = attachment.digest
                if not digest:
                    source = validate_containment(root, attachment.path)
                    with source.open("rb") as reader:
                        digest = hashlib.file_digest(reader, "sha256").hexdigest()
                attachments.append(
                    (
                        attachment.original_name or Path(attachment.path).name,
                        attachment.mime,
                        digest,
                    )
                )
            records.append(
                (
                    doc.external_id,
                    content_hash(doc.title, doc.body),
                    _metadata_hash(doc),
                    attachments,
                )
            )
        payload = ("source_v1", source_key, importer_key, str(root.resolve()), sorted(records))
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _stage_attachments(root, docs, staging):
        staged, payloads = [], {}
        total = sum(len(doc.attachments) for doc in docs)
        processed = 0
        report_import_progress("attachments", current=0, total=total)
        for doc in docs:
            attachments = []
            for original in doc.attachments:
                source = validate_containment(root, original.path)
                target = staging / str(len(payloads))
                digest, size = hashlib.sha256(), 0
                with source.open("rb") as reader, target.open("wb") as writer:
                    while True:
                        block = reader.read(65536)
                        if not block:
                            break
                        digest.update(block)
                        writer.write(block)
                        size += len(block)
                key = digest.hexdigest()
                if key in payloads:
                    target.unlink()
                else:
                    payloads[key] = (target, size)
                attachments.append(
                    replace(
                        original,
                        path=original.original_name or Path(original.path).name,
                        original_name=original.original_name or Path(original.path).name,
                        digest=key,
                        byte_size=size,
                    )
                )
                processed += 1
                if processed % 25 == 0 or processed == total:
                    report_import_progress("attachments", current=processed, total=total)
            staged.append(replace(doc, attachments=attachments))
        return staged, payloads

    def ingest_streaming(
        self,
        source_key: str,
        importer_key: str,
        path: str | Path,
        dry_run: bool = False,
    ) -> Iterator[bytes]:
        """NDJSON-streaming variant. Reuses the existing ``StreamingProtocol``
        message types (``phase`` / ``done`` / ``error``) so the client does
        not have to learn a second protocol.

        Yields ``bytes`` chunks (one NDJSON frame each) suitable for
        ``StreamingResponse(media_type="application/x-ndjson")``.
        """
        # Local import keeps the protocol lazy: importing app.routes.chat at
        # module load would pull litellm into every test that touches ingest.
        from app.services.streaming_protocol import StreamingProtocol

        proto = StreamingProtocol()
        try:
            yield proto.phase("scan", detail=f"importer={importer_key}")
            cs = self.ingest(source_key, importer_key, path, dry_run=dry_run)
            yield proto.phase(
                "diff",
                detail=(
                    f"added={len(cs.added)} updated={len(cs.updated)} "
                    f"removed={len(cs.removed)} unchanged={len(cs.unchanged)}"
                ),
            )
            # Reuse the ``done`` frame type — its ``full_response`` slot
            # carries the per-bucket counts as a short structural string. No
            # note text is ever placed in this frame.
            done_msg = (
                f"added={len(cs.added)} updated={len(cs.updated)} "
                f"removed={len(cs.removed)} unchanged={len(cs.unchanged)} "
                f"dry_run={dry_run}"
            )
            yield proto.done(done_msg, citations=[])
        except Exception as e:  # pragma: no cover - exercised via route
            log.warning(
                "ingest stream failed: source_key=%s importer=%s exc=%s",
                source_key,
                importer_key,
                type(e).__name__,
            )
            yield proto.error(f"ingest failed: {safe_exc(e)}")
            raise

    # ------------------------------------------------------------------ #
    # Apply (private)
    # ------------------------------------------------------------------ #

    def _embed_new_hashes(
        self,
        change_set: ChangeSet,
        *,
        expected_generation: Optional[int] = None,
    ) -> None:
        """Embed only docs whose canonical digest is absent from the store.

        All model inference executes strictly outside SQLite write transactions.
        """
        if self._vectors is None:
            return

        if (
            expected_generation is not None
            and self._store.corpus_generation() != expected_generation
        ):
            log.debug("ingest: skipping stale vector write before encode")
            return

        removed_ids = [d.id for d in change_set.removed if d.id]
        empty_updated_ids: list[str] = []
        hash_to_doc: dict[str, Document] = {}
        owner_to_digest: dict[str, str] = {}
        updated_ids = {d.id for d in change_set.updated if d.id}
        for d in [*change_set.added, *change_set.updated]:
            if not _embed_text(d).strip():
                if d.id and d.id in updated_ids:
                    empty_updated_ids.append(d.id)
                continue
            digest = note_vector_digest(d)
            hash_to_doc.setdefault(digest, d)
            if d.id:
                owner_to_digest[d.id] = digest

        all_drop_ids = list(dict.fromkeys([*removed_ids, *empty_updated_ids]))
        missing = [h for h in hash_to_doc if h not in self._vectors]
        id_to_vec: dict[str, np.ndarray] = {}
        report_import_progress("embed", current=0, total=len(missing))

        if missing and self._embedder is not None:
            if expected_generation is not None and hasattr(self._vectors, "mark_index_building"):
                self._vectors.mark_index_building("vibe_search", expected_generation)
            fn = getattr(self._embedder, "embed", None) or getattr(self._embedder, "encode")
            try:
                for start in range(0, len(missing), 128):
                    batch = missing[start : start + 128]
                    matrix = fn([_embed_text(hash_to_doc[h]) for h in batch])
                    if matrix.shape[0] != len(batch):
                        raise ValueError(
                            f"embedder returned {matrix.shape[0]} rows for {len(batch)} inputs"
                        )
                    id_to_vec.update(
                        {h: np.asarray(matrix[i], dtype=np.float32) for i, h in enumerate(batch)}
                    )
                    report_import_progress("embed", current=start + len(batch), total=len(missing))
            except Exception:
                report_import_progress("embed-failed", current=len(id_to_vec), total=len(missing))
                if expected_generation is not None and hasattr(self._vectors, "mark_index_failed"):
                    self._vectors.mark_index_failed("vibe_search", expected_generation)
                raise
            if (
                expected_generation is not None
                and self._store.corpus_generation() != expected_generation
            ):
                log.debug("ingest: skipping stale vector publish after encode")
                return
            log.debug(
                "ingest: embedded docs=%d unique_hashes=%d",
                len(missing),
                len(missing),
            )

        if missing and self._embedder is None:
            missing_set = set(missing)
            present_refs = {
                oid: digest for oid, digest in owner_to_digest.items() if digest not in missing_set
            }
            if all_drop_ids and hasattr(self._vectors, "drop_owners"):
                self._vectors.drop_owners("doc", all_drop_ids)
            if present_refs and hasattr(self._vectors, "bind_refs"):
                self._vectors.bind_refs("doc", present_refs, corpus_generation=expected_generation)
            return

        report_import_progress("publish", vectors=len(id_to_vec), references=len(owner_to_digest))
        if expected_generation is not None and hasattr(self._vectors, "publish_index"):
            live_count = len(self._store.list_ids(include_deleted=False))
            self._vectors.publish_index(
                "vibe_search",
                int(expected_generation),
                row_count=live_count,
                vectors=id_to_vec or None,
                owner_type="doc",
                owner_to_digest=owner_to_digest or None,
                removed_owner_ids=all_drop_ids,
                replace_owners=False,
            )
            return

        if all_drop_ids and hasattr(self._vectors, "drop_owners"):
            self._vectors.drop_owners("doc", all_drop_ids)
        if id_to_vec:
            self._vectors.upsert(id_to_vec)
        if owner_to_digest and hasattr(self._vectors, "bind_refs"):
            self._vectors.bind_refs("doc", owner_to_digest, corpus_generation=expected_generation)


# --------------------------------------------------------------------------- #
# Helpers used by routes / lifespan
# --------------------------------------------------------------------------- #


def default_import(
    store: SQLiteStore,
    vectors: VectorStore,
    embedder: Embedder,
    source_key: str,
    path: str | Path,
    importer_key: str = "keep-takeout",
) -> Optional[ChangeSet]:
    """Run one import only if the store is empty for ``source_key``.

    Used by the app's startup to make ``$GOOGLE_KEEP_PATH`` a *default source*
    rather than the corpus definition: on first boot, if nothing is imported
    yet and the path is configured, run one import. Subsequent boots skip
    this entirely.
    """
    if not path:
        return None
    existing = store.list_ids(source_key, include_deleted=False)
    if existing:
        return None
    service = IngestService(store, vectors, embedder)
    return service.ingest(source_key, importer_key, Path(path), dry_run=False)
