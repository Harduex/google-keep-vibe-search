from typing import Any, Dict, List, Optional

from pydantic import BaseModel


class CitationRecord(BaseModel):
    note_number: int
    display_ordinal: int = 0
    note_id: str
    doc_id: str = ""
    note_title: str = ""
    cited_content_hash: str = ""
    chunk_locator: Optional[str] = None
    source_status: str = "current"
    verification: Optional[Dict[str, Any]] = None


class ChatMessage(BaseModel):
    id: Optional[str] = None
    role: str
    content: str
    status: str = "complete"
    citations: List[CitationRecord] = []


class ChatRequest(BaseModel):
    messages: List[ChatMessage]
    stream: bool = False
    useNotesContext: bool = True
    tags: Optional[List[str]] = None
    date_range: Optional[Dict[str, str]] = None
    session_id: Optional[str] = None


class ChatResponse(BaseModel):
    response: str
    notes: List[Dict[str, Any]]


class ChatSessionSummary(BaseModel):
    id: str
    title: str
    message_count: int
    updated_at: str


class ChatSession(BaseModel):
    id: str
    title: str
    messages: List[ChatMessage]
    relevant_note_ids: List[str] = []
    context_notes: List[Dict[str, Any]] = []
    created_at: str
    updated_at: str
