import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.core.dependencies import get_categorization_service, get_note_service
from app.core.redact import safe_exc
from app.models.organize import ApplyProposalsRequest, CategorizeRequest
from app.services.categorization_service import CategorizationService
from app.services.note_service import NoteService
from app.services.proposal_store import (
    clear_pending_proposals,
    load_pending_actions,
    load_pending_proposals,
    save_pending_actions,
    save_pending_proposals,
)

router = APIRouter(prefix="/api/organize", tags=["organize"])

PARTIAL_PERSIST_EVERY = 5


async def _persisting_stream(source, granularity, store, corpus_generation):
    """Pass the categorization stream through, persisting proposals in SQLite as they arrive."""
    partial: list = []
    since_persist = 0
    try:
        async for chunk in source:
            if store.corpus_generation() != corpus_generation:
                raise ValueError("Categorization input generation is stale")
            try:
                frame = json.loads(chunk.decode() if isinstance(chunk, bytes) else chunk)
                ftype = frame.get("type")
                if ftype == "proposal" and frame.get("proposal"):
                    proposal = frame["proposal"]
                    identity = proposal.get("proposal_id")
                    existing = next(
                        (
                            i
                            for i, item in enumerate(partial)
                            if identity and item.get("proposal_id") == identity
                        ),
                        None,
                    )
                    if existing is None:
                        partial.append(proposal)
                    else:
                        partial[existing] = proposal
                    since_persist += 1
                    if existing is not None or since_persist >= PARTIAL_PERSIST_EVERY:
                        save_pending_proposals(
                            store, list(partial), granularity, corpus_generation=corpus_generation
                        )
                        since_persist = 0
                elif ftype in ("proposals", "label_updates") and frame.get("proposals"):
                    save_pending_proposals(
                        store,
                        frame["proposals"],
                        granularity,
                        corpus_generation=corpus_generation,
                    )
                    partial = list(frame["proposals"])
                    since_persist = 0
            except (json.JSONDecodeError, AttributeError, UnicodeDecodeError):
                pass
            yield chunk
    except Exception as exc:
        yield (json.dumps({"type": "error", "error": safe_exc(exc)}) + "\n").encode()
    finally:
        await source.aclose()


@router.post("/categorize")
async def categorize(
    request: CategorizeRequest,
    categorization_service: CategorizationService = Depends(get_categorization_service),
    note_service: NoteService = Depends(get_note_service),
):
    store = categorization_service.store or note_service.store
    corpus_generation = store.corpus_generation()
    return StreamingResponse(
        _persisting_stream(
            categorization_service.categorize(granularity=request.granularity),
            request.granularity,
            store,
            corpus_generation,
        ),
        media_type="application/x-ndjson",
    )


@router.get("/pending")
def get_pending_proposals(note_service: NoteService = Depends(get_note_service)):
    """Proposals generated earlier and not yet applied, so a reload does not lose them."""
    payload = load_pending_proposals(note_service.store)
    if payload is None:
        return {"proposals": [], "generated_at": None, "granularity": None, "actions": {}}
    payload.setdefault("actions", load_pending_actions(note_service.store))
    return payload


@router.delete("/pending")
def discard_pending_proposals(note_service: NoteService = Depends(get_note_service)):
    """Explicitly mark pending proposals as discarded in SQLite."""
    clear_pending_proposals(note_service.store)
    return {"discarded": True}


class PendingActionsRequest(BaseModel):
    actions: dict


@router.put("/pending/actions")
def put_pending_actions(
    request: PendingActionsRequest,
    note_service: NoteService = Depends(get_note_service),
):
    """Persist the client's staged decisions in SQLite so consolidation locks them."""
    save_pending_actions(
        note_service.store, request.actions if isinstance(request.actions, dict) else {}
    )
    return {"stored": True}


@router.post("/apply")
def apply_proposals(
    request: ApplyProposalsRequest,
    note_service: NoteService = Depends(get_note_service),
):
    try:
        return note_service.apply_proposals(
            request.actions, idempotency_key=request.idempotency_key
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"invalid apply request: {safe_exc(exc)}"
        ) from exc
