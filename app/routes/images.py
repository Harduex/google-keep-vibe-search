"""Serve attachment bytes exclusively from the selected SQLite library."""

import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api", tags=["images"])


def _attachment_response(attachment_id: str, request: Request):
    if not re.fullmatch(r"[a-f0-9]{64}", attachment_id):
        raise HTTPException(status_code=404, detail="Attachment not found")
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Library unavailable")
    info = store.attachment_info(attachment_id)
    if info is None:
        raise HTTPException(status_code=404, detail="Attachment not found")
    return StreamingResponse(
        store.iter_attachment(attachment_id, info=info),
        media_type=(
            info["mime_type"]
            if re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", info["mime_type"])
            else "application/octet-stream"
        ),
        headers={"Content-Length": str(info["byte_size"]), "Cache-Control": "no-store"},
    )


@router.get("/attachments/{attachment_id}")
def get_attachment(attachment_id: str, request: Request):
    return _attachment_response(attachment_id, request)


@router.get("/image/{image_id:path}")
def get_image(image_id: str, request: Request):
    return _attachment_response(image_id, request)
