"""Tests for the SQLite-backed session service."""

import sqlite3
import time
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dependencies import get_session_service
from app.models.chat import ChatMessage
from app.routes.chat import router as chat_router
from app.services.session_service import SessionService
from app.store import SQLiteStore


@pytest.fixture
def session_service(tmp_path):
    """Create a SessionService backed by an isolated SQLiteStore."""
    store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
    service = SessionService(store=store)
    try:
        yield service
    finally:
        store.close_all()


class TestSessionService:
    def test_create_session(self, session_service):
        session = session_service.create_session("Test Chat")
        assert session.id
        assert session.title == "Test Chat"
        assert session.messages == []
        assert session.created_at
        assert session.updated_at

    def test_create_session_default_title(self, session_service):
        session = session_service.create_session()
        assert session.title == "New Chat"

    def test_load_session(self, session_service):
        created = session_service.create_session("Load Test")
        loaded = session_service.load_session(created.id)
        assert loaded is not None
        assert loaded.id == created.id
        assert loaded.title == "Load Test"

    def test_load_nonexistent_session(self, session_service):
        result = session_service.load_session("nonexistent-id")
        assert result is None

    def test_save_session_updates_timestamp(self, session_service):
        session = session_service.create_session("Time Test")
        original_updated = session.updated_at

        session.messages.append(ChatMessage(role="user", content="Hello"))
        session_service.save_session(session)

        loaded = session_service.load_session(session.id)
        assert loaded is not None
        assert loaded.updated_at >= original_updated
        assert len(loaded.messages) == 1

    def test_delete_session(self, session_service):
        session = session_service.create_session("Delete Me")
        assert session_service.delete_session(session.id) is True
        assert session_service.load_session(session.id) is None

    def test_delete_nonexistent_session(self, session_service):
        assert session_service.delete_session("nope") is False

    def test_list_sessions_empty(self, session_service):
        sessions = session_service.list_sessions()
        assert sessions == []

    def test_list_sessions(self, session_service):
        session_service.create_session("First")
        session_service.create_session("Second")
        session_service.create_session("Third")

        sessions = session_service.list_sessions()
        assert len(sessions) == 3
        titles = [s.title for s in sessions]
        assert "First" in titles
        assert "Second" in titles
        assert "Third" in titles

    def test_list_sessions_sorted_by_recency(self, session_service):
        s1 = session_service.create_session("Older")
        time.sleep(0.002)
        s2 = session_service.create_session("Newer")
        time.sleep(0.002)
        s1.messages.append(ChatMessage(role="user", content="new message"))
        session_service.save_session(s1)

        sessions = session_service.list_sessions()
        summary_map = {s.id: s for s in sessions}
        assert summary_map[s1.id].updated_at >= summary_map[s2.id].updated_at
        assert sessions[0].id == s1.id

    def test_list_sessions_message_count(self, session_service):
        session = session_service.create_session("With Messages")
        session.messages = [
            ChatMessage(role="user", content="Hello"),
            ChatMessage(role="assistant", content="Hi there!"),
            ChatMessage(role="user", content="How are you?"),
        ]
        session_service.save_session(session)

        sessions = session_service.list_sessions()
        summary = next(s for s in sessions if s.id == session.id)
        assert summary.message_count == 3

    def test_rename_session(self, session_service):
        session = session_service.create_session("Original")
        renamed = session_service.rename_session(session.id, "Renamed")
        assert renamed is not None
        assert renamed.title == "Renamed"

        loaded = session_service.load_session(session.id)
        assert loaded is not None
        assert loaded.title == "Renamed"

    def test_rename_nonexistent_session(self, session_service):
        result = session_service.rename_session("nope", "New Name")
        assert result is None

    def test_auto_title_from_first_user_message(self, session_service):
        session = session_service.create_session()
        session.messages = [
            ChatMessage(role="user", content="What are my notes about AI?"),
            ChatMessage(role="assistant", content="Your notes mention several AI topics."),
        ]
        title = session_service.auto_title(session)
        assert title == "What are my notes about AI?"

    def test_auto_title_truncation(self, session_service):
        session = session_service.create_session()
        long_message = "A" * 100
        session.messages = [ChatMessage(role="user", content=long_message)]
        title = session_service.auto_title(session)
        assert len(title) <= 83
        assert title.endswith("...")

    def test_auto_title_no_user_messages(self, session_service):
        session = session_service.create_session()
        session.messages = [ChatMessage(role="assistant", content="Hi!")]
        title = session_service.auto_title(session)
        assert title == "New Chat"

    def test_auto_title_empty_messages(self, session_service):
        session = session_service.create_session()
        title = session_service.auto_title(session)
        assert title == "New Chat"


