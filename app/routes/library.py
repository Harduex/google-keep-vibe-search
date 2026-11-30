"""Library status, explicit import, online backup, and offline restore routes (RM-12)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.core.config import settings
from app.core.library_activity import LibraryBusyError
from app.core.lifespan import (
    cancel_background_check,
    publish_library_changes,
    reopen_library_state,
    run_library_worker,
    stop_library_activity,
)
from app.core.redact import safe_exc
from app.ingest import IngestService
from app.store.backup import BackupError, BackupVerificationError, create_backup, restore_backup

router = APIRouter(prefix="/api/library", tags=["library"])


class LibraryImportRequest(BaseModel):
    path: Optional[str] = None
    source_key: Optional[str] = None
    importer: str = "keep-takeout"
    dry_run: bool = False


class LibraryBackupRequest(BaseModel):
    destination_path: Optional[str] = None


class LibraryRestoreRequest(BaseModel):
    backup_path: str


def _store_or_503(request: Request):
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="library store is not initialized")
    return store


@router.get("/status")
def get_library_status(request: Request):
    """Return structural library status without exposing private paths or note text."""
    store = _store_or_503(request)
    source_key = getattr(settings, "default_source_key", "keep")
    source_row = store.get_source(source_key)
    configured_path = settings.google_keep_path.strip()
    bg_state = getattr(request.app.state, "library_status", {}) or {}
    recent_imports = store.list_imports(limit=1)
    latest_import = recent_imports[0] if recent_imports else None
    last_checked_at = source_row.get("last_checked_at") if source_row else None

    return {
        "initialized": True,
        "ready": bool(getattr(request.app.state, "ready", False)),
        "schema_version": store.schema_version(),
        "corpus_generation": store.corpus_generation(),
        "document_count": store.count_documents(),
        "source_configured": bool(configured_path),
        "source_available": bool(configured_path and Path(configured_path).is_dir()),
        "background_check": bg_state.get("background_check", "idle"),
        "checks_scheduled": int(bg_state.get("checks_scheduled", 0)),
        "last_checked_at": last_checked_at,
        "last_error": bg_state.get("last_error"),
        "pending_conflicts": store.count_pending_conflicts(),
        "latest_import": (
            {
                "id": latest_import["id"],
                "status": latest_import["status"],
                "added": latest_import["added"],
                "updated": latest_import["updated"],
                "removed": latest_import["removed"],
                "unchanged": latest_import["unchanged"],
                "ambiguous": latest_import["ambiguous"],
                "finished_at": latest_import["finished_at"],
            }
            if latest_import
            else None
        ),
    }


@router.post("/import")
async def trigger_library_import(payload: LibraryImportRequest, request: Request):
    """Explicit owner-initiated import from Keep folder; refreshes live indexes."""
    _store_or_503(request)
    source_key = payload.source_key or getattr(settings, "default_source_key", "keep")
    target_path = (payload.path or settings.google_keep_path or "").strip()
    if not target_path:
        raise HTTPException(status_code=400, detail="no source folder specified")
    if not Path(target_path).is_dir():
        raise HTTPException(status_code=404, detail="import source directory not found")

    lock = getattr(request.app.state, "_library_lock", None)
    await cancel_background_check(request.app)

    async def _run():
        store = _store_or_503(request)

        def _sync():
            pipeline = IngestService(store, request.app.state.vectors, request.app.state.embedder)
            with publish_library_changes(request.app):
                return pipeline.ingest(
                    source_key=source_key,
                    importer_key=payload.importer,
                    path=target_path,
                    dry_run=payload.dry_run,
                )

        try:
            change_set = await run_library_worker(_sync)
        except KeyError as exc:
            raise HTTPException(
                status_code=400, detail=f"unknown importer: {safe_exc(exc)}"
            ) from exc
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"import path not found: {safe_exc(exc)}"
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=500, detail=f"library import failed: {safe_exc(exc)}"
            ) from exc

        return {
            "source_key": source_key,
            "importer": payload.importer,
            "dry_run": payload.dry_run,
            "import_id": change_set.import_id,
            "document_count": store.count_documents(),
            "counts": {
                "added": len(change_set.added),
                "updated": len(change_set.updated),
                "removed": len(change_set.removed),
                "unchanged": len(change_set.unchanged),
                "metadata_updated": len(change_set.metadata_updated),
                "attachments_updated": len(change_set.attachments_updated),
                "ambiguous": len(change_set.ambiguous),
            },
        }

    if lock is not None:
        async with lock:
            return await _run()
    return await _run()


@router.post("/backup")
async def create_library_backup(payload: LibraryBackupRequest, request: Request):
    """Create a verified online SQLite snapshot at a private destination."""
    _store_or_503(request)
    if payload.destination_path:
        dest = Path(payload.destination_path)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = Path(settings.resolved_library_dir) / "backups" / f"library-{stamp}.sqlite3"

    async def _run():
        try:
            return await run_library_worker(create_backup, _store_or_503(request), dest)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"invalid backup request: {safe_exc(exc)}"
            ) from exc
        except (BackupError, OSError) as exc:
            raise HTTPException(
                status_code=500, detail=f"library backup failed: {safe_exc(exc)}"
            ) from exc

    lock = getattr(request.app.state, "_library_lock", None)
    if lock is not None:
        async with lock:
            return await _run()
    return await _run()


@router.post("/restore")
async def restore_library_backup(payload: LibraryRestoreRequest, request: Request):
    """Validate and atomically activate a restored library, reloading live state."""
    _store_or_503(request)
    lock = getattr(request.app.state, "_library_lock", None)
    await cancel_background_check(request.app)

    async def _run():
        try:
            return await run_library_worker(
                restore_backup,
                payload.backup_path,
                settings.resolved_library_path,
                stop_cb=lambda: stop_library_activity(request.app),
                reopen_cb=lambda: reopen_library_state(request.app),
            )
        except (BackupVerificationError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"invalid backup file: {safe_exc(exc)}"
            ) from exc
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"backup file not found: {safe_exc(exc)}"
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=500, detail=f"library restore failed: {safe_exc(exc)}"
            ) from exc

    async def _locked_run():
        if lock is not None:
            async with lock:
                return await _run()
        return await _run()

    activity = getattr(request.app.state, "library_activity", None)
    if activity is None:
        return await _locked_run()
    try:
        async with activity.exclusive_restore():
            return await _locked_run()
    except LibraryBusyError as exc:
        raise HTTPException(
            status_code=503, detail="Library is busy; retry restore", headers={"Retry-After": "1"}
        ) from exc
