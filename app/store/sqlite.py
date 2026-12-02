"""Authoritative SQLite library store (RM-12).

Schema creation and evolution live exclusively in checked-in paired SQL files
under ``app/store/migrations/``; this module contains zero inline DDL.

Every connection enables:
- ``PRAGMA journal_mode=WAL`` (consistent reader snapshots during writes)
- ``PRAGMA foreign_keys=ON``
- ``PRAGMA synchronous=FULL`` (durable commits for user edits)
- ``PRAGMA temp_store=MEMORY`` (keep transient query tables off disk)
- ``PRAGMA busy_timeout=5000`` (bounded wait on writer contention)

Thread-local connections are tracked in a lock-protected registry so
:meth:`close_all` can release every worker-thread file handle cleanly before
restore or shutdown (critical on Windows).

This module never logs note text — only structural metadata (counts, ids,
hashes, timings, exception types).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from app.domain import Attachment, Document

from .migrations import IncompatibleSchemaError, init_library, validate_library_schema
from .privacy import harden_library_sidecars

log = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dt_to_str(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt is not None else None


def _str_to_dt(s: Optional[str]) -> Optional[datetime]:
    if s is None:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


@dataclass(frozen=True)
class QueryFilters:
    """Optional scoping for :meth:`SQLiteStore.query`."""

    tags: Optional[list[str]] = None
    require_all_tags: bool = False
    date_from: Optional[datetime] = None
    date_to: Optional[datetime] = None
    archived: Optional[bool] = None
    include_deleted: bool = False
    limit: Optional[int] = None


@dataclass(frozen=True)
class UpsertResult:
    """Outcome of an :meth:`SQLiteStore.upsert_many` call."""

    written: int
    added: int
    updated: int
    restored: int
    unchanged: int


class SQLiteStore:
    """Durable library store backed by one owner-private SQLite database."""

    def __init__(self, path: str | Path, *, create: bool = False):
        self._path = str(path)
        db_path = Path(self._path)
        if db_path.is_dir():
            raise IncompatibleSchemaError(
                "Selected library path is a directory, not a SQLite database."
            )
        if create and not db_path.exists():
            init_library(db_path)
        else:
            if db_path.exists():
                harden_library_sidecars(db_path)
            validate_library_schema(db_path)

        self._tls = threading.local()
        self._write_lock = threading.Lock()
        self._conn_lock = threading.Lock()
        self._all_conns: set[sqlite3.Connection] = set()
        self._closed = False

    @property
    def path(self) -> Path:
        return Path(self._path)

    # ------------------------------------------------------------------ #
    # Connection management
    # ------------------------------------------------------------------ #

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._path,
            check_same_thread=False,
            isolation_level=None,
            timeout=5.0,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA busy_timeout=5000")
            harden_library_sidecars(self._path)
        except BaseException:
            conn.close()
            raise
        with self._conn_lock:
            self._all_conns.add(conn)
        return conn

    def _conn(self) -> sqlite3.Connection:
        if self._closed:
            raise RuntimeError("SQLiteStore is closed")
        conn = getattr(self._tls, "conn", None)
        if conn is None:
            conn = self._open()
            self._tls.conn = conn
        return conn

    def close(self) -> None:
        """Close the calling thread's connection, if any."""
        conn = getattr(self._tls, "conn", None)
        if conn is not None:
            with self._conn_lock:
                self._all_conns.discard(conn)
            try:
                conn.close()
            finally:
                self._tls.conn = None

    def close_all(self) -> None:
        """Close every thread-local connection tracked by this store."""
        with self._write_lock:
            self._closed = True
            with self._conn_lock:
                conns = list(self._all_conns)
                self._all_conns.clear()
            for conn in conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._tls.conn = None

    @contextmanager
    def transaction(self):
        """Open one writer transaction (BEGIN IMMEDIATE)."""
        if getattr(self._tls, "in_tx", False):
            yield self
            return
        with self._write_lock:
            conn = self._conn()
            conn.execute("BEGIN IMMEDIATE")
            self._tls.in_tx = True
            try:
                yield self
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                self._tls.in_tx = False

    # ------------------------------------------------------------------ #
    # Library metadata & sources
    # ------------------------------------------------------------------ #

    def schema_version(self) -> int:
        """Return the highest applied migration version from ``schema_migrations``."""
        row = (
            self._conn()
            .execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def corpus_generation(self) -> int:
        """Return the monotonic corpus generation counter."""
        row = (
            self._conn()
            .execute("SELECT value FROM library_meta WHERE key = 'corpus_generation'")
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def bump_corpus_generation(self) -> int:
        """Increment and return ``corpus_generation`` inside a writer tx."""
        if getattr(self._tls, "in_tx", False):
            return self._bump_generation_impl()
        with self.transaction():
            return self._bump_generation_impl()

    def get_import_fingerprint(self, source_key: str, importer_key: str) -> Optional[str]:
        key = json.dumps(["import_fingerprint", source_key, importer_key])
        row = self._conn().execute("SELECT value FROM library_meta WHERE key=?", (key,)).fetchone()
        return row[0] if row is not None else None

    def set_import_fingerprint(
        self, source_key: str, importer_key: str, fingerprint: str, *, expected_generation: int
    ) -> None:
        key = json.dumps(["import_fingerprint", source_key, importer_key])
        with self.transaction():
            if self.corpus_generation() != expected_generation:
                return
            self._conn().execute(
                "INSERT INTO library_meta(key,value,updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (key, fingerprint, _utc_now()),
            )

    def _bump_generation_impl(self) -> int:
        conn = self._conn()
        current = self.corpus_generation()
        nxt = current + 1
        conn.execute(
            "INSERT INTO library_meta(key, value, updated_at) VALUES ('corpus_generation', ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (str(nxt), _utc_now()),
        )
        return nxt

    def ensure_source(
        self,
        source_key: str,
        *,
        importer_key: str = "keep-takeout",
        label: Optional[str] = None,
        last_path: Optional[str] = None,
    ) -> None:
        """Ensure a logical source row exists before writing dependent rows."""
        if getattr(self._tls, "in_tx", False):
            self._ensure_source_impl(source_key, importer_key, label, last_path)
            return
        with self.transaction():
            self._ensure_source_impl(source_key, importer_key, label, last_path)

    def _ensure_source_impl(
        self,
        source_key: str,
        importer_key: str,
        label: Optional[str],
        last_path: Optional[str],
    ) -> None:
        now = _utc_now()
        self._conn().execute(
            """
            INSERT INTO sources(id, importer_key, label, last_path, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                last_path = COALESCE(excluded.last_path, sources.last_path),
                updated_at = excluded.updated_at
            """,
            (source_key, importer_key, label or source_key, last_path, now, now),
        )

    def get_source(self, source_key: str) -> Optional[dict]:
        row = self._conn().execute("SELECT * FROM sources WHERE id = ?", (source_key,)).fetchone()
        return dict(row) if row is not None else None

    def list_sources(self) -> list[dict]:
        rows = self._conn().execute("SELECT * FROM sources ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def count_documents(self, *, include_deleted: bool = False) -> int:
        sql = (
            "SELECT COUNT(*) FROM documents"
            if include_deleted
            else "SELECT COUNT(*) FROM documents WHERE deleted_at IS NULL"
        )
        return int(self._conn().execute(sql).fetchone()[0])

    def count_pending_conflicts(self) -> int:
        row = (
            self._conn()
            .execute("SELECT COUNT(*) FROM import_conflicts WHERE status = 'pending'")
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    # ------------------------------------------------------------------ #
    # Documents
    # ------------------------------------------------------------------ #

    def get(self, doc_id: str) -> Optional[Document]:
        """Return the document with ``doc_id``, or ``None`` if absent."""
        row = (
            self._conn()
            .execute(
                "SELECT * FROM documents WHERE id = ?",
                (doc_id,),
            )
            .fetchone()
        )
        return self._row_to_doc(row) if row is not None else None

    def get_many(self, doc_ids: Iterable[str]) -> list[Document]:
        ids = list(doc_ids)
        if not ids:
            return []
        ph = ",".join("?" * len(ids))
        rows = self._conn().execute(f"SELECT * FROM documents WHERE id IN ({ph})", ids).fetchall()
        by_id = {r["id"]: r for r in rows}
        return [self._row_to_doc(by_id[i]) for i in ids if i in by_id]

    def upsert_many(self, docs: Iterable[Document]) -> UpsertResult:
        """Idempotently upsert documents keyed by durable ``id``."""
        docs = list(docs)
        if not docs:
            return UpsertResult(0, 0, 0, 0, 0)

        if getattr(self._tls, "in_tx", False):
            return self._upsert_impl(docs)
        with self.transaction():
            return self._upsert_impl(docs)

    def _upsert_impl(self, docs: list[Document]) -> UpsertResult:
        conn = self._conn()
        for source_key in dict.fromkeys(d.source_key for d in docs):
            self._ensure_source_impl(source_key, "keep-takeout", None, None)

        ids = [d.id for d in docs]
        placeholders = ",".join("?" * len(ids))
        existing = {
            r["id"]: r
            for r in conn.execute(
                f"SELECT id, content_hash, metadata_hash, attachments_hash, deleted_at "
                f"FROM documents WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
        }
        added = updated = restored = unchanged = 0
        to_insert: list[tuple] = []
        to_update: list[tuple] = []
        now = _utc_now()
        for d in docs:
            row = existing.get(d.id)
            if row is None:
                to_insert.append(self._doc_to_row(d, deleted_at=None, updated_at=now))
                added += 1
            elif (
                row["content_hash"] != d.content_hash
                or row["metadata_hash"] != d.metadata_hash
                or row["attachments_hash"] != d.attachments_hash
                or conn.execute("SELECT external_id FROM documents WHERE id=?", (d.id,)).fetchone()[
                    0
                ]
                != d.external_id
            ):
                to_update.append(self._doc_to_row(d, deleted_at=None, updated_at=now))
                updated += 1
            elif row["deleted_at"] is not None:
                to_update.append(self._doc_to_row(d, deleted_at=None, updated_at=now))
                restored += 1
            else:
                unchanged += 1

        if to_insert:
            conn.executemany(
                "INSERT INTO documents (id, source_key, external_id, source_native_id, "
                "title, body, created_at, created_usec, edited_at, edited_usec, "
                "labels_json, attachments_json, extra_json, content_hash, metadata_hash, "
                "attachments_hash, deleted_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                to_insert,
            )
        if to_update:
            conn.executemany(
                "UPDATE documents SET source_key=?, external_id=?, source_native_id=?, "
                "title=?, body=?, created_at=?, created_usec=?, edited_at=?, edited_usec=?, "
                "labels_json=?, attachments_json=?, extra_json=?, content_hash=?, "
                "metadata_hash=?, attachments_hash=?, deleted_at=?, updated_at=? WHERE id=?",
                [(*row[1:], row[0]) for row in to_update],
            )
        written = added + updated + restored
        if written:
            self._bump_generation_impl()
            log.debug(
                "upsert_many: written=%d added=%d updated=%d restored=%d unchanged=%d",
                written,
                added,
                updated,
                restored,
                unchanged,
            )
        return UpsertResult(written, added, updated, restored, unchanged)

    def soft_delete_many(
        self, doc_ids: Iterable[str], deleted_at: Optional[datetime] = None
    ) -> int:
        """Soft-delete documents by id; ``doc_tags`` rows are preserved."""
        ids = list(doc_ids)
        if not ids:
            return 0
        ts = _dt_to_str(deleted_at) or _utc_now()
        if getattr(self._tls, "in_tx", False):
            return self._soft_delete_impl(ids, ts)
        with self.transaction():
            return self._soft_delete_impl(ids, ts)

    def _soft_delete_impl(self, ids: list[str], ts: str) -> int:
        ph = ",".join("?" * len(ids))
        cur = self._conn().execute(
            f"UPDATE documents SET deleted_at = ?, updated_at = ? "
            f"WHERE id IN ({ph}) AND deleted_at IS NULL",
            [ts, _utc_now(), *ids],
        )
        changed = cur.rowcount or 0
        if changed:
            self._bump_generation_impl()
        return changed

    def restore_many(self, doc_ids: Iterable[str]) -> int:
        """Clear ``deleted_at`` for the given ids. Returns the count restored."""
        ids = list(doc_ids)
        if not ids:
            return 0
        if getattr(self._tls, "in_tx", False):
            return self._restore_impl(ids)
        with self.transaction():
            return self._restore_impl(ids)

    def _restore_impl(self, ids: list[str]) -> int:
        ph = ",".join("?" * len(ids))
        cur = self._conn().execute(
            f"UPDATE documents SET deleted_at = NULL, updated_at = ? "
            f"WHERE id IN ({ph}) AND deleted_at IS NOT NULL",
            [_utc_now(), *ids],
        )
        changed = cur.rowcount or 0
        if changed:
            self._bump_generation_impl()
        return changed

    def list_ids(
        self, source_key: Optional[str] = None, include_deleted: bool = False
    ) -> list[str]:
        """Return document ids, optionally scoped to ``source_key``."""
        where = ["1 = 1"]
        params: list[Any] = []
        if source_key is not None:
            where.append("source_key = ?")
            params.append(source_key)
        if not include_deleted:
            where.append("deleted_at IS NULL")
        sql = f"SELECT id FROM documents WHERE {' AND '.join(where)} ORDER BY id"
        return [r[0] for r in self._conn().execute(sql, params).fetchall()]

    def query(self, filters: Optional[QueryFilters] = None) -> list[Document]:
        """Return documents matching ``filters`` (tag / date / archived)."""
        f = filters or QueryFilters()
        where = ["1 = 1"]
        params: list[Any] = []
        if not f.include_deleted:
            where.append("d.deleted_at IS NULL")
        if f.archived is not None:
            where.append("COALESCE(json_extract(d.extra_json, '$.archived'), 0) = ?")
            params.append(1 if f.archived else 0)
        if f.date_from is not None:
            where.append("d.edited_at >= ?")
            params.append(_dt_to_str(f.date_from))
        if f.date_to is not None:
            where.append("d.edited_at <= ?")
            params.append(_dt_to_str(f.date_to))
        if f.tags:
            if f.require_all_tags:
                ph = ",".join("?" * len(f.tags))
                where.append(
                    f"(SELECT COUNT(*) FROM doc_tags dt JOIN tags t ON t.id = dt.tag_id "
                    f"WHERE dt.doc_id = d.id AND t.name IN ({ph})) = ?"
                )
                params.extend(f.tags)
                params.append(len(f.tags))
            else:
                ph = ",".join("?" * len(f.tags))
                where.append(
                    f"EXISTS (SELECT 1 FROM doc_tags dt JOIN tags t ON t.id = dt.tag_id "
                    f"WHERE dt.doc_id = d.id AND t.name IN ({ph}))"
                )
                params.extend(f.tags)

        sql = "SELECT d.* FROM documents d WHERE " + " AND ".join(where)
        sql += " ORDER BY d.id"
        if f.limit is not None:
            sql += " LIMIT ?"
            params.append(f.limit)
        rows = self._conn().execute(sql, params).fetchall()
        return [self._row_to_doc(r) for r in rows]

    # ------------------------------------------------------------------ #
    # Tags, provenance, suppressions, exclusions & undo snapshots
    # ------------------------------------------------------------------ #

    def _ensure_tag_id(self, name: str, now: Optional[str] = None) -> int:
        conn = self._conn()
        ts = now or _utc_now()
        conn.execute(
            "INSERT INTO tags(name, created_at) VALUES(?, ?) "
            "ON CONFLICT(name) DO UPDATE SET name=name",
            (name, ts),
        )
        return int(conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()[0])

    def _resolve_live_doc_ids_impl(self, note_ids: Iterable[str]) -> dict[str, Optional[str]]:
        """Map each requested id or external_id to canonical live doc id, or None."""
        keys = list(dict.fromkeys(str(k) for k in note_ids if k))
        if not keys:
            return {}
        conn = self._conn()
        by_canonical: dict[str, str] = {}
        by_external: dict[str, str] = {}
        for batch in self._sql_chunks(keys, size=450):
            ph = ",".join("?" * len(batch))
            for row in conn.execute(
                f"SELECT id, external_id FROM documents "
                f"WHERE deleted_at IS NULL AND (id IN ({ph}) OR external_id IN ({ph}))",
                [*batch, *batch],
            ).fetchall():
                cid = str(row["id"])
                ext = str(row["external_id"])
                by_canonical[cid] = cid
                if ext:
                    by_external.setdefault(ext, cid)
        return {k: by_canonical.get(k) or by_external.get(k) for k in keys}

    def resolve_live_doc_ids(self, note_ids: Iterable[str]) -> dict[str, Optional[str]]:
        return self._resolve_live_doc_ids_impl(note_ids)

    def load_all_tags(self) -> dict[str, list[str]]:
        rows = (
            self._conn()
            .execute(
                "SELECT dt.doc_id, t.name "
                "FROM doc_tags dt "
                "JOIN tags t ON t.id = dt.tag_id "
                "JOIN documents d ON d.id = dt.doc_id "
                "WHERE d.deleted_at IS NULL "
                "ORDER BY dt.doc_id, dt.rowid, t.name"
            )
            .fetchall()
        )
        result: dict[str, list[str]] = {}
        for r in rows:
            result.setdefault(str(r["doc_id"]), []).append(str(r["name"]))
        return result

    def load_tag_provenance(self, doc_id: str) -> dict[str, str]:
        rows = (
            self._conn()
            .execute(
                "SELECT t.name, dt.provenance "
                "FROM doc_tags dt JOIN tags t ON t.id = dt.tag_id "
                "WHERE dt.doc_id = ? ORDER BY t.name",
                (doc_id,),
            )
            .fetchall()
        )
        return {str(r["name"]): str(r["provenance"]) for r in rows}

    def load_suppressions(self) -> dict[str, set[str]]:
        rows = self._conn().execute("SELECT doc_id, tag_name FROM doc_tag_suppressions").fetchall()
        out: dict[str, set[str]] = {}
        for r in rows:
            out.setdefault(str(r["doc_id"]), set()).add(str(r["tag_name"]))
        return out

    def get_excluded_tags(self) -> list[str]:
        rows = (
            self._conn()
            .execute("SELECT name FROM tags WHERE is_excluded = 1 ORDER BY name")
            .fetchall()
        )
        return [str(r[0]) for r in rows]

    def set_excluded_tags(self, excluded: Iterable[str], *, record_undo: bool = True) -> list[str]:
        target = sorted({str(t).strip() for t in excluded if str(t).strip()})
        if getattr(self._tls, "in_tx", False):
            return self._set_excluded_tags_impl(target, record_undo=record_undo)
        with self.transaction():
            return self._set_excluded_tags_impl(target, record_undo=record_undo)

    def _set_excluded_tags_impl(self, target: list[str], *, record_undo: bool) -> list[str]:
        current = self.get_excluded_tags()
        if current == target:
            return current
        if record_undo:
            self._create_tag_undo_snapshot_impl("set_excluded_tags")
        conn = self._conn()
        now = _utc_now()
        conn.execute("UPDATE tags SET is_excluded = 0 WHERE is_excluded = 1")
        for name in target:
            tag_id = self._ensure_tag_id(name, now)
            conn.execute("UPDATE tags SET is_excluded = 1 WHERE id = ?", (tag_id,))
        return target

    def create_tag_undo_snapshot(self, reason: str) -> int:
        if getattr(self._tls, "in_tx", False):
            return self._create_tag_undo_snapshot_impl(reason)
        with self.transaction():
            return self._create_tag_undo_snapshot_impl(reason)

    def _create_tag_undo_snapshot_impl(self, reason: str) -> int:
        conn = self._conn()
        doc_tags = [
            [str(r[0]), str(r[1]), str(r[2]), r[3]]
            for r in conn.execute(
                "SELECT dt.doc_id, t.name, dt.provenance, dt.proposal_id "
                "FROM doc_tags dt JOIN tags t ON t.id = dt.tag_id "
                "ORDER BY dt.doc_id, t.name"
            ).fetchall()
        ]
        suppressions = [
            [str(r[0]), str(r[1])]
            for r in conn.execute(
                "SELECT doc_id, tag_name FROM doc_tag_suppressions ORDER BY doc_id, tag_name"
            ).fetchall()
        ]
        excluded_tags = self.get_excluded_tags()
        payload = json.dumps(
            {
                "doc_tags": doc_tags,
                "suppressions": suppressions,
                "excluded_tags": excluded_tags,
            }
        )
        cur = conn.execute(
            "INSERT INTO tag_undo_snapshots(reason, snapshot_json, created_at) VALUES (?, ?, ?)",
            (reason, payload, _utc_now()),
        )
        snap_id = int(cur.lastrowid or 0)
        conn.execute(
            "DELETE FROM tag_undo_snapshots WHERE id NOT IN "
            "(SELECT id FROM tag_undo_snapshots ORDER BY id DESC LIMIT 20)"
        )
        return snap_id

    def restore_latest_tag_undo_snapshot(self) -> Optional[dict[str, Any]]:
        with self.transaction():
            conn = self._conn()
            row = conn.execute(
                "SELECT id, reason, snapshot_json FROM tag_undo_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            data = json.loads(row["snapshot_json"])
            now = _utc_now()

            conn.execute("DELETE FROM doc_tags")
            conn.execute("DELETE FROM doc_tag_suppressions")
            conn.execute("UPDATE tags SET is_excluded = 0 WHERE is_excluded = 1")

            existing_docs = {str(r[0]) for r in conn.execute("SELECT id FROM documents").fetchall()}
            tag_cache: dict[str, int] = {}

            def tag_id_for(name: str) -> int:
                tid = tag_cache.get(name)
                if tid is None:
                    tid = self._ensure_tag_id(name, now)
                    tag_cache[name] = tid
                return tid

            for doc_id, tag_name, provenance, proposal_id in data.get("doc_tags") or []:
                if doc_id not in existing_docs:
                    continue
                tid = tag_id_for(str(tag_name))
                conn.execute(
                    "INSERT OR IGNORE INTO doc_tags(doc_id, tag_id, provenance, proposal_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (doc_id, tid, str(provenance or "manual"), proposal_id, now),
                )

            supp_rows = [
                (str(doc_id), str(tag_name), now)
                for doc_id, tag_name in (data.get("suppressions") or [])
                if doc_id in existing_docs
            ]
            if supp_rows:
                conn.executemany(
                    "INSERT OR IGNORE INTO doc_tag_suppressions(doc_id, tag_name, created_at) "
                    "VALUES (?, ?, ?)",
                    supp_rows,
                )

            for name in data.get("excluded_tags") or []:
                tid = tag_id_for(str(name))
                conn.execute("UPDATE tags SET is_excluded = 1 WHERE id = ?", (tid,))

            if str(row["reason"]) == "apply_proposals":
                conn.execute("DELETE FROM proposal_decisions WHERE idempotency_key LIKE 'auto:%'")

            conn.execute("DELETE FROM tag_undo_snapshots WHERE id = ?", (row["id"],))
            return {
                "restored": True,
                "snapshot_id": int(row["id"]),
                "reason": str(row["reason"]),
            }

    def add_doc_tags(
        self,
        assignments: dict[str, list[str]],
        *,
        provenance: str = "manual",
        proposal_id: Optional[str] = None,
        record_undo: bool = True,
        undo_reason: str = "tag_notes",
    ) -> int:
        if not assignments:
            return 0
        if getattr(self._tls, "in_tx", False):
            return self._add_doc_tags_impl(
                assignments,
                provenance=provenance,
                proposal_id=proposal_id,
                record_undo=record_undo,
                undo_reason=undo_reason,
            )
        with self.transaction():
            return self._add_doc_tags_impl(
                assignments,
                provenance=provenance,
                proposal_id=proposal_id,
                record_undo=record_undo,
                undo_reason=undo_reason,
            )

    def _add_doc_tags_impl(
        self,
        assignments: dict[str, list[str]],
        *,
        provenance: str = "manual",
        proposal_id: Optional[str] = None,
        record_undo: bool = False,
        undo_reason: str = "tag_notes",
    ) -> int:
        conn = self._conn()
        now = _utc_now()
        target_ids = [str(k) for k in assignments.keys() if k]
        live_docs: set[str] = set()
        for batch in self._sql_chunks(target_ids):
            ph = ",".join("?" * len(batch))
            for r in conn.execute(
                f"SELECT id FROM documents WHERE id IN ({ph}) AND deleted_at IS NULL",
                batch,
            ).fetchall():
                live_docs.add(str(r[0]))
        missing = [k for k in target_ids if k not in live_docs]
        if missing:
            raise ValueError(f"Invalid note IDs: {missing}")

        suppressions = self.load_suppressions() if provenance == "source_label" else {}
        if record_undo:
            self._create_tag_undo_snapshot_impl(undo_reason)

        tag_cache: dict[str, int] = {}
        notes_seeded = 0
        for doc_id, raw_tags in assignments.items():
            clean_tags = [str(t) for t in dict.fromkeys(raw_tags) if t]
            if not clean_tags:
                continue
            existing_tags = {
                str(r[0])
                for r in conn.execute(
                    "SELECT t.name FROM doc_tags dt JOIN tags t ON t.id = dt.tag_id "
                    "WHERE dt.doc_id = ?",
                    (doc_id,),
                ).fetchall()
            }
            doc_suppressed = suppressions.get(doc_id, set())
            gained = False
            for tag_name in clean_tags:
                if provenance == "source_label" and tag_name in doc_suppressed:
                    continue
                tid = tag_cache.get(tag_name)
                if tid is None:
                    tid = self._ensure_tag_id(tag_name, now)
                    tag_cache[tag_name] = tid
                if provenance == "source_label":
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO doc_tags(doc_id, tag_id, provenance, proposal_id, created_at) "
                        "VALUES (?, ?, 'source_label', NULL, ?)",
                        (doc_id, tid, now),
                    )
                    if cur.rowcount:
                        gained = True
                else:
                    conn.execute(
                        "INSERT INTO doc_tags(doc_id, tag_id, provenance, proposal_id, created_at) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(doc_id, tag_id) DO UPDATE SET "
                        "provenance = excluded.provenance, "
                        "proposal_id = COALESCE(excluded.proposal_id, doc_tags.proposal_id)",
                        (doc_id, tid, provenance, proposal_id, now),
                    )
                    conn.execute(
                        "DELETE FROM doc_tag_suppressions WHERE doc_id = ? AND tag_name = ?",
                        (doc_id, tag_name),
                    )
                    if tag_name not in existing_tags:
                        gained = True
            if gained:
                notes_seeded += 1
        return notes_seeded

    def seed_source_labels(self, doc_labels: dict[str, list[str]]) -> int:
        filtered = {k: v for k, v in doc_labels.items() if v}
        if not filtered:
            return 0
        return self.add_doc_tags(
            filtered,
            provenance="source_label",
            record_undo=False,
        )

    def remove_tag_from_doc(
        self,
        doc_id: str,
        tag_name: str,
        *,
        suppress: bool = True,
        record_undo: bool = True,
    ) -> bool:
        with self.transaction():
            conn = self._conn()
            row = conn.execute(
                "SELECT t.id FROM doc_tags dt JOIN tags t ON t.id = dt.tag_id "
                "WHERE dt.doc_id = ? AND t.name = ?",
                (doc_id, tag_name),
            ).fetchone()
            if row is None:
                raise KeyError(doc_id)
            if record_undo:
                self._create_tag_undo_snapshot_impl("remove_tag_from_note")
            conn.execute(
                "DELETE FROM doc_tags WHERE doc_id = ? AND tag_id = ?",
                (doc_id, int(row[0])),
            )
            if suppress:
                conn.execute(
                    "INSERT OR IGNORE INTO doc_tag_suppressions(doc_id, tag_name, created_at) "
                    "VALUES (?, ?, ?)",
                    (doc_id, tag_name, _utc_now()),
                )
            return True

    def remove_tag_from_all_docs(
        self,
        tag_name: str,
        *,
        suppress: bool = True,
        record_undo: bool = True,
    ) -> int:
        with self.transaction():
            conn = self._conn()
            tag_row = conn.execute("SELECT id FROM tags WHERE name = ?", (tag_name,)).fetchone()
            if tag_row is None:
                raise KeyError(tag_name)
            tag_id = int(tag_row[0])
            doc_rows = conn.execute(
                "SELECT dt.doc_id FROM doc_tags dt "
                "JOIN documents d ON d.id = dt.doc_id "
                "WHERE dt.tag_id = ? AND d.deleted_at IS NULL",
                (tag_id,),
            ).fetchall()
            if not doc_rows:
                raise KeyError(tag_name)
            if record_undo:
                self._create_tag_undo_snapshot_impl("remove_tag_from_all")
            doc_ids = [str(r[0]) for r in doc_rows]
            conn.execute("DELETE FROM doc_tags WHERE tag_id = ?", (tag_id,))
            conn.execute("UPDATE tags SET is_excluded = 0 WHERE id = ?", (tag_id,))
            if suppress:
                now = _utc_now()
                conn.executemany(
                    "INSERT OR IGNORE INTO doc_tag_suppressions(doc_id, tag_name, created_at) "
                    "VALUES (?, ?, ?)",
                    [(did, tag_name, now) for did in doc_ids],
                )
            return len(doc_ids)

    def rename_tag_all(
        self,
        old_name: str,
        new_name: str,
        *,
        record_undo: bool = True,
    ) -> int:
        if old_name == new_name:
            raise ValueError("New tag name must differ from old name")
        if getattr(self._tls, "in_tx", False):
            return self._rename_tag_all_impl(old_name, new_name, record_undo=record_undo)
        with self.transaction():
            return self._rename_tag_all_impl(old_name, new_name, record_undo=record_undo)

    def _rename_tag_all_impl(self, old_name: str, new_name: str, *, record_undo: bool) -> int:
        conn = self._conn()
        old_row = conn.execute(
            "SELECT id, is_excluded FROM tags WHERE name = ?", (old_name,)
        ).fetchone()
        if old_row is None:
            raise KeyError(old_name)
        old_id = int(old_row["id"])
        was_excluded = bool(old_row["is_excluded"])
        existing_rows = conn.execute(
            "SELECT dt.doc_id, dt.provenance, dt.proposal_id FROM doc_tags dt "
            "JOIN documents d ON d.id = dt.doc_id "
            "WHERE dt.tag_id = ? AND d.deleted_at IS NULL",
            (old_id,),
        ).fetchall()
        if not existing_rows:
            raise KeyError(old_name)
        if record_undo:
            self._create_tag_undo_snapshot_impl("rename_tag")

        now = _utc_now()
        new_id = self._ensure_tag_id(new_name, now)
        if was_excluded:
            conn.execute("UPDATE tags SET is_excluded = 1 WHERE id = ?", (new_id,))
            conn.execute("UPDATE tags SET is_excluded = 0 WHERE id = ?", (old_id,))

        affected_docs = [str(r["doc_id"]) for r in existing_rows]
        for r in existing_rows:
            doc_id = str(r["doc_id"])
            conn.execute(
                "INSERT OR IGNORE INTO doc_tags(doc_id, tag_id, provenance, proposal_id, created_at) "
                "VALUES (?, ?, 'manual', ?, ?)",
                (doc_id, new_id, r["proposal_id"], now),
            )
            conn.execute(
                "DELETE FROM doc_tag_suppressions WHERE doc_id = ? AND tag_name = ?",
                (doc_id, new_name),
            )
            conn.execute(
                "INSERT OR IGNORE INTO doc_tag_suppressions(doc_id, tag_name, created_at) "
                "VALUES (?, ?, ?)",
                (doc_id, old_name, now),
            )
        conn.execute("DELETE FROM doc_tags WHERE tag_id = ?", (old_id,))
        return len(affected_docs)

    def remove_all_tags(self, *, record_undo: bool = True) -> int:
        with self.transaction():
            conn = self._conn()
            distinct = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT dt.tag_id) FROM doc_tags dt "
                    "JOIN documents d ON d.id = dt.doc_id WHERE d.deleted_at IS NULL"
                ).fetchone()[0]
            )
            if not distinct:
                return 0
            if record_undo:
                self._create_tag_undo_snapshot_impl("remove_all_tags")
            now = _utc_now()
            conn.execute(
                "INSERT OR IGNORE INTO doc_tag_suppressions(doc_id, tag_name, created_at) "
                "SELECT dt.doc_id, t.name, ? FROM doc_tags dt "
                "JOIN tags t ON t.id = dt.tag_id "
                "JOIN documents d ON d.id = dt.doc_id "
                "WHERE d.deleted_at IS NULL",
                (now,),
            )
            conn.execute("DELETE FROM doc_tags")
            conn.execute("UPDATE tags SET is_excluded = 0 WHERE is_excluded = 1")
            return distinct

    def set_tags(
        self, doc_id: str, tag_names: Iterable[str], *, provenance: str = "manual"
    ) -> None:
        """Replace a document's tag set with ``tag_names``."""
        names = list(dict.fromkeys(tag_names))
        if getattr(self._tls, "in_tx", False):
            self._set_tags_impl(doc_id, names, provenance)
            return
        with self.transaction():
            self._set_tags_impl(doc_id, names, provenance)

    def _set_tags_impl(self, doc_id: str, names: list[str], provenance: str) -> None:
        conn = self._conn()
        now = _utc_now()
        conn.execute("DELETE FROM doc_tags WHERE doc_id = ?", (doc_id,))
        for name in names:
            tag_id = self._ensure_tag_id(name, now)
            conn.execute(
                "INSERT OR IGNORE INTO doc_tags(doc_id, tag_id, provenance, created_at) "
                "VALUES (?, ?, ?, ?)",
                (doc_id, tag_id, provenance, now),
            )

    def get_tags(self, doc_id: str) -> list[str]:
        rows = (
            self._conn()
            .execute(
                "SELECT t.name FROM doc_tags dt JOIN tags t ON t.id = dt.tag_id "
                "WHERE dt.doc_id = ? ORDER BY t.name",
                (doc_id,),
            )
            .fetchall()
        )
        return [r[0] for r in rows]

    # ------------------------------------------------------------------ #
    # Imports history
    # ------------------------------------------------------------------ #

    def record_import(
        self,
        source_key: str,
        started_at: datetime,
        counts: dict[str, int],
        finished_at: Optional[datetime] = None,
        *,
        importer_key: str = "keep-takeout",
        status: str = "committed",
        trigger: str = "manual",
        error_category: Optional[str] = None,
    ) -> int:
        """Persist one import run; returns its row id."""
        if getattr(self._tls, "in_tx", False):
            return self._record_import_impl(
                source_key,
                started_at,
                counts,
                finished_at,
                importer_key,
                status,
                trigger,
                error_category,
            )
        with self.transaction():
            return self._record_import_impl(
                source_key,
                started_at,
                counts,
                finished_at,
                importer_key,
                status,
                trigger,
                error_category,
            )

    def _record_import_impl(
        self,
        source_key: str,
        started_at: datetime,
        counts: dict[str, int],
        finished_at: Optional[datetime],
        importer_key: str,
        status: str,
        trigger: str,
        error_category: Optional[str],
    ) -> int:
        self._ensure_source_impl(source_key, importer_key, None, None)
        conn = self._conn()
        cur = conn.execute(
            "INSERT INTO imports(source_key, importer_key, status, trigger, started_at, "
            "finished_at, added, updated, metadata_updated, attachments_updated, "
            "removed, unchanged, restored, ambiguous, error_category) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source_key,
                importer_key,
                status,
                trigger,
                _dt_to_str(started_at),
                _dt_to_str(finished_at) or _utc_now(),
                int(counts.get("added", 0)),
                int(counts.get("updated", 0)),
                int(counts.get("metadata_updated", 0)),
                int(counts.get("attachments_updated", 0)),
                int(counts.get("removed", 0)),
                int(counts.get("unchanged", 0)),
                int(counts.get("restored", 0)),
                int(counts.get("ambiguous", 0)),
                error_category,
            ),
        )
        return int(cur.lastrowid or 0)

    def list_imports(self, limit: int = 50) -> list[dict]:
        rows = (
            self._conn()
            .execute("SELECT * FROM imports ORDER BY id DESC LIMIT ?", (limit,))
            .fetchall()
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # Derived index state (separate from schema_migrations)
    # ------------------------------------------------------------------ #

    def set_index_state(
        self,
        name: str,
        content_hash: Optional[str] = None,
        row_count: Optional[int] = None,
        *,
        index_version: int = 1,
        profile_id: Optional[int] = None,
        corpus_generation: Optional[int] = None,
        status: str = "ready",
    ) -> None:
        """Upsert one derived index's staleness record."""
        if getattr(self._tls, "in_tx", False):
            self._set_index_state_impl(
                name, content_hash, row_count, index_version, profile_id, corpus_generation, status
            )
            return
        with self.transaction():
            self._set_index_state_impl(
                name, content_hash, row_count, index_version, profile_id, corpus_generation, status
            )

    def _set_index_state_impl(
        self,
        name: str,
        content_hash: Optional[str],
        row_count: Optional[int],
        index_version: int,
        profile_id: Optional[int],
        corpus_generation: Optional[int],
        status: str,
    ) -> None:
        gen = self.corpus_generation() if corpus_generation is None else int(corpus_generation)
        now = _utc_now()
        self._conn().execute(
            """
            INSERT INTO index_state(
                name, index_version, profile_id, corpus_generation,
                status, content_hash, row_count, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                index_version = excluded.index_version,
                profile_id = excluded.profile_id,
                corpus_generation = excluded.corpus_generation,
                status = excluded.status,
                content_hash = excluded.content_hash,
                row_count = excluded.row_count,
                updated_at = excluded.updated_at
            """,
            (name, index_version, profile_id, gen, status, content_hash, int(row_count or 0), now),
        )

    def get_index_state(self, name: str) -> Optional[dict]:
        row = self._conn().execute("SELECT * FROM index_state WHERE name = ?", (name,)).fetchone()
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------ #
    # (de)serialisation
    # ------------------------------------------------------------------ #

    @staticmethod
    def _doc_to_row(d: Document, deleted_at: Optional[datetime], updated_at: str) -> tuple:
        return (
            d.id,
            d.source_key,
            d.external_id,
            getattr(d, "source_native_id", None),
            d.title,
            d.body,
            _dt_to_str(d.created_at),
            getattr(d, "created_usec", None),
            _dt_to_str(d.edited_at),
            getattr(d, "edited_usec", None),
            json.dumps(list(d.labels)),
            json.dumps([asdict(a) for a in d.attachments]),
            json.dumps(d.extra, default=str),
            d.content_hash,
            getattr(d, "metadata_hash", ""),
            getattr(d, "attachments_hash", ""),
            _dt_to_str(deleted_at) if deleted_at is not None else None,
            updated_at,
        )

    def _row_to_doc(self, row: sqlite3.Row) -> Document:
        labels = json.loads(row["labels_json"]) if row["labels_json"] else []
        attachments = [
            Attachment(**a)
            for a in (json.loads(row["attachments_json"]) if row["attachments_json"] else [])
        ]
        extra = json.loads(row["extra_json"]) if row["extra_json"] else {}
        return Document(
            external_id=row["external_id"],
            title=row["title"],
            body=row["body"],
            created_at=_str_to_dt(row["created_at"]),
            edited_at=_str_to_dt(row["edited_at"]),
            labels=labels,
            attachments=attachments,
            extra=extra,
            id=row["id"],
            source_key=row["source_key"],
            content_hash=row["content_hash"],
            deleted_at=_str_to_dt(row["deleted_at"]),
            created_usec=row["created_usec"],
            edited_usec=row["edited_usec"],
            source_native_id=row["source_native_id"],
            metadata_hash=row["metadata_hash"],
            attachments_hash=row["attachments_hash"],
        )

    # ------------------------------------------------------------------ #
    # Import observations, user state, attachments and conflict decisions
    # ------------------------------------------------------------------ #

    def observations(self, source_key: str) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for row in self._conn().execute(
            "SELECT doc_id, observed_filename FROM document_observations WHERE source_key=?",
            (source_key,),
        ):
            result.setdefault(row[0], []).append(row[1])
        return result

    def observe_documents(self, docs: Iterable[Document], import_id: int) -> None:
        for doc in docs:
            self._conn().execute(
                "INSERT INTO document_observations(doc_id,source_key,observed_filename,first_seen_import_id,last_seen_import_id) "
                "VALUES (?,?,?,?,?) ON CONFLICT(source_key,doc_id,observed_filename) DO UPDATE SET last_seen_import_id=excluded.last_seen_import_id",
                (doc.id, doc.source_key, doc.external_id, import_id, import_id),
            )

    def put_attachment_payload(self, digest: str, payload_path: Path, byte_size: int) -> None:
        conn = self._conn()
        if conn.execute("SELECT 1 FROM attachment_payloads WHERE digest=?", (digest,)).fetchone():
            return
        if not hasattr(conn, "blobopen"):
            raise RuntimeError("incremental attachment writes require Python 3.11 or newer")
        cur = conn.execute(
            "INSERT INTO attachment_payloads(digest,byte_size,content,created_at) VALUES (?,?,zeroblob(?),?)",
            (digest, byte_size, byte_size, _utc_now()),
        )
        if byte_size:
            with (
                payload_path.open("rb") as reader,
                conn.blobopen("attachment_payloads", "content", cur.lastrowid) as blob,
            ):
                while True:
                    block = reader.read(65536)
                    if not block:
                        break
                    blob.write(block)

    def replace_attachments(self, doc: Document) -> None:
        self._conn().execute("DELETE FROM document_attachments WHERE doc_id=?", (doc.id,))
        self._conn().executemany(
            "INSERT INTO document_attachments(id,doc_id,ordinal,original_name,mime_type,payload_digest,created_at) VALUES (?,?,?,?,?,?,?)",
            [
                (a.id, doc.id, i, a.original_name, a.mime, a.digest, _utc_now())
                for i, a in enumerate(doc.attachments)
            ],
        )

    def attachment_info(self, attachment_id: str) -> Optional[dict]:
        row = (
            self._conn()
            .execute(
                "SELECT a.*, p.byte_size FROM document_attachments a JOIN attachment_payloads p ON p.digest=a.payload_digest WHERE a.id=?",
                (attachment_id,),
            )
            .fetchone()
        )
        return dict(row) if row is not None else None

    def iter_attachment(self, attachment_id: str, chunk_size: int = 65536, *, info=None):
        if chunk_size <= 0:
            raise ValueError("chunk size must be positive")
        info = info if info is not None else self.attachment_info(attachment_id)
        if info is None:
            raise KeyError("attachment not found")
        # Digest-addressed payloads are immutable. Capture the digest before
        # response headers so concurrent replacement cannot change these bytes.
        return self._iter_payload(info["payload_digest"], chunk_size)

    def _iter_payload(self, digest, chunk_size):
        conn = self._open()
        try:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT rowid,byte_size FROM attachment_payloads WHERE digest=?", (digest,)
            ).fetchone()
            if row is None:
                raise KeyError("attachment payload not found")
            if row["byte_size"]:
                with conn.blobopen(
                    "attachment_payloads", "content", row["rowid"], readonly=True
                ) as blob:
                    while True:
                        block = blob.read(chunk_size)
                        if not block:
                            break
                        yield block
        finally:
            conn.close()
            with self._conn_lock:
                self._all_conns.discard(conn)

    @staticmethod
    def _conflict_payload(doc: Document) -> str:
        payload = asdict(doc)
        for name in ("created_at", "edited_at", "deleted_at"):
            payload[name] = _dt_to_str(payload[name])
        return json.dumps(payload)

    @staticmethod
    def _conflict_document(payload: str) -> Document:
        data = json.loads(payload)
        for name in ("created_at", "edited_at", "deleted_at"):
            data[name] = _str_to_dt(data[name])
        data["attachments"] = [Attachment(**a) for a in data["attachments"]]
        return Document(**data)

    def save_import_conflicts(self, matches, import_id: int) -> None:
        import hashlib

        source_key = (
            self._conn()
            .execute("SELECT source_key FROM imports WHERE id=?", (import_id,))
            .fetchone()[0]
        )
        self._conn().execute(
            "UPDATE import_conflicts SET status='superseded' WHERE source_key=? AND status='pending'",
            (source_key,),
        )
        for match in matches:
            doc = match.incoming
            payload = self._conflict_payload(doc)
            conflict_id = hashlib.sha256(payload.encode()).hexdigest()
            self._conn().execute(
                "INSERT INTO import_conflicts(id,import_id,source_key,incoming_external_id,incoming_payload_json,candidate_doc_ids_json,reason,created_at) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET import_id=excluded.import_id,status='pending', candidate_doc_ids_json=excluded.candidate_doc_ids_json,reason=excluded.reason "
                "WHERE import_conflicts.status IN ('pending','superseded')",
                (
                    conflict_id,
                    import_id,
                    doc.source_key,
                    doc.external_id,
                    payload,
                    json.dumps(match.candidate_doc_ids),
                    match.reason,
                    _utc_now(),
                ),
            )

    def list_import_conflicts(self, status: Optional[str] = "pending") -> list[dict]:
        sql = "SELECT * FROM import_conflicts"
        args = ()
        if status is not None:
            sql += " WHERE status=?"
            args = (status,)
        result = []
        for row in self._conn().execute(sql + " ORDER BY created_at,id", args):
            item = dict(row)
            item.pop("incoming_payload_json")
            item["candidate_doc_ids"] = json.loads(item.pop("candidate_doc_ids_json"))
            result.append(item)
        return result

    def resolve_import_conflict(
        self, conflict_id: str, action: str, doc_id: Optional[str] = None
    ) -> dict:
        if action not in ("resolve_match", "resolve_new", "dismiss"):
            raise ValueError("invalid conflict action")
        with self.transaction():
            row = (
                self._conn()
                .execute("SELECT * FROM import_conflicts WHERE id=?", (conflict_id,))
                .fetchone()
            )
            if row is None:
                raise KeyError("conflict not found")
            if row["status"] != "pending":
                if row["status"] != action or (
                    action == "resolve_match" and row["resolved_doc_id"] != doc_id
                ):
                    raise ValueError("conflict already resolved differently")
                return dict(id=conflict_id, status=row["status"], doc_id=row["resolved_doc_id"])
            latest = (
                self._conn()
                .execute(
                    "SELECT last_successful_import_id FROM sources WHERE id=?", (row["source_key"],)
                )
                .fetchone()
            )
            if latest is None or latest[0] != row["import_id"]:
                raise ValueError("conflict snapshot is stale")
            incoming = self._conflict_document(row["incoming_payload_json"])
            if action == "resolve_match":
                if doc_id not in json.loads(row["candidate_doc_ids_json"]):
                    raise ValueError("document is not a conflict candidate")
                existing = self.get(doc_id)
                if existing is None or existing.source_key != incoming.source_key:
                    raise ValueError("invalid candidate document")
            elif action == "resolve_new":
                import uuid

                doc_id = str(uuid.uuid4())
            else:
                doc_id = None
            if doc_id is not None:
                incoming = replace(
                    incoming,
                    id=doc_id,
                    attachments=[
                        replace(a, id=stable_attachment_id(doc_id, i))
                        for i, a in enumerate(incoming.attachments)
                    ],
                )
                self.upsert_many([incoming])
                self.replace_attachments(incoming)
                self.observe_documents([incoming], row["import_id"])
                self._conn().execute("UPDATE index_state SET status='pending'")
            self._conn().execute(
                "UPDATE import_conflicts SET status=?,resolved_doc_id=?,resolved_at=? WHERE id=?",
                (action, doc_id, _utc_now(), conflict_id),
            )
            return dict(id=conflict_id, status=action, doc_id=doc_id)

    # ------------------------------------------------------------------ #
    # Derived state repositories: attachments, chunks, entities, clustering
    # ------------------------------------------------------------------ #

    @staticmethod
    def _sql_chunks(items: list[str], size: int = 900) -> Iterable[list[str]]:
        for start in range(0, len(items), size):
            yield items[start : start + size]

    def get_attachment_bytes(self, attachment_id: str) -> bytes:
        """Read full immutable payload bytes for ``attachment_id`` via blobopen."""
        return b"".join(self.iter_attachment(attachment_id))

    def list_image_attachments(self, doc_ids: Optional[Iterable[str]] = None) -> list[dict]:
        """Return live image attachment metadata joined with payload byte sizes."""
        where = ["d.deleted_at IS NULL", "a.mime_type LIKE 'image/%'"]
        batches: list[Optional[list[str]]] = [None]
        if doc_ids is not None:
            ids = list(doc_ids)
            if not ids:
                return []
            batches = list(self._sql_chunks(ids))

        rows: list[dict] = []
        conn = self._conn()
        for batch in batches:
            batch_where = list(where)
            batch_params: list[Any] = []
            if batch is not None:
                ph = ",".join("?" * len(batch))
                batch_where.append(f"a.doc_id IN ({ph})")
                batch_params.extend(batch)
            batch_rows = conn.execute(
                f"SELECT a.id, a.doc_id, a.ordinal, a.original_name, a.mime_type, "
                f"a.payload_digest, p.byte_size "
                f"FROM document_attachments a "
                f"JOIN attachment_payloads p ON p.digest = a.payload_digest "
                f"JOIN documents d ON d.id = a.doc_id "
                f"WHERE {' AND '.join(batch_where)} ORDER BY a.doc_id, a.ordinal",
                batch_params,
            ).fetchall()
            rows.extend(dict(r) for r in batch_rows)
        return rows

    def list_document_chunks(
        self,
        *,
        chunking_version: Optional[str] = None,
        doc_ids: Optional[Iterable[str]] = None,
    ) -> list[dict]:
        """Return persisted chunks joined with live document metadata."""
        where = ["d.deleted_at IS NULL"]
        params: list[Any] = []
        if chunking_version is not None:
            where.append("c.chunking_version = ?")
            params.append(chunking_version)

        batches: list[Optional[list[str]]] = [None]
        if doc_ids is not None:
            ids = list(doc_ids)
            if not ids:
                return []
            batches = list(self._sql_chunks(ids))

        out: list[dict] = []
        conn = self._conn()
        for batch in batches:
            batch_where = list(where)
            batch_params = list(params)
            if batch is not None:
                ph = ",".join("?" * len(batch))
                batch_where.append(f"c.doc_id IN ({ph})")
                batch_params.extend(batch)
            rows = conn.execute(
                f"SELECT c.*, d.title AS doc_title, d.created_at AS doc_created_at, "
                f"d.edited_at AS doc_edited_at "
                f"FROM document_chunks c JOIN documents d ON d.id = c.doc_id "
                f"WHERE {' AND '.join(batch_where)} ORDER BY c.doc_id, c.chunk_index",
                batch_params,
            ).fetchall()
            out.extend(dict(r) for r in rows)
        return out

    def delete_document_chunks(
        self,
        doc_ids: Iterable[str],
        *,
        chunking_version: Optional[str] = None,
    ) -> int:
        ids = list(dict.fromkeys(str(i) for i in doc_ids if i))
        if not ids:
            return 0
        if getattr(self._tls, "in_tx", False):
            return self._delete_document_chunks_impl(ids, chunking_version)
        with self.transaction():
            return self._delete_document_chunks_impl(ids, chunking_version)

    def _delete_document_chunks_impl(self, ids: list[str], chunking_version: Optional[str]) -> int:
        conn = self._conn()
        deleted = 0
        for batch in self._sql_chunks(ids):
            ph = ",".join("?" * len(batch))
            if chunking_version is not None:
                cur = conn.execute(
                    f"DELETE FROM document_chunks WHERE chunking_version = ? AND doc_id IN ({ph})",
                    [chunking_version, *batch],
                )
            else:
                cur = conn.execute(
                    f"DELETE FROM document_chunks WHERE doc_id IN ({ph})",
                    batch,
                )
            deleted += cur.rowcount or 0
        return deleted

    def publish_document_chunks(
        self,
        expected_generation: int,
        chunking_version: str,
        chunks_by_doc: dict[str, list[dict[str, Any]]],
        *,
        replace_all: bool = False,
        removed_doc_ids: Iterable[str] = (),
        profile_id: Optional[int] = None,
        content_hash: Optional[str] = None,
        index_name: str = "chunk_index",
        index_version: int = 1,
    ) -> bool:
        """Atomically persist document chunks and update ``index_state`` if generation matches."""
        with self.transaction():
            if self.corpus_generation() != int(expected_generation):
                return False
            conn = self._conn()
            if replace_all:
                conn.execute(
                    "DELETE FROM document_chunks WHERE chunking_version = ?",
                    (chunking_version,),
                )
            else:
                drop_ids = list(dict.fromkeys([*removed_doc_ids, *chunks_by_doc.keys()]))
                self._delete_document_chunks_impl(drop_ids, chunking_version)

            live_doc_ids: set[str] = set()
            all_target_ids = list(chunks_by_doc.keys())
            for batch in self._sql_chunks(all_target_ids):
                ph = ",".join("?" * len(batch))
                for r in conn.execute(
                    f"SELECT id FROM documents WHERE id IN ({ph}) AND deleted_at IS NULL",
                    batch,
                ).fetchall():
                    live_doc_ids.add(str(r[0]))

            rows: list[tuple[str, str, int, str, int, int, str, str]] = []
            for doc_id, chunk_items in chunks_by_doc.items():
                if doc_id not in live_doc_ids:
                    continue
                for item in chunk_items:
                    rows.append(
                        (
                            str(item["id"]),
                            doc_id,
                            int(item["chunk_index"]),
                            chunking_version,
                            int(item.get("start_offset", 0)),
                            int(item.get("end_offset", 0)),
                            str(item["text"]),
                            str(item["text_digest"]),
                        )
                    )
            if rows:
                conn.executemany(
                    "INSERT INTO document_chunks("
                    "id, doc_id, chunk_index, chunking_version, start_offset, end_offset, text, text_digest"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            total_rows = int(
                conn.execute(
                    "SELECT COUNT(*) FROM document_chunks WHERE chunking_version = ?",
                    (chunking_version,),
                ).fetchone()[0]
            )
            self._set_index_state_impl(
                index_name,
                content_hash,
                total_rows,
                index_version,
                profile_id,
                int(expected_generation),
                "ready",
            )
            return True

    def load_entity_index(
        self,
    ) -> tuple[dict[str, set[str]], dict[str, str], dict[str, str]]:
        """Load persisted entity canonicals, aliases, and live-doc mentions."""
        conn = self._conn()
        canonical_labels: dict[str, str] = {}
        entity_index: dict[str, set[str]] = {}
        for row in conn.execute("SELECT canonical, label FROM entity_canonicals").fetchall():
            canon = str(row["canonical"])
            canonical_labels[canon] = str(row["label"] or "")
            entity_index.setdefault(canon, set())

        alias_map = {
            str(row["surface_lower"]): str(row["canonical"])
            for row in conn.execute(
                "SELECT surface_lower, canonical FROM entity_aliases"
            ).fetchall()
        }

        for row in conn.execute(
            "SELECT m.canonical, m.doc_id FROM entity_mentions m "
            "JOIN documents d ON d.id = m.doc_id WHERE d.deleted_at IS NULL"
        ).fetchall():
            entity_index.setdefault(str(row["canonical"]), set()).add(str(row["doc_id"]))

        entity_index = {k: v for k, v in entity_index.items() if v}
        return entity_index, alias_map, canonical_labels

    def publish_entity_index(
        self,
        expected_generation: int,
        entity_index: dict[str, set[str]],
        alias_map: dict[str, str],
        canonical_labels: Optional[dict[str, str]] = None,
        *,
        content_hash: Optional[str] = None,
        index_name: str = "entity_index",
        index_version: int = 1,
    ) -> bool:
        """Atomically persist entity canonicals, aliases, and mentions if generation matches."""
        labels_map = canonical_labels or {}
        with self.transaction():
            if self.corpus_generation() != int(expected_generation):
                return False
            conn = self._conn()
            conn.execute("DELETE FROM entity_mentions")
            conn.execute("DELETE FROM entity_aliases")
            conn.execute("DELETE FROM entity_canonicals")

            all_canonicals = set(entity_index.keys()) | set(alias_map.values())
            if all_canonicals:
                conn.executemany(
                    "INSERT INTO entity_canonicals(canonical, label, corpus_generation) VALUES (?, ?, ?)",
                    [
                        (canon, str(labels_map.get(canon, "")), int(expected_generation))
                        for canon in sorted(all_canonicals)
                    ],
                )
            if alias_map:
                conn.executemany(
                    "INSERT INTO entity_aliases(surface_lower, canonical, corpus_generation) VALUES (?, ?, ?)",
                    [
                        (surface.lower(), canon, int(expected_generation))
                        for surface, canon in alias_map.items()
                        if canon in all_canonicals
                    ],
                )

            mentioned_doc_ids = list({nid for ids in entity_index.values() for nid in ids if nid})
            live_doc_ids: set[str] = set()
            for batch in self._sql_chunks(mentioned_doc_ids):
                ph = ",".join("?" * len(batch))
                for r in conn.execute(
                    f"SELECT id FROM documents WHERE id IN ({ph}) AND deleted_at IS NULL",
                    batch,
                ).fetchall():
                    live_doc_ids.add(str(r[0]))

            mention_rows = [
                (canon, nid)
                for canon, ids in entity_index.items()
                for nid in ids
                if nid in live_doc_ids
            ]
            if mention_rows:
                conn.executemany(
                    "INSERT OR IGNORE INTO entity_mentions(canonical, doc_id) VALUES (?, ?)",
                    mention_rows,
                )

            self._set_index_state_impl(
                index_name,
                content_hash,
                len(entity_index),
                index_version,
                None,
                int(expected_generation),
                "ready",
            )
            return True

    def save_categorization_run(
        self,
        run_id: str,
        granularity: str,
        clusters: dict[str, dict[str, Any]],
        *,
        status: str = "completed",
        corpus_generation: Optional[int] = None,
        model_id: Optional[str] = None,
        params: Optional[dict[str, Any]] = None,
    ) -> str:
        """Persist a categorization run and its cluster memberships/centroids."""
        import numpy as np

        from .vector_repo import encode_vector

        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            gen = self.corpus_generation() if corpus_generation is None else int(corpus_generation)
            if gen != self.corpus_generation():
                raise ValueError("Categorization input generation is stale")
            conn.execute(
                "INSERT INTO categorization_runs("
                "id, granularity, status, corpus_generation, model_id, params_json, created_at, finished_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "granularity = excluded.granularity, status = excluded.status, "
                "corpus_generation = excluded.corpus_generation, model_id = excluded.model_id, "
                "params_json = excluded.params_json, finished_at = excluded.finished_at",
                (
                    run_id,
                    granularity,
                    status,
                    gen,
                    model_id,
                    json.dumps(params or {}),
                    now,
                    now if status == "completed" else None,
                ),
            )
            conn.execute("DELETE FROM categorization_clusters WHERE run_id = ?", (run_id,))
            cluster_rows: list[tuple[str, str, str, str, Optional[bytes], Optional[int], int]] = []
            for cluster_key, cdata in clusters.items():
                if not isinstance(cdata, dict):
                    continue
                tag_name = str(cdata.get("tag") or cluster_key)
                member_ids = [str(x) for x in (cdata.get("member_doc_ids") or [])]
                note_count = int(cdata.get("size", len(member_ids)))
                centroid_raw = cdata.get("centroid")
                centroid_blob: Optional[bytes] = None
                centroid_dim: Optional[int] = None
                if isinstance(centroid_raw, (list, np.ndarray)) and len(centroid_raw) > 0:
                    arr = np.asarray(centroid_raw, dtype=np.float32)
                    centroid_dim = int(arr.shape[0])
                    centroid_blob = encode_vector(arr, centroid_dim)
                cluster_rows.append(
                    (
                        run_id,
                        str(cluster_key),
                        tag_name,
                        json.dumps(member_ids),
                        centroid_blob,
                        centroid_dim,
                        note_count,
                    )
                )
            if cluster_rows:
                conn.executemany(
                    "INSERT INTO categorization_clusters("
                    "run_id, cluster_key, tag_name, member_doc_ids_json, centroid, centroid_dim, note_count"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    cluster_rows,
                )
        return run_id

    def load_latest_categorization_manifest(self) -> dict[str, Any]:
        """Load the latest completed categorization manifest from SQLite."""
        from .vector_repo import decode_vector

        conn = self._conn()
        run = conn.execute(
            "SELECT id, granularity, corpus_generation, model_id "
            "FROM categorization_runs WHERE status = 'completed' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
        if run is None:
            return {}
        rows = conn.execute(
            "SELECT cluster_key, tag_name, member_doc_ids_json, centroid, centroid_dim, note_count "
            "FROM categorization_clusters WHERE run_id = ? ORDER BY id",
            (run["id"],),
        ).fetchall()
        clusters: dict[str, Any] = {}
        for r in rows:
            centroid_list: list[float] = []
            if r["centroid"] is not None and r["centroid_dim"]:
                centroid_list = decode_vector(r["centroid"], int(r["centroid_dim"])).tolist()
            clusters[str(r["cluster_key"])] = {
                "tag": str(r["tag_name"]),
                "size": int(r["note_count"]),
                "member_doc_ids": json.loads(r["member_doc_ids_json"] or "[]"),
                "centroid": centroid_list,
            }
        return {
            "run_id": str(run["id"]),
            "granularity": str(run["granularity"]),
            "corpus_generation": int(run["corpus_generation"]),
            "model_id": run["model_id"],
            "clusters": clusters,
        }

    def clear_categorization_manifest(self) -> int:
        """Clear saved completed categorization runs/clusters so next run starts fresh."""
        with self.transaction():
            conn = self._conn()
            conn.execute(
                "DELETE FROM categorization_clusters "
                "WHERE run_id IN (SELECT id FROM categorization_runs WHERE status = 'completed')"
            )
            cur = conn.execute(
                "UPDATE categorization_runs SET status = 'cleared' WHERE status = 'completed'"
            )
            return cur.rowcount or 0

    # ------------------------------------------------------------------ #
    # Pending tag proposals, review decisions & atomic idempotent apply
    # ------------------------------------------------------------------ #

    @staticmethod
    def _proposal_tag_name(proposal: dict[str, Any]) -> str:
        return str(
            proposal.get("tag_name")
            or proposal.get("source_tag")
            or proposal.get("target_tag")
            or ""
        )

    def save_pending_proposals(
        self,
        proposals: list[dict[str, Any]],
        granularity: Optional[str],
        *,
        run_id: Optional[str] = None,
        corpus_generation: Optional[int] = None,
    ) -> Optional[str]:
        """Persist generated tag proposals in SQLite while preserving staged actions."""
        if not proposals:
            return None
        import uuid

        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            gen = self.corpus_generation() if corpus_generation is None else int(corpus_generation)
            if gen != self.corpus_generation():
                raise ValueError("Categorization input generation is stale")
            existing_actions = self._load_pending_actions_impl()
            conn.execute(
                "UPDATE tag_proposals SET status = 'superseded', updated_at = ? "
                "WHERE status = 'pending'",
                (now,),
            )
            conn.execute(
                "UPDATE categorization_runs SET status = 'superseded', finished_at = ? "
                "WHERE status = 'pending'",
                (now,),
            )
            effective_run_id = run_id or f"pending-{uuid.uuid4().hex}"
            conn.execute(
                "INSERT INTO categorization_runs("
                "id, granularity, status, corpus_generation, model_id, params_json, created_at, finished_at"
                ") VALUES (?, ?, 'pending', ?, NULL, ?, ?, NULL) "
                "ON CONFLICT(id) DO UPDATE SET "
                "granularity = excluded.granularity, status = 'pending', "
                "corpus_generation = excluded.corpus_generation, "
                "params_json = excluded.params_json, created_at = excluded.created_at, finished_at = NULL",
                (
                    effective_run_id,
                    granularity or "broad",
                    gen,
                    json.dumps({"actions": existing_actions}),
                    now,
                ),
            )
            rows = []
            for idx, proposal in enumerate(proposals):
                tag_name = self._proposal_tag_name(proposal)
                staged = existing_actions.get(tag_name) if tag_name else None
                rows.append(
                    (
                        f"{effective_run_id}:{idx}",
                        effective_run_id,
                        idx,
                        str(proposal.get("type") or "classic"),
                        json.dumps(proposal),
                        "pending",
                        staged,
                        None,
                        None,
                        now,
                    )
                )
            conn.executemany(
                "INSERT INTO tag_proposals("
                "id, run_id, ordinal, proposal_type, payload_json, status, "
                "staged_action, staged_new_name, staged_merge_target, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            return effective_run_id

    def _active_pending_run(self):
        return (
            self._conn()
            .execute(
                "SELECT id, granularity, params_json, created_at "
                "FROM categorization_runs WHERE status = 'pending' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1"
            )
            .fetchone()
        )

    def _latest_proposal_run_for_idempotency(self):
        return (
            self._conn()
            .execute(
                "SELECT id, status FROM categorization_runs "
                "WHERE status IN ('pending', 'applied', 'discarded') "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1"
            )
            .fetchone()
        )

    def _load_pending_actions_impl(self) -> dict[str, str]:
        row = self._active_pending_run()
        if row is None:
            return {}
        try:
            params = json.loads(row["params_json"] or "{}")
        except json.JSONDecodeError:
            return {}
        actions = params.get("actions")
        if not isinstance(actions, dict):
            return {}
        return {str(k): str(v) for k, v in actions.items() if k}

    def load_pending_proposals(self) -> Optional[dict[str, Any]]:
        run = self._active_pending_run()
        if run is None:
            return None
        prop_rows = (
            self._conn()
            .execute(
                "SELECT payload_json FROM tag_proposals "
                "WHERE run_id = ? AND status = 'pending' ORDER BY ordinal ASC",
                (run["id"],),
            )
            .fetchall()
        )
        if not prop_rows:
            return None
        proposals = [json.loads(r["payload_json"]) for r in prop_rows]
        try:
            ts = datetime.fromisoformat(str(run["created_at"])).timestamp()
        except ValueError:
            ts = 0.0
        return {
            "run_id": str(run["id"]),
            "generated_at": ts,
            "granularity": str(run["granularity"]),
            "proposals": proposals,
            "actions": self._load_pending_actions_impl(),
        }

    def save_pending_actions(self, actions: dict[str, str]) -> None:
        if not isinstance(actions, dict):
            return
        import uuid

        cleaned = {str(k): str(v) for k, v in actions.items() if k is not None}
        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            run = self._active_pending_run()
            if run is None:
                run_id = f"pending-actions-{uuid.uuid4().hex}"
                conn.execute(
                    "INSERT INTO categorization_runs("
                    "id, granularity, status, corpus_generation, params_json, created_at"
                    ") VALUES (?, 'broad', 'pending', ?, ?, ?)",
                    (run_id, self.corpus_generation(), json.dumps({"actions": cleaned}), now),
                )
                return
            try:
                params = json.loads(run["params_json"] or "{}")
            except json.JSONDecodeError:
                params = {}
            params["actions"] = cleaned
            conn.execute(
                "UPDATE categorization_runs SET params_json = ? WHERE id = ?",
                (json.dumps(params), run["id"]),
            )
            for row in conn.execute(
                "SELECT id, payload_json FROM tag_proposals WHERE run_id = ? AND status = 'pending'",
                (run["id"],),
            ).fetchall():
                payload = json.loads(row["payload_json"])
                tag_name = self._proposal_tag_name(payload)
                staged = cleaned.get(tag_name) if tag_name else None
                conn.execute(
                    "UPDATE tag_proposals SET staged_action = ?, updated_at = ? WHERE id = ?",
                    (staged, now, row["id"]),
                )

    def load_pending_actions(self) -> dict[str, str]:
        return self._load_pending_actions_impl()

    def retire_pending_tag_references(self, tag_names: Iterable[str]) -> int:
        names = set(tag_names)
        if not names:
            return 0
        fields = ("tag_name", "tag", "source_tag", "target_tag")
        with self.transaction():
            conn = self._conn()
            rows = conn.execute(
                "SELECT id, payload_json FROM tag_proposals WHERE status = 'pending'"
            ).fetchall()
            ids = []
            for row in rows:
                payload = json.loads(row["payload_json"])
                if any(payload.get(field) in names for field in fields):
                    ids.append(str(row["id"]))
            conn.executemany(
                "UPDATE tag_proposals SET status = 'superseded', updated_at = ? WHERE id = ?",
                [(_utc_now(), proposal_id) for proposal_id in ids],
            )
            return len(ids)

    def clear_pending_proposals(self) -> int:
        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            cur = conn.execute(
                "UPDATE tag_proposals SET status = 'discarded', updated_at = ? "
                "WHERE status = 'pending'",
                (now,),
            )
            conn.execute(
                "UPDATE categorization_runs SET status = 'discarded', finished_at = ? "
                "WHERE status = 'pending'",
                (now,),
            )
            return cur.rowcount or 0

    def apply_proposals_tx(
        self,
        actions: list[dict[str, Any]],
        *,
        idempotency_key: Optional[str] = None,
        resolve_id: Optional[Callable[[str], Optional[str]]] = None,
    ) -> dict[str, Any]:
        """Atomically apply review actions, record undo/decision, and clear pending set."""
        import hashlib

        normalized: list[dict[str, Any]] = []
        for a in actions:
            normalized.append(dict(a) if isinstance(a, dict) else a.model_dump())

        with self.transaction():
            conn = self._conn()
            pending_run = self._active_pending_run()
            run_id = str(pending_run["id"]) if pending_run is not None else None
            effective_key = (idempotency_key or "").strip()
            if not effective_key:
                # Derive deterministic auto-key from the active pending run OR latest applied
                # proposal run so omitting idempotency_key on a network retry matches even after
                # status transitions 'pending' -> 'applied'. Cleared when that apply is undone.
                idem_run = (
                    pending_run
                    if pending_run is not None
                    else self._latest_proposal_run_for_idempotency()
                )
                idem_run_id = str(idem_run["id"]) if idem_run is not None else None
                digest = hashlib.sha256(
                    json.dumps(
                        {"run_id": idem_run_id, "actions": normalized},
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()
                effective_key = f"auto:{digest}"

            existing_decision = conn.execute(
                "SELECT result_json FROM proposal_decisions WHERE idempotency_key = ?",
                (effective_key,),
            ).fetchone()
            if existing_decision is not None:
                return json.loads(existing_decision["result_json"])

            classic = [a for a in normalized if a.get("action") in ("approve", "rename", "merge")]
            merges = [a for a in normalized if a.get("action") == "merge_tags"]
            assigns = [a for a in normalized if a.get("action") == "assign_tag"]

            all_requested_ids: list[str] = []
            for act in classic:
                name = (act.get("new_name") if act.get("action") == "rename" else None) or act.get(
                    "tag_name"
                )
                nids = act.get("note_ids") or []
                if name and nids:
                    all_requested_ids.extend(str(nid) for nid in nids)
            for act in assigns:
                if act.get("note_id") and act.get("tag"):
                    all_requested_ids.append(str(act["note_id"]))

            resolved_map: dict[str, Optional[str]] = {}
            if all_requested_ids:
                db_resolved = (
                    self._resolve_live_doc_ids_impl(all_requested_ids) if resolve_id is None else {}
                )
                for nid in all_requested_ids:
                    r = resolve_id(nid) if resolve_id is not None else db_resolved.get(nid)
                    resolved_map[nid] = r
                invalid = [nid for nid in all_requested_ids if not resolved_map.get(nid)]
                if invalid:
                    raise ValueError(f"Invalid note IDs: {invalid}")

            # Verify whether anything will mutate before recording an undo snapshot.
            current_tags = self.load_all_tags()
            existing_tag_names = {tag for tags in current_tags.values() for tag in tags}
            for act in classic:
                name = (act.get("new_name") if act.get("action") == "rename" else None) or act.get(
                    "tag_name"
                )
                if name and act.get("note_ids"):
                    existing_tag_names.add(str(name))
            will_mutate = bool(all_requested_ids) or any(
                a.get("source_tag")
                and a.get("target_tag")
                and a.get("source_tag") != a.get("target_tag")
                and a.get("source_tag") in existing_tag_names
                for a in merges
            )
            if not will_mutate:
                return {
                    "message": "Applied 0 tags to 0 notes",
                    "tags_created": 0,
                    "notes_tagged": 0,
                    "idempotency_key": effective_key,
                }

            self._create_tag_undo_snapshot_impl("apply_proposals")

            total_tagged = 0
            tags_created: set[str] = set()
            for act in classic:
                name = (act.get("new_name") if act.get("action") == "rename" else None) or act.get(
                    "tag_name"
                )
                nids = act.get("note_ids") or []
                if not name or not nids:
                    continue
                assignments: dict[str, list[str]] = {}
                for nid in nids:
                    doc_id = resolved_map[str(nid)]
                    assert doc_id is not None
                    assignments.setdefault(doc_id, []).append(str(name))
                self._add_doc_tags_impl(
                    assignments,
                    provenance="ai_proposal",
                    proposal_id=act.get("proposal_id"),
                    record_undo=False,
                )
                tags_created.add(str(name))
                total_tagged += len(nids)

            for act in merges:
                src = act.get("source_tag")
                dst = act.get("target_tag")
                if not src or not dst:
                    continue
                try:
                    self._rename_tag_all_impl(str(src), str(dst), record_undo=False)
                    tags_created.add(str(dst))
                except (KeyError, ValueError):
                    continue

            for act in assigns:
                nid = act.get("note_id")
                tag = act.get("tag")
                if not nid or not tag:
                    continue
                doc_id = resolved_map[str(nid)]
                assert doc_id is not None
                self._add_doc_tags_impl(
                    {doc_id: [str(tag)]},
                    provenance="ai_proposal",
                    proposal_id=act.get("proposal_id"),
                    record_undo=False,
                )
                tags_created.add(str(tag))
                total_tagged += 1

            now = _utc_now()
            result = {
                "message": f"Applied {len(tags_created)} tags to {total_tagged} notes",
                "tags_created": len(tags_created),
                "notes_tagged": total_tagged,
                "idempotency_key": effective_key,
            }
            if total_tagged or tags_created:
                conn.execute(
                    "UPDATE tag_proposals SET status = 'applied', updated_at = ? "
                    "WHERE status = 'pending'",
                    (now,),
                )
                conn.execute(
                    "UPDATE categorization_runs SET status = 'applied', finished_at = ? "
                    "WHERE status = 'pending'",
                    (now,),
                )
                conn.execute(
                    "INSERT INTO proposal_decisions(idempotency_key, run_id, applied_at, result_json) "
                    "VALUES (?, ?, ?, ?)",
                    (effective_key, run_id, now, json.dumps(result)),
                )
            return result

    # ------------------------------------------------------------------ #
    # Chat sessions, atomic turns, citations & session context
    # ------------------------------------------------------------------ #

    def create_chat_session(
        self,
        session_id: str,
        title: str = "New Chat",
        *,
        created_at: Optional[str] = None,
        updated_at: Optional[str] = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        c_at = created_at or now
        u_at = updated_at or c_at
        with self.transaction():
            self._conn().execute(
                "INSERT INTO chat_sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (session_id, title, c_at, u_at),
            )
        return {
            "id": session_id,
            "title": title,
            "messages": [],
            "relevant_note_ids": [],
            "context_notes": [],
            "created_at": c_at,
            "updated_at": u_at,
        }

    def list_chat_sessions(self) -> list[dict[str, Any]]:
        rows = (
            self._conn()
            .execute(
                "SELECT s.id, s.title, s.updated_at, COUNT(m.id) AS message_count "
                "FROM chat_sessions s "
                "LEFT JOIN chat_messages m ON m.session_id = s.id AND m.status = 'complete' "
                "GROUP BY s.id, s.title, s.updated_at "
                "ORDER BY s.updated_at DESC, s.rowid DESC"
            )
            .fetchall()
        )
        return [
            {
                "id": str(r["id"]),
                "title": str(r["title"]),
                "message_count": int(r["message_count"]),
                "updated_at": str(r["updated_at"]),
            }
            for r in rows
        ]

    def delete_chat_session(self, session_id: str) -> bool:
        with self.transaction():
            cur = self._conn().execute("DELETE FROM chat_sessions WHERE id = ?", (session_id,))
            return (cur.rowcount or 0) > 0

    def rename_chat_session(self, session_id: str, new_title: str) -> Optional[dict[str, Any]]:
        with self.transaction():
            cur = self._conn().execute(
                "UPDATE chat_sessions SET title = ?, updated_at = ? WHERE id = ?",
                (new_title, _utc_now(), session_id),
            )
            if not cur.rowcount:
                return None
        return self.load_chat_session(session_id)

    @staticmethod
    def _citation_source_status(
        live_hash: Optional[str], deleted_at: Optional[str], cited_hash: str
    ) -> str:
        if live_hash is None or deleted_at is not None:
            return "deleted"
        if live_hash != cited_hash:
            return "changed"
        return "current"

    def load_chat_session(
        self, session_id: str, *, include_incomplete: bool = False
    ) -> Optional[dict[str, Any]]:
        conn = self._conn()
        s_row = conn.execute(
            "SELECT id, title, created_at, updated_at FROM chat_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if s_row is None:
            return None

        status_clause = "" if include_incomplete else "AND status = 'complete'"
        msg_rows = conn.execute(
            f"SELECT id, ordinal, role, content, status, created_at "
            f"FROM chat_messages WHERE session_id = ? {status_clause} ORDER BY ordinal ASC",
            (session_id,),
        ).fetchall()

        cit_rows = conn.execute(
            "SELECT mc.message_id, mc.display_ordinal, mc.doc_id, mc.cited_content_hash, "
            "mc.chunk_locator, mc.note_title_snapshot, mc.verification_json, "
            "d.content_hash AS live_hash, d.deleted_at AS live_deleted_at, d.title AS live_title "
            "FROM message_citations mc "
            "JOIN chat_messages m ON m.id = mc.message_id "
            "LEFT JOIN documents d ON d.id = mc.doc_id "
            "WHERE m.session_id = ? "
            "ORDER BY mc.message_id, mc.display_ordinal ASC",
            (session_id,),
        ).fetchall()

        citations_by_msg: dict[str, list[dict[str, Any]]] = {}
        for cr in cit_rows:
            ver = json.loads(cr["verification_json"]) if cr["verification_json"] else None
            status = self._citation_source_status(
                cr["live_hash"], cr["live_deleted_at"], str(cr["cited_content_hash"])
            )
            ordinal = int(cr["display_ordinal"])
            note_title = (
                str(cr["live_title"])
                if (status != "deleted" and cr["live_title"] is not None)
                else str(cr["note_title_snapshot"] or "")
            )
            citations_by_msg.setdefault(str(cr["message_id"]), []).append(
                {
                    "note_number": ordinal,
                    "display_ordinal": ordinal,
                    "note_id": str(cr["doc_id"]),
                    "doc_id": str(cr["doc_id"]),
                    "note_title": note_title,
                    "cited_content_hash": str(cr["cited_content_hash"]),
                    "chunk_locator": cr["chunk_locator"],
                    "source_status": status,
                    "verification": ver,
                }
            )

        messages: list[dict[str, Any]] = []
        last_complete_assistant_id: Optional[str] = None
        for mr in msg_rows:
            mid = str(mr["id"])
            if str(mr["role"]) == "assistant" and str(mr["status"]) == "complete":
                last_complete_assistant_id = mid
            messages.append(
                {
                    "id": mid,
                    "role": str(mr["role"]),
                    "content": str(mr["content"]),
                    "status": str(mr["status"]),
                    "citations": citations_by_msg.get(mid, []),
                }
            )

        context_notes: list[dict[str, Any]] = []
        target_ctx_msg_id = last_complete_assistant_id
        if target_ctx_msg_id is None:
            ctx_msg = conn.execute(
                "SELECT c.message_id FROM chat_session_context c "
                "JOIN chat_messages m ON m.id = c.message_id "
                "WHERE c.session_id = ? AND m.status = 'complete' "
                "ORDER BY m.ordinal DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            if ctx_msg is not None:
                target_ctx_msg_id = str(ctx_msg[0])

        if target_ctx_msg_id is not None:
            ctx_rows = conn.execute(
                "SELECT c.ordinal, c.doc_id, c.cited_content_hash, c.note_title_snapshot, "
                "d.title AS live_title, d.body AS live_body, "
                "d.content_hash AS live_hash, d.deleted_at AS live_deleted_at "
                "FROM chat_session_context c "
                "LEFT JOIN documents d ON d.id = c.doc_id "
                "WHERE c.session_id = ? AND c.message_id = ? "
                "ORDER BY c.ordinal ASC",
                (session_id, target_ctx_msg_id),
            ).fetchall()
            for row in ctx_rows:
                status = self._citation_source_status(
                    row["live_hash"], row["live_deleted_at"], str(row["cited_content_hash"])
                )
                title = (
                    str(row["live_title"])
                    if (status != "deleted" and row["live_title"] is not None)
                    else str(row["note_title_snapshot"] or "")
                )
                body = (
                    str(row["live_body"])
                    if (status != "deleted" and row["live_body"] is not None)
                    else ""
                )
                context_notes.append(
                    {
                        "id": str(row["doc_id"]),
                        "title": title,
                        "content": body,
                        "display_ordinal": int(row["ordinal"]),
                        "cited_content_hash": str(row["cited_content_hash"]),
                        "source_status": status,
                    }
                )

        return {
            "id": str(s_row["id"]),
            "title": str(s_row["title"]),
            "messages": messages,
            "relevant_note_ids": [c["id"] for c in context_notes],
            "context_notes": context_notes,
            "created_at": str(s_row["created_at"]),
            "updated_at": str(s_row["updated_at"]),
        }

    def commit_assistant_turn(
        self,
        session_id: str,
        user_content: str,
        assistant_content: str,
        citations: list[dict[str, Any]],
        context_notes: list[dict[str, Any]],
        *,
        auto_title: Optional[str] = None,
    ) -> dict[str, Any]:
        """Atomically persist user + assistant message, citations, and context."""
        import uuid

        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            s_row = conn.execute(
                "SELECT title FROM chat_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if s_row is None:
                raise KeyError(f"session not found: {session_id}")

            max_ord = int(
                conn.execute(
                    "SELECT COALESCE(MAX(ordinal), 0) FROM chat_messages WHERE session_id = ?",
                    (session_id,),
                ).fetchone()[0]
            )
            user_msg_id = str(uuid.uuid4())
            asst_msg_id = str(uuid.uuid4())

            conn.execute(
                "INSERT INTO chat_messages(id, session_id, ordinal, role, content, status, created_at) "
                "VALUES (?, ?, ?, 'user', ?, 'complete', ?)",
                (user_msg_id, session_id, max_ord + 1, user_content, now),
            )
            conn.execute(
                "INSERT INTO chat_messages(id, session_id, ordinal, role, content, status, created_at) "
                "VALUES (?, ?, ?, 'assistant', ?, 'complete', ?)",
                (asst_msg_id, session_id, max_ord + 2, assistant_content, now),
            )

            doc_ids = list(
                dict.fromkeys(
                    [str(n.get("id") or "") for n in context_notes if n.get("id")]
                    + [
                        str(c.get("doc_id") or c.get("note_id") or "")
                        for c in citations
                        if (c.get("doc_id") or c.get("note_id"))
                    ]
                )
            )
            doc_info: dict[str, dict[str, Any]] = {}
            for batch in self._sql_chunks(doc_ids):
                ph = ",".join("?" * len(batch))
                for r in conn.execute(
                    f"SELECT id, title, content_hash, deleted_at FROM documents WHERE id IN ({ph})",
                    batch,
                ).fetchall():
                    doc_info[str(r["id"])] = {
                        "title": str(r["title"] or ""),
                        "content_hash": str(r["content_hash"] or ""),
                        "deleted_at": r["deleted_at"],
                    }

            context_hashes = {
                str(note["id"]): str(note["content_hash"])
                for note in context_notes
                if note.get("id") and note.get("content_hash")
            }
            ctx_rows = []
            for idx, note in enumerate(context_notes, start=1):
                doc_id = str(note.get("id") or "")
                if not doc_id or doc_id not in doc_info:
                    continue
                info = doc_info[doc_id]
                c_hash = context_hashes.get(doc_id) or info["content_hash"]
                title_snap = str(note.get("title") or info["title"] or "")
                ctx_rows.append((session_id, asst_msg_id, idx, doc_id, c_hash, title_snap))
            if ctx_rows:
                conn.executemany(
                    "INSERT INTO chat_session_context("
                    "session_id, message_id, ordinal, doc_id, cited_content_hash, note_title_snapshot"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    ctx_rows,
                )

            cit_rows = []
            persisted_citations: list[dict[str, Any]] = []
            for c in citations:
                ordinal = int(c.get("display_ordinal") or c.get("note_number") or 0)
                doc_id = str(c.get("doc_id") or c.get("note_id") or "")
                if ordinal <= 0 or not doc_id:
                    continue
                info = doc_info.get(doc_id)
                c_hash = str(
                    c.get("cited_content_hash")
                    or context_hashes.get(doc_id)
                    or (info["content_hash"] if info else "")
                    or ""
                )
                title_snap = str(c.get("note_title") or (info["title"] if info else "") or "")
                locator = c.get("chunk_locator")
                status = self._citation_source_status(
                    info["content_hash"] if info else None,
                    info["deleted_at"] if info else None,
                    c_hash,
                )
                if info is not None:
                    cit_rows.append(
                        (asst_msg_id, ordinal, doc_id, c_hash, locator, title_snap, None)
                    )
                persisted_citations.append(
                    {
                        "note_number": ordinal,
                        "display_ordinal": ordinal,
                        "note_id": doc_id,
                        "doc_id": doc_id,
                        "note_title": title_snap,
                        "cited_content_hash": c_hash,
                        "chunk_locator": locator,
                        "source_status": status,
                        "verification": None,
                    }
                )
            if cit_rows:
                conn.executemany(
                    "INSERT INTO message_citations("
                    "message_id, display_ordinal, doc_id, cited_content_hash, chunk_locator, note_title_snapshot, verification_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    cit_rows,
                )

            new_title = str(s_row["title"])
            if new_title == "New Chat" and auto_title:
                new_title = auto_title
            conn.execute(
                "UPDATE chat_sessions SET title = ?, updated_at = ? WHERE id = ?",
                (new_title, now, session_id),
            )
            return {
                "user_message_id": user_msg_id,
                "assistant_message_id": asst_msg_id,
                "citations": persisted_citations,
                "title": new_title,
            }

    def mark_turn_cancelled(
        self,
        session_id: str,
        *,
        message_id: Optional[str] = None,
        partial_content: str = "",
    ) -> Optional[str]:
        import uuid

        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            s_row = conn.execute(
                "SELECT id FROM chat_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if s_row is None:
                return None
            if message_id:
                conn.execute(
                    "UPDATE chat_messages SET status = 'cancelled', content = ? "
                    "WHERE id = ? AND session_id = ?",
                    (partial_content, message_id, session_id),
                )
                return message_id
            max_ord = int(
                conn.execute(
                    "SELECT COALESCE(MAX(ordinal), 0) FROM chat_messages WHERE session_id = ?",
                    (session_id,),
                ).fetchone()[0]
            )
            msg_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO chat_messages(id, session_id, ordinal, role, content, status, created_at) "
                "VALUES (?, ?, ?, 'assistant', ?, 'cancelled', ?)",
                (msg_id, session_id, max_ord + 1, partial_content, now),
            )
            conn.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
            return msg_id

    def update_citation_verifications(
        self, message_id: str, verification_results: list[dict[str, Any]]
    ) -> int:
        if not message_id or not verification_results:
            return 0
        with self.transaction():
            conn = self._conn()
            updated = 0
            for item in verification_results:
                ordinal = item.get("display_ordinal") or item.get("note_number")
                if not ordinal:
                    continue
                cur = conn.execute(
                    "UPDATE message_citations SET verification_json = ? "
                    "WHERE message_id = ? AND display_ordinal = ?",
                    (json.dumps(item), message_id, int(ordinal)),
                )
                updated += cur.rowcount or 0
            return updated

    def sync_chat_messages(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        *,
        title: Optional[str] = None,
        auto_title: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Non-destructively sync trailing messages while preserving committed citations/context."""
        import uuid

        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            s_row = conn.execute(
                "SELECT title FROM chat_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if s_row is None:
                return None

            existing = conn.execute(
                "SELECT id, ordinal, role, content FROM chat_messages "
                "WHERE session_id = ? AND status = 'complete' ORDER BY ordinal ASC",
                (session_id,),
            ).fetchall()

            existing_ids = {str(ex["id"]) for ex in existing}
            tail = messages[len(existing) :] if len(messages) > len(existing) else []

            max_ord = int(
                conn.execute(
                    "SELECT COALESCE(MAX(ordinal), 0) FROM chat_messages WHERE session_id = ?",
                    (session_id,),
                ).fetchone()[0]
            )
            for idx, inc in enumerate(tail, start=1):
                candidate_id = str(inc.get("id") or "")
                if not candidate_id or candidate_id in existing_ids:
                    candidate_id = str(uuid.uuid4())
                else:
                    exists_global = conn.execute(
                        "SELECT 1 FROM chat_messages WHERE id = ?", (candidate_id,)
                    ).fetchone()
                    if exists_global is not None:
                        candidate_id = str(uuid.uuid4())
                existing_ids.add(candidate_id)
                conn.execute(
                    "INSERT INTO chat_messages(id, session_id, ordinal, role, content, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 'complete', ?)",
                    (
                        candidate_id,
                        session_id,
                        max_ord + idx,
                        str(inc.get("role", "user")),
                        str(inc.get("content", "")),
                        now,
                    ),
                )

            final_title = title if title is not None else str(s_row["title"])
            if final_title == "New Chat" and auto_title:
                final_title = auto_title
            conn.execute(
                "UPDATE chat_sessions SET title = ?, updated_at = ? WHERE id = ?",
                (final_title, now, session_id),
            )
        return self.load_chat_session(session_id)

    # ------------------------------------------------------------------ #
    # Typed allowlisted user preferences
    # ------------------------------------------------------------------ #

    def get_preferences(self) -> dict[str, Any]:
        rows = self._conn().execute("SELECT key, value_json FROM user_preferences").fetchall()
        out: dict[str, Any] = {}
        for r in rows:
            out[str(r["key"])] = json.loads(r["value_json"])
        return out

    def set_preferences(self, values: dict[str, Any]) -> None:
        if not values:
            return
        now = _utc_now()
        with self.transaction():
            conn = self._conn()
            for key, val in values.items():
                conn.execute(
                    "INSERT INTO user_preferences(key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                    (key, json.dumps(val), now),
                )


def stable_attachment_id(doc_id: str, ordinal: int) -> str:
    import hashlib

    return hashlib.sha256(f"{doc_id}:{ordinal}".encode()).hexdigest()