class TestHonestExceptionHandling:
    def test_load_session_handles_sqlite_error_cleanly(self, session_service, caplog):
        created = session_service.create_session("real")
        with (
            caplog.at_level("WARNING"),
            patch.object(
                session_service.store,
                "load_chat_session",
                side_effect=sqlite3.DatabaseError("simulated db fault"),
            ),
        ):
            result = session_service.load_session(created.id)
        assert result is None
        assert any("DatabaseError" in r.message for r in caplog.records)

    def test_load_session_propagates_unexpected_errors(self, session_service):
        created = session_service.create_session("real")
        with patch.object(
            session_service.store,
            "load_chat_session",
            side_effect=RuntimeError("simulated programming error"),
        ):
            with pytest.raises(RuntimeError, match="simulated programming error"):
                session_service.load_session(created.id)

    def test_list_sessions_propagates_unexpected_errors(self, session_service):
        session_service.create_session("real")
        with patch.object(
            session_service.store,
            "list_chat_sessions",
            side_effect=RuntimeError("simulated programming error"),
        ):
            with pytest.raises(RuntimeError, match="simulated programming error"):
                session_service.list_sessions()


class TestCheapListing:
    def test_message_count_uses_sql_aggregate_without_loading_sessions(self, session_service):
        session = session_service.create_session("With Messages")
        session.messages = [ChatMessage(role="user", content=f"msg {i}") for i in range(5)]
        session_service.save_session(session)

        with patch.object(
            session_service.store,
            "load_chat_session",
            side_effect=AssertionError("list_sessions must not load full sessions"),
        ):
            sessions = session_service.list_sessions()
        assert len(sessions) == 1
        assert sessions[0].message_count == 5


@pytest.fixture
def app_with_router(session_service):
    app = FastAPI()
    app.include_router(chat_router)
    app.dependency_overrides[get_session_service] = lambda: session_service
    return app


@pytest.fixture
def client(app_with_router):
    return TestClient(app_with_router)


class TestRenameRouteContract:
    def test_body_renamed_roundtrips_special_chars(self, client, session_service):
        created = session_service.create_session("Original")
        tricky = 'A & B # C / D ? E " \\"'
        resp = client.patch(
            f"/api/chat/sessions/{created.id}",
            json={"title": tricky},
        )
        assert resp.status_code == 200, resp.text
        loaded = session_service.load_session(created.id)
        assert loaded is not None
        assert loaded.title == tricky

    def test_query_param_still_accepted_as_alias(self, client, session_service):
        created = session_service.create_session("Original")
        resp = client.patch(
            f"/api/chat/sessions/{created.id}",
            params={"title": "From Query"},
        )
        assert resp.status_code == 200, resp.text
        loaded = session_service.load_session(created.id)
        assert loaded is not None
        assert loaded.title == "From Query"

    def test_body_preferred_over_query(self, client, session_service):
        created = session_service.create_session("Original")
        resp = client.patch(
            f"/api/chat/sessions/{created.id}?title=from-query",
            json={"title": "from-body"},
        )
        assert resp.status_code == 200
        loaded = session_service.load_session(created.id)
        assert loaded is not None
        assert loaded.title == "from-body"

    def test_missing_title_is_422(self, client, session_service):
        created = session_service.create_session("Original")
        resp = client.patch(f"/api/chat/sessions/{created.id}")
        assert resp.status_code == 422

    def test_rename_unknown_session_is_404(self, client):
        resp = client.patch("/api/chat/sessions/nope", json={"title": "x"})
        assert resp.status_code == 404
