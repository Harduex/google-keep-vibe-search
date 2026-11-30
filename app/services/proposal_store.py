"""SQLite persistence helpers for generated-but-not-yet-applied tag proposals (RM-12 D3)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.store.sqlite import SQLiteStore


def save_pending_proposals(
    store: SQLiteStore,
    proposals: List[Dict[str, Any]],
    granularity: Optional[str],
    *,
    corpus_generation: Optional[int] = None,
) -> None:
    """Persist a freshly generated proposal set in SQLite, preserving staged actions."""
    if store is None or not proposals:
        return
    store.save_pending_proposals(proposals, granularity, corpus_generation=corpus_generation)
    print(f"[proposals] saved {len(proposals)} pending proposals")


def load_pending_proposals(store: SQLiteStore) -> Optional[Dict[str, Any]]:
    """Return the persisted proposal set from SQLite, or None when empty."""
    if store is None:
        return None
    return store.load_pending_proposals()


def save_pending_actions(store: SQLiteStore, actions: Dict[str, str]) -> None:
    """Persist the client's staged tag decisions in SQLite."""
    if store is None or not isinstance(actions, dict):
        return
    try:
        store.save_pending_actions(actions)
    except Exception as e:
        print(f"[proposals] could not persist staged actions: {type(e).__name__}")


def load_pending_actions(store: Optional[SQLiteStore]) -> Dict[str, str]:
    """Return the staged actions map (tag name -> action), empty when nothing is staged."""
    if store is None:
        return {}
    return store.load_pending_actions()


def clear_pending_proposals(store: Optional[SQLiteStore]) -> None:
    """Drop the active pending proposals set once applied or discarded."""
    if store is None:
        return
    try:
        store.clear_pending_proposals()
    except Exception as e:
        print(f"[proposals] could not clear pending proposals: {type(e).__name__}")
