"""Compatibility adapter exposing the ``VectorStore`` surface over SQLite.

Legacy ``.npy`` memmap matrices and ``.meta.json`` sidecars are removed in RM-12
Task 003. Callers that pass an external :class:`SQLiteStore` share that library;
callers that pass a filesystem path open a disposable/scoped SQLite database at
``<path>.sqlite3`` (never writing ``.npy`` or ``.meta.json``).
"""

from __future__ import annotations

from pathlib import Path

from .constants import VECTOR_INITIAL_CAPACITY
from .sqlite import SQLiteStore
from .vector_repo import SQLiteVectorStore


def _resolve_compat_db_path(base_path: str | Path) -> Path:
    path = Path(str(base_path))
    if path.exists() and path.is_dir():
        return path / "library.sqlite3"
    if path.suffix in (".sqlite", ".sqlite3", ".db"):
        return path
    return path.with_suffix(".sqlite3")


class VectorStore(SQLiteVectorStore):
    """Backward-compatible vector store backed exclusively by SQLite BLOBs."""

    def __init__(
        self,
        base_path: str | Path | SQLiteStore,
        dim: int,
        capacity: int = VECTOR_INITIAL_CAPACITY,
        *,
        purpose: str = "note",
        model_id: str = "compat",
        model_revision: str = "",
        preprocessing_version: str = "v1",
    ):
        del capacity  # SQLite stores vectors dynamically without preallocated slabs.
        if isinstance(base_path, SQLiteStore):
            store = base_path
            owns_store = False
        else:
            db_path = _resolve_compat_db_path(base_path)
            store = SQLiteStore(db_path, create=True)
            owns_store = True

        super().__init__(
            store,
            purpose=purpose,
            model_id=model_id,
            model_revision=model_revision,
            preprocessing_version=preprocessing_version,
            dimension=int(dim),
            owns_store=owns_store,
        )

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
