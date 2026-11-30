"""``POST /api/imports`` and ``GET /api/imports``.

The POST endpoint takes an ``ImportRequest`` (source_key + importer key +
path + dry_run flag) and runs the ingestion pipeline. For ``dry_run=True``
nothing is written — the response is the diff preview. For real runs the
result is recorded in the same transaction as the imported documents.

Streaming (``POST /api/imports/stream``) reuses the chat NDJSON
StreamingProtocol — it emits ``phase`` / ``done`` / ``error`` frames, exactly
the types the client already consumes, so no second protocol exists.

The heavy embedding/model dependencies are imported lazily inside the
handler so importing this module does not pull SentenceTransformer or
litellm into ``app.main``'s import graph. That keeps
``test_wired_app_loads_no_real_models`` hermetic (no real model weights load
just because the router is wired).
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.core.redact import safe_exc
from app.models.imports import (
    ConflictResolutionRequest,
    ImportCounts,
    ImportListResponse,
    ImportRecord,
    ImportRequest,
    ImportResponse,
)
from app.store import SQLiteStore

log = logging.getLogger("app.routes.imports")

router = APIRouter(prefix="/api/imports", tags=["imports"])


def _store_from_request(request: Request) -> SQLiteStore:
    """Return the application-scoped SQLiteStore from ``app.state``.

    Lives on ``app.state.store``, put there by the app's startup. If the
    attribute is absent the route reports 503 rather than guessing at a
    path: constructing a store here would silently bypass startup and
    could point at the wrong file, so we refuse instead.
    """
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="document store is not initialised on this server",
        )
    return store


def _service_from_request(request: Request):
    """Build an IngestService from the request's app state.

    The vector store and embedder are likewise expected on ``app.state``.
    A caller that has not wired state yet gets a 503 — the route is reachable
    but cannot run.
    """
    from app.ingest import IngestService

    store = _store_from_request(request)
    vectors = getattr(request.app.state, "vectors", None)
    embedder = getattr(request.app.state, "embedder", None)
    if vectors is None or embedder is None:
        raise HTTPException(
            status_code=503,
            detail="vector store or embedder is not initialised on this server",
        )
    return IngestService(store, vectors, embedder)


@asynccontextmanager
async def _library_write(request: Request):
    from app.core.lifespan import cancel_background_check

    await cancel_background_check(request.app)
    lock = getattr(request.app.state, "_library_lock", None)
    if lock is None:
        yield
    else:
        async with lock:
            yield


def _with_library_publication(request: Request, operation, *args, **kwargs):
    from app.core.lifespan import publish_library_changes

    with publish_library_changes(request.app):
        return operation(*args, **kwargs)


@router.post("", response_model=ImportResponse)
async def import_documents(payload: ImportRequest, request: Request):
    """Run one import. ``dry_run=True`` returns the diff preview, writes nothing."""
    from app.core.lifespan import run_library_worker

    async with _library_write(request):
        service = _service_from_request(request)
        try:
            change_set = await run_library_worker(
                _with_library_publication,
                request,
                service.ingest,
                source_key=payload.source_key,
                importer_key=payload.importer,
                path=payload.path,
                dry_run=payload.dry_run,
            )
        except KeyError as e:
            raise HTTPException(status_code=400, detail=f"unknown importer: {safe_exc(e)}") from e
        except FileNotFoundError as e:
            raise HTTPException(
                status_code=404, detail=f"import path not found: {safe_exc(e)}"
            ) from e
        except Exception as e:
            log.warning("import failed: exc=%s", type(e).__name__)
            raise HTTPException(status_code=500, detail=f"import failed: {safe_exc(e)}") from e

    counts = ImportCounts(
        added=len(change_set.added),
        updated=len(change_set.updated),
        removed=len(change_set.removed),
        unchanged=len(change_set.unchanged),
        metadata_updated=len(change_set.metadata_updated),
        attachments_updated=len(change_set.attachments_updated),
        ambiguous=len(change_set.ambiguous),
    )

    return ImportResponse(
        source_key=payload.source_key,
        importer=payload.importer,
        dry_run=payload.dry_run,
        counts=counts,
        import_id=change_set.import_id,
    )


@router.post("/stream")
async def import_documents_stream(payload: ImportRequest, request: Request):
    """NDJSON-streaming variant of :func:`import_documents`.

    Reuses the existing ``StreamingProtocol`` (phase / done / error frames)
    so the client does not have to learn a second protocol. ``dry_run`` is
    honoured — the stream then previews without writing.
    """
    from app.core.lifespan import run_library_worker
    from app.services.streaming_protocol import StreamingProtocol

    _service_from_request(request)

    async def _gen():
        async with _library_write(request):
            service = _service_from_request(request)
            frames = service.ingest_streaming(
                source_key=payload.source_key,
                importer_key=payload.importer,
                path=payload.path,
                dry_run=payload.dry_run,
            )
            try:
                while (
                    frame := await run_library_worker(
                        _with_library_publication, request, next, frames, None
                    )
                ) is not None:
                    frame_type = json.loads(frame)["type"]
                    yield frame
                    if frame_type in ("done", "error"):
                        break
            except Exception as exc:
                log.warning("import stream failed: exc=%s", safe_exc(exc))
                yield StreamingProtocol().error(f"import failed: {safe_exc(exc)}")
            finally:
                await run_library_worker(frames.close)

    return StreamingResponse(_gen(), media_type="application/x-ndjson")


@router.get("", response_model=ImportListResponse)
def list_imports(request: Request, limit: int = 50):
    """Return recent import runs, newest first, from the ``imports`` table."""
    store = _store_from_request(request)
    rows = store.list_imports(limit=limit)
    records = [
        ImportRecord(
            id=int(r.get("id", 0)),
            source_key=str(r.get("source_key", "")),
            started_at=r.get("started_at"),
            finished_at=r.get("finished_at"),
            added=int(r.get("added", 0)),
            updated=int(r.get("updated", 0)),
            removed=int(r.get("removed", 0)),
            unchanged=int(r.get("unchanged", 0)),
            restored=int(r.get("restored", 0)),
            metadata_updated=int(r.get("metadata_updated", 0)),
            attachments_updated=int(r.get("attachments_updated", 0)),
            ambiguous=int(r.get("ambiguous", 0)),
        )
        for r in rows
    ]
    return ImportListResponse(imports=records)


@router.get("/conflicts")
def list_import_conflicts(request: Request):
    return {"conflicts": _store_from_request(request).list_import_conflicts()}


@router.post("/conflicts/{conflict_id}/resolve")
async def resolve_import_conflict(
    conflict_id: str, payload: ConflictResolutionRequest, request: Request
):
    from app.core.lifespan import run_library_worker

    async with _library_write(request):
        try:
            result = await run_library_worker(
                _with_library_publication,
                request,
                _store_from_request(request).resolve_import_conflict,
                conflict_id,
                payload.action,
                payload.doc_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Conflict not found") from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=409, detail="Conflict decision cannot be applied"
            ) from exc
    return result
