"""Tests for Task 004 D6: Typed, allowlisted user_preferences service and routes."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dependencies import get_preferences_service
from app.routes.preferences import router as preferences_router
from app.services.preferences_service import PreferencesService
from app.store import SQLiteStore


@pytest.fixture
def prefs_client(tmp_path):
    store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
    svc = PreferencesService(store=store)
    app = FastAPI()
    app.include_router(preferences_router)
    app.dependency_overrides[get_preferences_service] = lambda: svc
    try:
        with TestClient(app) as client:
            yield client, store, svc
    finally:
        store.close_all()


def test_preferences_default_and_persistence(prefs_client, tmp_path):
    client, store, _ = prefs_client

    r = client.get("/api/preferences")
    assert r.status_code == 200
    assert r.json() == {"theme": "LIGHT"}

    p = client.patch("/api/preferences", json={"theme": "DARK"})
    assert p.status_code == 200
    assert p.json() == {"theme": "DARK"}

    # Re-open fresh service over the same SQLite database.
    reopened = PreferencesService(store=store)
    assert reopened.get_preferences() == {"theme": "DARK"}
    assert client.get("/api/preferences").json() == {"theme": "DARK"}


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"unknown_key": "value"},
        {"llm_api_key": "sk-secret"},
        {"api_key": "secret"},
        {"token": "bearer-xyz"},
        {"library_path": "C:/some/path"},
        {"theme": "BLUE"},
        {"theme": 123},
        {"theme": None},
        {"theme": "sk-not-a-theme"},
    ],
)
def test_preferences_rejects_unknown_credential_or_invalid_values(prefs_client, bad_payload):
    client, _, svc = prefs_client

    resp = client.patch("/api/preferences", json=bad_payload)
    assert resp.status_code == 422

    with pytest.raises((ValueError, TypeError)):
        svc.update_preferences(bad_payload)

    assert client.get("/api/preferences").json() == {"theme": "LIGHT"}
