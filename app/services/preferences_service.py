"""Typed, allowlisted user preferences service backed by SQLiteStore (RM-12 D6)."""

from __future__ import annotations

from typing import Any, Dict

from app.store.sqlite import SQLiteStore

ALLOWED_PREFERENCE_VALUES: dict[str, tuple[str, ...]] = {
    "theme": ("LIGHT", "DARK"),
}

DEFAULT_PREFERENCES: dict[str, Any] = {
    "theme": "LIGHT",
}


def validate_preferences_patch(payload: Any) -> dict[str, Any]:
    """Validate and return a sanitized dict of allowlisted user preferences."""
    if not isinstance(payload, dict):
        raise ValueError("Preferences payload must be an object")
    if not payload:
        raise ValueError("Preferences payload cannot be empty")
    cleaned: dict[str, Any] = {}
    for key, value in payload.items():
        if key not in ALLOWED_PREFERENCE_VALUES:
            raise ValueError(f"Preference key not allowlisted: {key}")
        if not isinstance(value, str):
            raise ValueError(f"Invalid type for preference '{key}'")
        allowed = ALLOWED_PREFERENCE_VALUES[key]
        if value not in allowed:
            raise ValueError(f"Invalid value for preference '{key}'")
        cleaned[key] = value
    return cleaned


class PreferencesService:
    """Persist and retrieve allowlisted user preferences from SQLiteStore."""

    def __init__(self, store: SQLiteStore):
        if store is None:
            raise ValueError("PreferencesService requires an explicit SQLiteStore")
        self.store = store

    def get_preferences(self) -> Dict[str, Any]:
        stored = self.store.get_preferences()
        merged = dict(DEFAULT_PREFERENCES)
        for key, allowed in ALLOWED_PREFERENCE_VALUES.items():
            val = stored.get(key)
            if isinstance(val, str) and val in allowed:
                merged[key] = val
        return merged

    def update_preferences(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        validated = validate_preferences_patch(updates)
        self.store.set_preferences(validated)
        return self.get_preferences()
