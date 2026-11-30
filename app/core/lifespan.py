"""Application lifespan, immediate library open, single background check, and reload (RM-12)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from fastapi import FastAPI
from sentence_transformers import SentenceTransformer

from app.core.config import settings
from app.core.import_progress import report_import_progress
from app.core.library_activity import LibraryActivity
from app.core.redact import safe_exc
from app.ingest import IngestService
from app.search import VibeSearch, _model_dim
from app.services.categorization_service import CategorizationService
from app.services.chat_service import ChatService
from app.services.chunking_service import ChunkingService
from app.services.context_builder import ContextBuilder
from app.services.conversation_manager import ConversationManager
from app.services.entity_service import EntityService
from app.services.grounding_service import GroundingService
from app.services.llm_client import LLMClient, is_local_provider
from app.services.note_service import NoteService
from app.services.preferences_service import PreferencesService
from app.services.query_service import QueryService
from app.services.reranker_service import RerankerService
from app.services.retrieval_orchestrator import RetrievalOrchestrator
from app.services.search_service import SearchService
from app.services.session_service import SessionService
from app.services.streaming_protocol import StreamingProtocol
from app.services.verification_service import VerificationService
from app.store import SQLiteStore, SQLiteVectorStore

log = logging.getLogger(__name__)


def _step(label: str, start: float) -> float:
    elapsed = time.time() - start
    print(f"  [{elapsed:5.1f}s] OK: {label}")
    return time.time()


class _Lazy:
    """Placeholder that builds the wrapped service on first *use*, then caches it."""

    def __init__(self, factory: Callable[[], Any], label: str, counts: Counter):
        self._factory = factory
        self._label = label
        self._counts = counts
        self._instance: Any = None

    @property
    def loaded(self) -> bool:
        return self._instance is not None

    def reset(self) -> None:
        self._instance = None

    def resolve(self) -> Any:
        if self._instance is None:
            start = time.time()
            self._instance = self._factory()
            self._counts[self._label] += 1
            print(f"  [{time.time() - start:5.1f}s] OK (first use): {self._label}")
        return self._instance

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.resolve(), name)

    def __bool__(self) -> bool:
        return True


class LazyModels:
    """Heavy models deferred off boot until reranking or `/api/chat`."""

    def __init__(self, chunking_factory: Callable[[], Any]):
        self.construction_counts: Counter = Counter()
        self._lazies: Dict[str, _Lazy] = {
            "reranker": _Lazy(lambda: RerankerService(), "reranker", self.construction_counts),
            "verification": _Lazy(
                lambda: VerificationService(), "verification", self.construction_counts
            ),
            "grounding": _Lazy(
                lambda: GroundingService(nli_model=self.verification.nli_model),
                "grounding",
                self.construction_counts,
            ),
            "chunking": _Lazy(chunking_factory, "chunking", self.construction_counts),
        }

    def ref(self, name: str) -> _Lazy:
        return self._lazies[name]

    def reset_chunking(self) -> None:
        self._lazies["chunking"].reset()

    @property
    def reranker(self) -> Any:
        return self._lazies["reranker"].resolve()

    @property
    def verification(self) -> Any:
        return self._lazies["verification"].resolve()

    @property
    def grounding(self) -> Any:
        return self._lazies["grounding"].resolve()

    @property
    def chunking(self) -> Any:
        return self._lazies["chunking"].resolve()

    @property
    def loaded(self) -> Dict[str, bool]:
        return {name: lazy.loaded for name, lazy in self._lazies.items()}


def _extract_type_prefixes(note_tags: Dict[str, list[str]]) -> list[str]:
    prefixes: list[str] = []
    for tag_list in note_tags.values():
        for tag in tag_list:
            if tag.startswith("type:"):
                prefix = tag[5:]
                if prefix not in prefixes:
                    prefixes.append(prefix)
    return prefixes


def _bind_library_services(app: FastAPI, store: SQLiteStore, embedder: Any) -> None:
    """Build or rebuild app-scoped services bound to ``store``."""
    t0 = time.time()
    vectors = SQLiteVectorStore(
        store,
        purpose="note",
        model_id=settings.embedding_model,
        preprocessing_version="note_v1",
        dimension=_model_dim(embedder),
    )

    note_service = NoteService(store=store)
    note_service.load_notes(
        force_refresh=False,
        vector_store=vectors,
        embedder=embedder,
        allow_ingest=False,
    )
    note_service.load_tags()
    note_service.seed_tags_from_labels()
    t = _step(f"Notes loaded ({len(note_service.notes)} notes)", t0)

    type_prefixes = _extract_type_prefixes(note_service.note_tags)
    search_engine = VibeSearch.from_model(
        embedder, vector_store=vectors, sqlite_store=store, type_prefixes=type_prefixes
    )
    source_key = getattr(settings, "default_source_key", "keep")
    documents = store.get_many(store.list_ids(source_key))
    search_engine.build(documents)

    search_service = SearchService(search_engine, note_service=note_service)
    t = _step("Search engine ready", t)

    def _build_chunking_service():
        current_engine = search_service.engine
        service = ChunkingService(current_engine.model)
        chunk_vectors = SQLiteVectorStore(
            store,
            purpose="chunk",
            model_id=settings.embedding_model,
            preprocessing_version=f"chunk_{ChunkingService.CHUNKING_VERSION}",
            dimension=_model_dim(current_engine.model),
        )
        live_docs = store.get_many(store.list_ids(source_key))
        service.build(live_docs, vector_store=chunk_vectors, sqlite_store=store)
        return service

    models = LazyModels(chunking_factory=_build_chunking_service)
    reranker = models.ref("reranker")
    search_engine.reranker = reranker
    t = _step("Heavy models deferred to first use", t)

    entity_service = EntityService(documents=documents, sqlite_store=store)
    search_engine.entity_service = entity_service
    t = _step("Entity service ready", t)

    local_mode = is_local_provider(settings.llm_provider, settings.resolved_api_base_url)
    llm = LLMClient(
        model=settings.resolved_litellm_model,
        api_base=settings.resolved_api_base_url,
        api_key=settings.llm_api_key or None,
        temperature=settings.llm_temperature,
        max_tokens=settings.llm_max_tokens,
        local_mode=local_mode,
    )
    query_service = QueryService(llm)
    protocol = StreamingProtocol()
    conversation_mgr = ConversationManager(
        llm=llm,
        max_recent_messages=settings.chat_max_recent_messages,
        summarization_threshold=settings.chat_summarization_threshold,
    )
    context_builder = ContextBuilder()
    retrieval = RetrievalOrchestrator(
        search_service=search_service,
        chunking_service=models.ref("chunking"),
        reranker=reranker,
        entity_service=entity_service,
        query_service=query_service,
        max_context_notes=settings.chat_context_notes,
    )

    session_service = SessionService(store=store)
    preferences_service = PreferencesService(store=store)
    chat_service = ChatService(
        retrieval=retrieval,
        context_builder=context_builder,
        conversation_mgr=conversation_mgr,
        protocol=protocol,
        verification_service=models.ref("verification"),
        grounding_service=models.ref("grounding"),
        llm=llm,
        session_service=session_service,
        store=store,
    )
    _step(f"Chat service ready (model: {settings.resolved_litellm_model})", t)

    categorization_service = CategorizationService(search_service, note_service, llm, store=store)

    app.state.store = store
    app.state.vectors = vectors
    app.state.embedder = embedder
    app.state.models = models
    app.state.entity_service = entity_service
    app.state.note_service = note_service
    app.state.search_service = search_service
    app.state.chat_service = chat_service
    app.state.session_service = session_service
    app.state.preferences_service = preferences_service
    app.state.categorization_service = categorization_service
    app.state.ready = True


def reload_live_library_indexes(app: FastAPI) -> None:
    """Refresh in-memory note/search/entity/projection state after a committed import."""
    store: SQLiteStore = app.state.store
    note_service: NoteService = app.state.note_service
    search_service: SearchService = app.state.search_service
    previous_engine: VibeSearch = search_service.engine

    note_service.load_notes(force_refresh=False, allow_ingest=False)
    note_service.load_tags()
    note_service.seed_tags_from_labels()

    search_engine = VibeSearch.from_model(
        previous_engine.model,
        vector_store=previous_engine.vector_store,
        sqlite_store=store,
        type_prefixes=_extract_type_prefixes(note_service.note_tags),
    )
    search_engine.reranker = previous_engine.reranker
    source_key = getattr(settings, "default_source_key", "keep")
    generation = store.corpus_generation()
    documents = store.get_many(store.list_ids(source_key))
    if not search_engine.build(documents, expected_generation=generation):
        raise RuntimeError("Library changed while rebuilding search indexes")

    entity_service = EntityService(
        documents=documents, sqlite_store=store, expected_generation=generation
    )
    if store.corpus_generation() != generation:
        raise RuntimeError("Library changed while rebuilding search indexes")
    app.state.entity_service = entity_service
    search_engine.entity_service = entity_service
    app.state.chat_service.retrieval.entity_service = entity_service
    search_service.engine = search_engine

    if hasattr(app.state, "models") and hasattr(app.state.models, "reset_chunking"):
        app.state.models.reset_chunking()

    try:
        from app.routes.embeddings import get_cached_projection

        get_cached_projection.cache_clear()
    except Exception:
        pass


@contextmanager
def publish_library_changes(app: FastAPI):
    """Refresh committed changes before a storage worker releases its caller."""
    generation = app.state.store.corpus_generation()
    try:
        yield
    finally:
        if (
            app.state.store.corpus_generation() != generation
            and hasattr(app.state, "note_service")
            and hasattr(app.state, "search_service")
        ):
            reload_live_library_indexes(app)


def stop_library_activity(app: FastAPI) -> None:
    """Close all SQLite connections held by ``app.state.store`` before offline swap."""
    store = getattr(app.state, "store", None)
    if store is not None:
        store.close_all()


def reopen_library_state(app: FastAPI) -> None:
    """Open the active library DB after restore and rebuild live app-state services."""
    new_store = SQLiteStore(settings.resolved_library_path, create=False)
    try:
        _bind_library_services(app, new_store, app.state.embedder)
        try:
            from app.routes.embeddings import get_cached_projection

            get_cached_projection.cache_clear()
        except Exception:
            pass
    except BaseException:
        new_store.close_all()
        raise


async def run_library_worker(call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Finish a storage worker before cancellation releases its caller's protection."""
    worker = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            error = worker.exception()
            if error is not None:
                log.warning("cancelled library worker failed: exc=%s", safe_exc(error))
        raise


