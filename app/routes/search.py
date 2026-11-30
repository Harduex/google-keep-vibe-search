import io

from fastapi import APIRouter, Depends, File, UploadFile

from app.core.config import settings
from app.core.dependencies import get_note_service, get_search_service
from app.core.exceptions import ImageProcessorNotInitialized, ImageSearchDisabled, InvalidFileType
from app.core.redact import safe_exc
from app.models.search import SearchRequest
from app.services.note_service import NoteService
from app.services.search_service import SearchService

router = APIRouter(prefix="/api", tags=["search"])


@router.get("/search")
def search_get(
    q: str = "",
    search_service: SearchService = Depends(get_search_service),
    note_service: NoteService = Depends(get_note_service),
):
    results = search_service.search(q)
    filtered = note_service.filter_by_excluded_tags(results)
    return {"results": note_service.enrich_with_tags(filtered)}


@router.post("/search")
def search_post(
    request: SearchRequest,
    search_service: SearchService = Depends(get_search_service),
    note_service: NoteService = Depends(get_note_service),
):
    results = search_service.search(request.query)
    filtered = note_service.filter_by_excluded_tags(results)
    return {"results": note_service.enrich_with_tags(filtered)}


@router.post("/search/image")
async def search_by_image(
    file: UploadFile = File(...),
    search_service: SearchService = Depends(get_search_service),
):
    if not settings.enable_image_search:
        raise ImageSearchDisabled()

    if not search_service.image_processor:
        raise ImageProcessorNotInitialized()

    if not file.content_type or not file.content_type.startswith("image/"):
        raise InvalidFileType("an image")

    try:
        contents = await file.read()
        results = search_service.search_by_image(io.BytesIO(contents))
        return {"results": results}
    except Exception as e:
        from fastapi import HTTPException

        raise HTTPException(status_code=500, detail=f"Error searching by image: {safe_exc(e)}")
