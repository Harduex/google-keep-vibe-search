"""Chat session, message, citation, and context persistence backed by SQLiteStore (RM-12 D4)."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.core.redact import safe_exc, safe_meta
from app.models.chat import ChatSession, ChatSessionSummary
from app.store.sqlite import SQLiteStore

logger = logging.getLogger(__name__)


class SessionService:
    def __init__(self, store: SQLiteStore):
        if store is None:
            raise ValueError("SessionService requires an explicit SQLiteStore")
        self.store = store

    def create_session(self, title: str = "New Chat") -> ChatSession:
        data = self.store.create_chat_session(str(uuid.uuid4()), title)
        return ChatSession(**data)

    def load_session(self, session_id: str) -> Optional[ChatSession]:
        try:
            data = self.store.load_chat_session(session_id)
            if data is None:
                return None
            return ChatSession(**data)
        except (sqlite3.Error, ValidationError, ValueError) as e:
            logger.warning(
                f"[sessions] load failed: {safe_exc(e)} {safe_meta(session_id=session_id)}"
            )
            return None

    def save_session(self, session: ChatSession) -> None:
        raw_messages = [
            m.model_dump() if hasattr(m, "model_dump") else dict(m) for m in session.messages
        ]
        updated = self.store.sync_chat_messages(
            session.id,
            raw_messages,
            title=session.title,
        )
        if updated is not None:
            session.updated_at = updated["updated_at"]

    def sync_messages(self, session_id: str, messages: List[Any]) -> Optional[ChatSession]:
        raw_messages = [m.model_dump() if hasattr(m, "model_dump") else dict(m) for m in messages]
        auto_title = None
        for msg in raw_messages:
            if msg.get("role") == "user" and str(msg.get("content", "")).strip():
                stripped = str(msg["content"]).strip()
                auto_title = f"{stripped[:80]}..." if len(stripped) > 80 else stripped
                break
        data = self.store.sync_chat_messages(
            session_id,
            raw_messages,
            auto_title=auto_title,
        )
        return ChatSession(**data) if data is not None else None

    def commit_assistant_turn(
        self,
        session_id: str,
        *,
        user_content: str,
        assistant_content: str,
        citations: List[Dict[str, Any]],
        context_notes: List[Dict[str, Any]],
        auto_title: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self.store.commit_assistant_turn(
            session_id,
            user_content,
            assistant_content,
            citations,
            context_notes,
            auto_title=auto_title,
        )

    def mark_turn_cancelled(
        self,
        session_id: str,
        *,
        message_id: Optional[str] = None,
        partial_content: str = "",
    ) -> Optional[str]:
        return self.store.mark_turn_cancelled(
            session_id, message_id=message_id, partial_content=partial_content
        )

    def update_citation_verifications(
        self, message_id: str, verification_results: List[Dict[str, Any]]
    ) -> int:
        return self.store.update_citation_verifications(message_id, verification_results)

    def delete_session(self, session_id: str) -> bool:
        return self.store.delete_chat_session(session_id)

    def list_sessions(self) -> List[ChatSessionSummary]:
        return [ChatSessionSummary(**row) for row in self.store.list_chat_sessions()]

    def rename_session(self, session_id: str, new_title: str) -> Optional[ChatSession]:
        data = self.store.rename_chat_session(session_id, new_title)
        return ChatSession(**data) if data is not None else None

    def auto_title(self, session: ChatSession) -> str:
        for msg in session.messages:
            if msg.role == "user" and msg.content.strip():
                title = msg.content.strip()[:80]
                if len(msg.content.strip()) > 80:
                    title += "..."
                return title
        return "New Chat"
