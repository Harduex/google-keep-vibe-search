import os
import sys
import time
import warnings
from typing import List, Set, Tuple

# Privacy/Safety check
if os.environ.get("GOOGLE_KEEP_PATH") != ".":
    print("ERROR: GOOGLE_KEEP_PATH must be set to '.' to prevent touching real data.")
    sys.exit(1)

# Disable image search for eval to keep it fast and deterministic
os.environ["ENABLE_IMAGE_SEARCH"] = "false"
warnings.filterwarnings("ignore")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Import bench BEFORE any app.* module. bench/__init__.py pins CACHE_DIR to an
# isolated per-run dir at import time and refuses to load if app.core.config has
# already been imported (which would have bound `settings` to the real cache/).
# Importing app.* first would set that guard off and, worse, leave `settings`
# pointing at the real cache. This script is a parity checkpoint for changes to
# the retrieval stack, so the ordering is load-bearing.
from sentence_transformers import SentenceTransformer

import bench  # noqa: F401  — imported for its import-time side effect
from app.domain import Document, content_hash
from app.search import VibeSearch, _model_dim
from app.services.chunking_service import ChunkingService
from app.services.entity_service import EntityService
from app.services.reranker_service import RerankerService
from app.store import SQLiteStore, SQLiteVectorStore
from bench.ablation import build_rankers
from bench.metrics import mrr, recall_at_k
from tests.fixtures.notes import generate_synthetic_notes

GOLDEN_QUERIES: List[Tuple[str, Set[str]]] = [
    # Checklists
    ("Item 1", {"note_01.json", "note_02.json", "note_03.json", "note_04.json", "note_05.json"}),
    ("Checklist 3", {"note_03.json"}),
    # Labels
    ("Label6", {"note_06.json"}),
    ("Label7", {"note_07.json"}),
    # Bulgarian
    ("тестов бележник", {"note_09.json"}),
    ("сирене", {"note_10.json"}),
    ("мляко", {"note_10.json"}),
    ("Среща с екипа", {"note_11.json"}),
    ("сметката за ток", {"note_12.json"}),
    ("Резервация ресторант", {"note_13.json"}),
    ("Проектът петък", {"note_14.json"}),
    # Mixed
    ("български text", {"note_15.json"}),
    ("mixed with English", {"note_15.json"}),
    # Chunking
    ("long text to test chunking", {"note_16.json"}),
    # Duplicates / similar
    ("quick brown fox", {"note_17.json", "note_18.json"}),
    ("lazy dog project update", {"note_17.json", "note_18.json"}),
    # Entities
    ("Tim Cook Apple", {"note_19.json"}),
    ("California", {"note_19.json"}),
    ("Eiffel Tower Paris", {"note_20.json"}),
    ("France", {"note_20.json"}),
    # System fields
    ("archived", {"note_21.json"}),
    ("pinned", {"note_22.json"}),
    ("picture", {"note_25.json"}),
    # Standard notes
    ("Standard Note 26", {"note_26.json"}),
    ("regular content 27", {"note_27.json"}),
    ("Standard Note 28", {"note_28.json"}),
    ("regular content 29", {"note_29.json"}),
    ("Standard Note 30", {"note_30.json"}),
    ("regular content 30", {"note_30.json"}),
    ("Checklist 5", {"note_05.json"}),
]


def format_note_for_search(fid: str, n_dict: dict) -> dict:
    note = n_dict.copy()
    note["id"] = fid
    # Ensure text exists
    note["text"] = note.get("title", "") + " " + note.get("textContent", "")
    if "listContent" in note:
        for item in note["listContent"]:
            note["text"] += " " + item.get("text", "")
    return note


def _note_to_document(note: dict) -> Document:
    """Convert a fixture note dict to a content-addressed Document.

    Parity with the deleted legacy constructor: it embedded
    ``clean_note(f"{title} {note.get('content', '')}")``, and these fixture
    notes carry no ``content`` key (only ``title``/``textContent``/
    ``listContent``), so the embedded text was just the cleaned title. Building
    the Document with ``title`` and an empty ``body`` reproduces that exactly —
    ``_doc_to_note_dict`` runs the same ``clean_note(f"{title} {body}")``.
    """
    title = note.get("title", "")
    return Document(
        external_id=note["id"],
        title=title,
        body="",
        id=note["id"],
        source_key="eval",
        content_hash=content_hash(title, ""),
    )


