"""Validated requests and import audit responses for the selected library."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel


class ImportRequest(BaseModel):
    """Body of ``POST /api/imports``.

    ``source_key`` namespaces identity (two sources may carry the same
    ``external_id`` without colliding). ``importer`` is a key in the importer
    registry (``"keep-takeout"``, ``"markdown-dir"``). ``path`` is the folder
    the importer reads. ``dry_run`` computes counts without writing.
    """

    source_key: str
    importer: str
    path: str
    dry_run: bool = False
    # When true, the route streams NDJSON progress frames via the existing
    # StreamingProtocol (phase / done / error). Off by default so the common
    # small-import case stays a plain JSON round-trip.
    stream: bool = False


class ImportCounts(BaseModel):
    """Per-bucket counts. Mirrors ``ChangeSet`` with ``unchanged`` as a count."""

    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    metadata_updated: int = 0
    attachments_updated: int = 0
    ambiguous: int = 0


class ImportResponse(BaseModel):
    """Result of a (non-streaming) import call."""

    source_key: str
    importer: str
    dry_run: bool
    counts: ImportCounts
    # Set for real (non-dry-run) runs; absent for previews.
    import_id: Optional[int] = None


class ImportRecord(BaseModel):
    """One row from the ``imports`` history table."""

    id: int
    source_key: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    metadata_updated: int = 0
    attachments_updated: int = 0
    ambiguous: int = 0
    restored: int = 0


class ImportListResponse(BaseModel):
    """Response of ``GET /api/imports`` — recent runs, newest first."""

    imports: List[ImportRecord]


class ConflictResolutionRequest(BaseModel):
    action: Literal["resolve_match", "resolve_new", "dismiss"]
    doc_id: Optional[str] = None
