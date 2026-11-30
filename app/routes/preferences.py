"""Routes for typed, allowlisted user preferences (RM-12 D6)."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException

from app.core.dependencies import get_preferences_service
from app.core.redact import safe_exc
from app.services.preferences_service import PreferencesService

router = APIRouter(prefix="/api", tags=["preferences"])


@router.get("/preferences")
def get_preferences(
    preferences_service: PreferencesService = Depends(get_preferences_service),
):
    return preferences_service.get_preferences()


@router.patch("/preferences")
def update_preferences(
    payload: Dict[str, Any] = Body(...),
    preferences_service: PreferencesService = Depends(get_preferences_service),
):
    try:
        return preferences_service.update_preferences(payload)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=422, detail=f"invalid preferences: {safe_exc(exc)}"
        ) from exc