async def cancel_background_check(app: FastAPI) -> None:
    task: Optional[asyncio.Task] = getattr(app.state, "_bg_check_task", None)
    if task is not None and not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            raise
        except Exception:
            pass
    app.state._bg_check_task = None


async def _run_startup_check(app: FastAPI, check_path: str, source_key: str) -> None:
    try:
        lock: asyncio.Lock = app.state._library_lock
        async with lock:
            app.state.library_status["background_check"] = "running"

            def _do_ingest():
                pipeline = IngestService(
                    app.state.store,
                    app.state.vectors,
                    app.state.embedder,
                )
                return pipeline.ingest(
                    source_key=source_key,
                    importer_key="keep-takeout",
                    path=check_path,
                    skip_unchanged=True,
                )

            change_set = await run_library_worker(_do_ingest)
            if (
                change_set.added
                or change_set.updated
                or change_set.removed
                or change_set.metadata_updated
                or change_set.attachments_updated
                or change_set.restored
            ):
                report_import_progress("refresh-indexes")
                reload_live_library_indexes(app)

            app.state.library_status["background_check"] = "completed"
            app.state.library_status["last_error"] = None
            report_import_progress("sync-complete")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        app.state.library_status["background_check"] = "failed"
        app.state.library_status["last_error"] = safe_exc(exc)
        log.warning("startup background check failed: exc=%s", safe_exc(exc))
        report_import_progress("failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    t0 = time.time()
    print("Starting up...")
    app.state.ready = False

    print("Opening library database...", flush=True)
    store = SQLiteStore(settings.resolved_library_path, create=True)
    print("Library database ready. Loading embedding model...", flush=True)
    embedder = SentenceTransformer(settings.embedding_model)
    try:
        import torch

        if torch.cuda.is_available():
            embedder = embedder.to("cuda")
    except Exception:
        pass

    _bind_library_services(app, store, embedder)

    if settings.enable_image_search:
        print("  Image search: enabled")
    else:
        print("  Image search: disabled")

    source_key = getattr(settings, "default_source_key", "keep")
    check_path = settings.google_keep_path.strip()

    app.state._library_lock = asyncio.Lock()
    app.state.library_activity = LibraryActivity()
    app.state._bg_check_task = None
    app.state.library_status = {
        "background_check": "idle",
        "checks_scheduled": 0,
        "last_error": None,
    }

    if check_path:
        if Path(check_path).is_dir():
            app.state.library_status["background_check"] = "running"
            app.state.library_status["checks_scheduled"] = 1
            app.state._bg_check_task = asyncio.create_task(
                _run_startup_check(app, check_path, source_key)
            )
        else:
            app.state.library_status["background_check"] = "unavailable"
            report_import_progress("skipped-unavailable-source")
            log.info("startup check skipped: configured Keep folder unavailable")
    else:
        report_import_progress("skipped-unconfigured-source")

    total = time.time() - t0
    print(f"Startup complete in {total:.1f}s")

    try:
        yield
    finally:
        try:
            await cancel_background_check(app)
            cat_svc = getattr(app.state, "categorization_service", None)
            if cat_svc is not None:
                await cat_svc.close()
        finally:
            stop_library_activity(app)
