"""Content-hash embedding cache for note tagging, backed by SQLiteVectorStore.

No note text is held here — only dense float32 BLOB vectors in ``library.sqlite3``
and the SHA-256 input digests that name them under ``purpose="tagging"``.
"""

from __future__ import annotations

import gc
import hashlib
import logging
import threading
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import torch
from sentence_transformers import SentenceTransformer

from app.core.config import settings
from app.store.sqlite import SQLiteStore
from app.store.vector_repo import SQLiteVectorStore

log = logging.getLogger(__name__)

_EMBED_DIM: Optional[int] = None
_store: Optional[SQLiteVectorStore] = None
_store_db_path: Optional[str] = None
_store_model_id: Optional[str] = None
_store_lock = threading.Lock()


def _resolve_dim(model_name: Optional[str] = None) -> int:
    global _EMBED_DIM
    if _EMBED_DIM is not None:
        return _EMBED_DIM
    target = model_name or settings.embedding_model
    if target == "paraphrase-multilingual-MiniLM-L12-v2" or "minilm" in target.lower():
        _EMBED_DIM = 384
    else:
        device = "cuda" if torch.cuda.is_available() else "cpu"
        probe = SentenceTransformer(target).to(device)
        _EMBED_DIM = int(probe.encode(["dim"], show_progress_bar=False).shape[1])
        del probe
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    return _EMBED_DIM


def _get_store(
    model_name: Optional[str] = None,
    sqlite_store: Optional[SQLiteStore] = None,
) -> SQLiteVectorStore:
    """Resolve the SQLiteVectorStore for tagging embeddings."""
    global _store, _store_db_path, _store_model_id
    target_model = model_name or settings.embedding_model
    dim = _resolve_dim(target_model)

    if sqlite_store is not None:
        return SQLiteVectorStore(
            sqlite_store,
            purpose="tagging",
            model_id=target_model,
            preprocessing_version="tagging_v1",
            dimension=dim,
            owns_store=False,
        )

    lib_path = str(Path(settings.resolved_library_path).resolve())
    with _store_lock:
        if _store is not None and _store_db_path == "__injected__":
            return _store
        if (
            _store is not None
            and _store_db_path == lib_path
            and _store_model_id == target_model
            and not _store.store._closed
        ):
            return _store
        if _store is not None:
            _store.close()
        db_store = SQLiteStore(lib_path, create=True)
        _store = SQLiteVectorStore(
            db_store,
            purpose="tagging",
            model_id=target_model,
            preprocessing_version="tagging_v1",
            dimension=dim,
            owns_store=True,
        )
        _store_db_path = lib_path
        _store_model_id = target_model
        return _store


def _set_store_for_test(store: Optional[SQLiteVectorStore]) -> None:
    """Test hook: swap or clear the singleton SQLiteVectorStore."""
    global _store, _EMBED_DIM, _store_db_path, _store_model_id
    with _store_lock:
        if _store is not None and _store is not store:
            _store.close()
        _store = store
        _EMBED_DIM = None
        _store_db_path = "__injected__" if store is not None else None
        _store_model_id = None


def _get_text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_tag_embeddings_cache(
    sqlite_store: Optional[SQLiteStore] = None,
) -> Dict[str, List[float]]:
    """Return ``{digest: vector}`` for every stored tagging vector."""
    store = _get_store(sqlite_store=sqlite_store)
    digests = store.all_digests()
    vectors = store.get(digests)
    return {h: vec.tolist() for h, vec in vectors.items()}


def save_tag_embeddings_cache(
    cache: Dict[str, List[float]],
    sqlite_store: Optional[SQLiteStore] = None,
) -> None:
    """Bulk-write ``{digest: vector}`` into the SQLite tagging profile."""
    if not cache:
        return
    store = _get_store(sqlite_store=sqlite_store)
    store.upsert({h: np.asarray(v, dtype=np.float32) for h, v in cache.items()})


def embed_notes(
    cleaned_texts: List[str],
    model_name: Optional[str] = None,
    *,
    sqlite_store: Optional[SQLiteStore] = None,
) -> np.ndarray:
    """Compute or load cached normalized embeddings for cleaned note texts."""
    if not cleaned_texts:
        dim = _resolve_dim(model_name)
        return np.empty((0, dim), dtype=np.float32)

    store = _get_store(model_name, sqlite_store=sqlite_store)
    keys = [_get_text_hash(text) for text in cleaned_texts]

    cached = store.get(keys)
    missing_indices = [i for i, key in enumerate(keys) if key not in cached]

    if missing_indices:
        missing_texts = [cleaned_texts[i][:2000] for i in missing_indices]
        print(f"Embedding {len(missing_texts)} missing note texts...")
        target_model = model_name or settings.embedding_model
        device = "cuda" if torch.cuda.is_available() else "cpu"
        model = SentenceTransformer(target_model).to(device)

        encoded = model.encode(
            missing_texts,
            batch_size=64,
            normalize_embeddings=True,
            show_progress_bar=False,
        )

        upsert_payload = {
            keys[missing_indices[i]]: np.asarray(encoded[i], dtype=np.float32)
            for i in range(len(missing_indices))
        }
        store.upsert(upsert_payload)
        cached.update(store.get([keys[i] for i in missing_indices]))

        del model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    else:
        print("0 to embed")

    return np.array([cached[key] for key in keys], dtype=np.float32)
