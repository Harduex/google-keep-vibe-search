"""Synthetic SQLite/storage + numerical-search timings; no model inference or provider IO.

Bootstrap runs in an empty working directory so configuration cannot load a personal
.env. Counts include the fixture's trashed notes.
Cold load means a reopened connection/index, not an OS page-cache flush.
"""

import argparse
import copy
import json
import os
import shutil
import sys
import tempfile
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from threading import Barrier, Event

import numpy as np
from PIL import Image

import bench  # Establish isolation before importing any application module.
from tests.fixtures.notes import generate_synthetic_notes
from tests.fixtures.stubs import StubEmbedder


class SyntheticEmbedder(StubEmbedder):
    """Reuse the deterministic fixture encoder; count document reuse on reload."""

    def __init__(self):
        super().__init__()
        self.encoded = 0

    def encode(self, texts, *args, **kwargs):
        self.encoded += len(texts)
        return super().encode(texts, *args, **kwargs).astype(np.float32)

    def embed(self, texts):
        return self.encode(texts)

    def get_embedding_dimension(self):
        return 384


def write_snapshot(root: Path, count: int, *, replacement: bool = False) -> None:
    """Create invented Takeout records and one generated attachment per 30 records."""
    root.mkdir()
    templates = generate_synthetic_notes()
    for i in range(count):
        _, template = templates[i % len(templates)]
        note = copy.deepcopy(template)
        note["title"] = f"Synthetic {i} " + note["title"]
        note["createdTimestampUsec"] = 1700000000000000 + i
        note["userEditedTimestampUsec"] = 1700000000000000 + i
        if replacement and i % 10 == 0:
            note["textContent"] = f"Synthetic replacement garden {i}"
            note["userEditedTimestampUsec"] += 1000000
        if note.get("attachments"):
            image_name = f"image_{i}.jpg"
            note["attachments"][0]["filePath"] = image_name
            Image.new("RGB", (32, 32), (i % 256, i // 256 % 256, 100)).save(root / image_name)
        (root / f"note_{i:06d}.json").write_text(json.dumps(note), encoding="utf-8")


def percentile_ms(samples: list[float], percentile: int) -> float:
    return round(float(np.percentile(samples, percentile)) * 1000, 3)


def measure(count: int, queries: int) -> dict:
    from app.ingest import IngestService
    from app.search import VibeSearch
    from app.services.session_service import SessionService
    from app.store import SQLiteStore, SQLiteVectorStore

    bench.assert_cache_isolated()
    bench.assert_library_isolated()
    run_dir = Path(tempfile.mkdtemp(prefix="synthetic_", dir=bench.BENCH_LIBRARY_DIR))
    db = run_dir / "library" / "library.sqlite3"
    store = None
    tracemalloc.start()
    try:
        first, second = run_dir / "first", run_dir / "second"
        write_snapshot(first, count)
        write_snapshot(second, count, replacement=True)
        store = SQLiteStore(db, create=True)
        model = SyntheticEmbedder()

        def vectors():
            return SQLiteVectorStore(
                store,
                dim=384,
                purpose="note",
                model_id="synthetic",
                preprocessing_version="note_v1",
            )

        ingest = IngestService(store, vectors(), model)
        started = time.perf_counter()
        initial = ingest.ingest("keep", "keep-takeout", first)
        initial_seconds = time.perf_counter() - started
        started = time.perf_counter()
        replaced = ingest.ingest("keep", "keep-takeout", second)
        replacement_seconds = time.perf_counter() - started
        docs = store.query()
        entities = {f"synthetic-{i}": {doc.id} for i, doc in enumerate(docs)}
        if not store.publish_entity_index(store.corpus_generation(), entities, {}):
            raise RuntimeError("synthetic entity publication failed")
        attachment_count = len(store.list_image_attachments())
        store.close_all()
        # The source exports are unavailable for the measured reload and reads.
        shutil.rmtree(first)
        shutil.rmtree(second)
        model.encoded = 0
        started = time.perf_counter()
        store = SQLiteStore(db)
        engine = VibeSearch.from_model(model, vectors(), store)
        if not engine.build(store.query()):
            raise RuntimeError("synthetic index load failed")
        loaded_entities, _, _ = store.load_entity_index()
        cold_seconds = time.perf_counter() - started
        cold_encodes = model.encoded
        if cold_encodes != 0 or len(loaded_entities) != len(docs):
            raise RuntimeError("synthetic cold-load reuse failed")
        session_service = SessionService(store)
        session = session_service.create_session()
        barrier = Barrier(2)
        writes_done = Event()

        def search_reads():
            barrier.wait(timeout=30)
            samples = []
            while not writes_done.is_set() or len(samples) < queries:
                started = time.perf_counter()
                hits = engine.search(f"synthetic garden {len(samples) % 10}", max_results=10)
                ended = time.perf_counter()
                if not hits:
                    raise RuntimeError("synthetic search returned no results")
                samples.append((started, ended))
            return samples

        def chat_writes():
            samples = []
            try:
                barrier.wait(timeout=30)
                for _ in range(queries):
                    started = time.perf_counter()
                    session_service.commit_assistant_turn(
                        session.id,
                        user_content="Synthetic question",
                        assistant_content="Synthetic response",
                        citations=[],
                        context_notes=[],
                    )
                    samples.append((started, time.perf_counter()))
            finally:
                writes_done.set()
            return samples

        with ThreadPoolExecutor(max_workers=2) as pool:
            reads = pool.submit(search_reads)
            writes = pool.submit(chat_writes)
            search_samples, write_samples = reads.result(), writes.result()
        if len(session_service.load_session(session.id).messages) != queries * 2:
            raise RuntimeError("synthetic chat persistence failed")
        overlapping_writes = [
            end - start
            for start, end in write_samples
            if any(read_start < end and read_end > start for read_start, read_end in search_samples)
        ]
        if not overlapping_writes:
            raise RuntimeError("no concurrent search/write samples observed")
        search_durations = [end - start for start, end in search_samples]
        _, peak = tracemalloc.get_traced_memory()
        return {
            "input_records": count,
            "documents": len(docs),
            "vector_dimension": 384,
            "attachments": attachment_count,
            "entity_mentions": len(entities),
            "initial_added": len(initial.added),
            "replacement_updated": len(replaced.updated),
            "cold_load_ms": round(cold_seconds * 1000, 3),
            "cold_load_encodes": cold_encodes,
            "peak_tracemalloc_bytes": peak,
            "initial_docs_per_second": round(len(docs) / initial_seconds, 3),
            "replacement_docs_per_second": round(len(docs) / replacement_seconds, 3),
            "search_p50_ms": percentile_ms(search_durations, 50),
            "search_p95_ms": percentile_ms(search_durations, 95),
            "chat_write_p50_ms": percentile_ms(overlapping_writes, 50),
            "chat_write_p95_ms": percentile_ms(overlapping_writes, 95),
            "overlapping_chat_writes": len(overlapping_writes),
            "search_reads": len(search_samples),
            "queries": queries,
        }
    finally:
        tracemalloc.stop()
        if store is not None:
            store.close_all()
        # Only this invocation's generated synthetic library/export tree is removed.
        shutil.rmtree(run_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", nargs="+", type=int, default=[300, 3000])
    parser.add_argument("--queries", type=int, default=30)
    args = parser.parse_args()
    if any(count < 1 for count in args.counts) or args.queries < 1:
        parser.error("counts and queries must be positive")
    previous_cwd = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="bootstrap_", dir=bench.RUN_DIR) as bootstrap:
        try:
            os.chdir(bootstrap)
            bench.assert_cache_isolated()
            bench.assert_library_isolated()
            from app.core.config import settings

            settings.enable_image_search = False
            # Keep stdout machine-readable while preserving structural progress.
            with redirect_stdout(sys.stderr):
                measurements = [measure(count, args.queries) for count in args.counts]
            report = {
                "synthetic": True,
                "model_inference": False,
                "cold_load": "reopened connection and numerical index; OS cache not flushed",
                "memory": "tracemalloc peak per workload; excludes native allocations and baseline imports",
                "replacement": "full replacement scan; every tenth record edited",
                "measurements": measurements,
            }
        finally:
            os.chdir(previous_cwd)
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