def main():
    t0 = time.time()

    # 1. Prepare corpus
    raw_notes = generate_synthetic_notes()
    # Filter out trashed.
    notes = [format_note_for_search(fid, n) for fid, n in raw_notes if not n.get("isTrashed")]
    documents = [_note_to_document(n) for n in notes]

    print(f"Loaded {len(notes)} fixture notes.")

    # 2. Init components. CACHE_DIR was pinned by ``bench/__init__`` at import
    # time to a per-run isolated dir, so ``settings`` already resolves there —
    # setting it again here would be too late (settings is constructed on first
    # app import). Route every index at the same isolated cache via settings.
    os.environ["EMBEDDING_MODEL"] = "all-MiniLM-L6-v2"
    from app.core.config import settings

    # Build the engine via the store-backed path (from_model + build) against an
    # isolated VectorStore, replacing the deleted legacy constructor. The
    # VectorStore lives under the bench-isolated cache dir, never the real one.
    model = SentenceTransformer(settings.embedding_model)
    store = SQLiteStore(settings.resolved_library_path, create=True)
    try:
        vectors = SQLiteVectorStore(
            store,
            purpose="note",
            model_id=settings.embedding_model,
            preprocessing_version="note_v1",
            dimension=_model_dim(model),
        )
        engine = VibeSearch.from_model(model, vector_store=vectors, sqlite_store=store)
        engine.build(documents)
        entity_service = EntityService(documents=documents, sqlite_store=store)
        chunk_service = ChunkingService(engine.model)
        chunk_service.build(documents, sqlite_store=store)
        reranker = RerankerService("cross-encoder/ms-marco-MiniLM-L6-v2")

        print("Evaluating signals...")

        results = {}

        def evaluate(name: str, get_ranked_list):
            r1, r5, r10, m = 0.0, 0.0, 0.0, 0.0
            n_q = len(GOLDEN_QUERIES)
            for q, expected in GOLDEN_QUERIES:
                ranked_ids = get_ranked_list(q)
                r1 += recall_at_k(expected, ranked_ids, 1)
                r5 += recall_at_k(expected, ranked_ids, 5)
                r10 += recall_at_k(expected, ranked_ids, 10)
                m += mrr(expected, ranked_ids)
            r1 /= n_q
            r5 /= n_q
            r10 /= n_q
            m /= n_q
            results[name] = (r1, r5, r10, m)

        # The ablation ladder itself lives in bench/ablation.py, so tier 1 (this script, fixture
        # corpus + stubs) and tier 2 (bench/run_retrieval.py, real corpus) cannot drift into
        # measuring different pipelines.
        rankers = build_rankers(engine, entity_service, chunk_service, reranker)
        for name, ranker in rankers.items():
            evaluate(name, ranker)
    finally:
        store.close_all()

    t1 = time.time()

    print("\n--- Retrieval Evaluation Results ---")
    print(f"{'Signal Combination':<20} | {'R@1':<5} | {'R@5':<5} | {'R@10':<5} | {'MRR':<5}")
    print("-" * 50)
    for name, (r1, r5, r10, m) in results.items():
        print(f"{name:<20} | {r1:.3f} | {r5:.3f} | {r10:.3f} | {m:.3f}")

    print("\n--- Signal Impact Analysis ---")
    base_mrr = results["dense_only"][3]
    for name, (r1, r5, r10, m) in results.items():
        if name == "dense_only":
            continue
        diff = m - base_mrr
        verdict = "improves" if diff > 0.001 else "degrades" if diff < -0.001 else "neutral"
        print(f"{name}: {verdict} MRR by {abs(diff):.3f}")

    print(f"\nEval completed in {t1 - t0:.2f}s")
    assert t1 - t0 < 60, "Eval took more than 60 seconds!"


if __name__ == "__main__":
    main()
