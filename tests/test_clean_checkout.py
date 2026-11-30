"""Exercise shipped entry points and offline storage using invented data only."""

import builtins
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import pytest
from PIL import Image

from app.core.config import settings
from app.ingest import IngestService
from app.search import VibeSearch
from app.services.note_service import NoteService
from app.services.preferences_service import PreferencesService
from app.services.session_service import SessionService
from app.store import SQLiteStore, SQLiteVectorStore
from tests.conftest import REAL_CACHE_DIR, REAL_LIBRARY_DIR
from tests.fixtures.stubs import StubEmbedder

ROOT = Path(__file__).resolve().parents[1]


def test_tracked_checkout_starts_without_local_helpers(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    paths = subprocess.check_output(
        ["git", "ls-files", "app", "tests", "scripts", "bench", "Makefile", "pyproject.toml"],
        cwd=ROOT,
        text=True,
    ).splitlines()
    # The index is the prospective clean checkout, including staged task additions.
    for name in paths:
        path = Path(name)
        assert path.suffix not in {".log", ".sqlite3", ".db", ".npz", ".bak"}
        assert "tests/fixtures/keep/" not in name
        dest = checkout / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(subprocess.check_output(["git", "show", f":{name}"], cwd=ROOT))
    assert not (checkout / "tests/fixtures/keep").exists()
    assert not (checkout / "scripts/dev_backend.py").exists()
    env = dict(os.environ)
    env.update(
        GOOGLE_KEEP_PATH=".",
        CACHE_DIR=str(checkout / "cache"),
        LIBRARY_DIR=str(tmp_path / "library"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(checkout),
    )
    env.pop("LIBRARY_PATH", None)
    for name in ("Makefile", "scripts/dev.ps1", "scripts/dev.sh"):
        launcher = (checkout / name).read_text(encoding="utf-8")
        targets = re.findall(r'\buvicorn[\s",]+([A-Za-z_]\w*(?:\.\w+)*:\w+)', launcher)
        assert targets, f"no supported backend entry point in {name}"
        for target in set(targets):
            module, attribute = target.split(":")
            code = (
                "import importlib; "
                f"entry = getattr(importlib.import_module({module!r}), {attribute!r}); "
                "assert callable(entry)"
            )
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=checkout,
                env=env,
                capture_output=True,
                timeout=120,
            )
            assert result.returncode == 0, f"backend entry point failed for {name}"
    for command in ("init", "status", "downgrade", "upgrade"):
        args = [sys.executable, "-m", "app.store.migrate", command]
        if command == "downgrade":
            args += ["--to", "0"]
        result = subprocess.run(args, cwd=checkout, env=env, capture_output=True, timeout=60)
        assert result.returncode == 0, f"migration {command} failed"
        assert json.loads(result.stdout)["ok"]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=no",
            "-p",
            "no:cacheprovider",
            "tests/test_cache_safety.py::TestCacheIsolation::test_every_test_gets_an_isolated_cache_dir",
            "tests/test_cache_safety.py::TestCacheIsolation::test_sqlite_store_open_aimed_at_real_library_or_cache_is_refused",
        ],
        cwd=checkout,
        env=env,
        capture_output=True,
        timeout=120,
    )
    assert result.returncode == 0, "clean-checkout isolation tests failed"


def test_offline_lifecycle_writes_only_to_selected_library(tmp_path, monkeypatch):
    export = tmp_path / "export"
    export.mkdir()
    (export / "invented.json").write_text(
        json.dumps(
            {
                "title": "Invented garden",
                "textContent": "Synthetic garden plan",
                "createdTimestampUsec": 1700000000000001,
                "userEditedTimestampUsec": 1700000000000002,
                "attachments": [{"filePath": "invented.png", "mimetype": "image/png"}],
            }
        ),
        encoding="utf-8",
    )
    Image.new("RGB", (2, 2), "blue").save(export / "invented.png")
    library = tmp_path / "library"
    monkeypatch.setattr(settings, "enable_image_search", False)
    model = StubEmbedder()
    model.embed = model.encode
    source_offline = False
    monkeypatch.setattr(settings, "google_keep_path", str(export))
    monkeypatch.setattr(settings, "cache_dir", str(tmp_path / "forbidden-cache"))

    descriptors = {}

    def checked(path, *, write=False, dir_fd=None):
        if isinstance(path, int):
            return
        target = Path(path)
        if dir_fd is not None and not target.is_absolute():
            assert dir_fd in descriptors, "unknown directory descriptor"
            target = descriptors[dir_fd] / target
        target = target.resolve()
        if write:
            assert target == library or library in target.parents, "stray filesystem write"
        if source_offline:
            assert target != export and export not in target.parents, "offline source access"
        assert "forbidden-cache" not in target.parts, "legacy cache access"
        for forbidden in (REAL_CACHE_DIR, REAL_LIBRARY_DIR, ROOT / "cache"):
            assert (
                target != forbidden and forbidden not in target.parents
            ), "real private storage access"
        assert target.name != ".env" and target.suffix != ".log", "private diagnostics access"
        return target

    original_open, original_io_open = builtins.open, io.open
    original_os_open, original_connect = os.open, sqlite3.connect
    original_rename = os.rename

    def guarded_open(path, mode="r", *args, **kwargs):
        checked(path, write=any(flag in mode for flag in "wax+"))
        return original_open(path, mode, *args, **kwargs)

    def guarded_io_open(path, mode="r", *args, **kwargs):
        checked(path, write=any(flag in mode for flag in "wax+"))
        return original_io_open(path, mode, *args, **kwargs)

    def guarded_os_open(path, flags, *args, **kwargs):
        target = checked(
            path,
            write=bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)),
            dir_fd=kwargs.get("dir_fd"),
        )
        descriptor = original_os_open(path, flags, *args, **kwargs)
        descriptors[descriptor] = target
        return descriptor

    def guarded_connect(path, *args, **kwargs):
        target = path
        if kwargs.get("uri"):
            target = url2pathname(urlsplit(str(path)).path)
        checked(target, write=True)
        return original_connect(path, *args, **kwargs)

    def guarded_mutation(original, *, two_paths=False):
        def mutate(path, *args, **kwargs):
            checked(path, write=True, dir_fd=kwargs.get("src_dir_fd" if two_paths else "dir_fd"))
            if two_paths:
                checked(args[0], write=True, dir_fd=kwargs.get("dst_dir_fd"))
            return original(path, *args, **kwargs)

        return mutate

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "open", guarded_open)
        guard.setattr(io, "open", guarded_io_open)
        guard.setattr(os, "open", guarded_os_open)
        guard.setattr(sqlite3, "connect", guarded_connect)
        for name in ("mkdir", "remove", "unlink", "rmdir", "rename", "replace"):
            guard.setattr(
                os,
                name,
                guarded_mutation(getattr(os, name), two_paths=name in ("rename", "replace")),
            )
        # Negative control proves that the guard detects an outside write.
        with pytest.raises(AssertionError, match="stray filesystem write"):
            (tmp_path / "escape.json").write_text("synthetic")
        store = SQLiteStore(library / "library.sqlite3", create=True)
        try:
            vectors = SQLiteVectorStore(
                store,
                dim=384,
                purpose="note",
                model_id="synthetic",
                preprocessing_version="note_v1",
            )
            IngestService(store, vectors, model).ingest("keep", "keep-takeout", export)
            # Fixture setup removes the source from its configured location.
            original_rename(export, tmp_path / "disconnected-export")
            source_offline = True
            with pytest.raises(AssertionError, match="offline source access"):
                (export / "invented.json").read_bytes()
            with pytest.raises(AssertionError, match="real private storage access"):
                checked(ROOT / "cache" / "synthetic-probe")
            store.close_all()
            store = SQLiteStore(library / "library.sqlite3")
            vectors = SQLiteVectorStore(
                store,
                dim=384,
                purpose="note",
                model_id="synthetic",
                preprocessing_version="note_v1",
            )
            engine = VibeSearch.from_model(model, vectors, store)
            assert engine.build(store.query())
            hits = engine.search("garden")
            assert hits
            note_id = hits[0]["id"]
            attachment_id = store.list_image_attachments()[0]["id"]
            assert store.get_attachment_bytes(attachment_id).startswith(b"\x89PNG")
            notes = NoteService(store)
            notes.load_notes()
            notes.load_tags()
            notes.tag_notes([note_id], "Synthetic")
            notes.set_excluded_tags(["Synthetic"])
            prefs = PreferencesService(store)
            assert prefs.update_preferences({"theme": "DARK"}) == {"theme": "DARK"}
            sessions = SessionService(store)
            session = sessions.create_session()
            sessions.commit_assistant_turn(
                session.id,
                user_content="Synthetic question",
                assistant_content="Synthetic answer",
                citations=[],
                context_notes=[],
            )
            assert len(sessions.load_session(session.id).messages) == 2
            assert store.get_tags(note_id) == ["Synthetic"]
            store.close_all()
            store = SQLiteStore(library / "library.sqlite3")
            assert PreferencesService(store).get_preferences()["theme"] == "DARK"
            assert len(SessionService(store).load_session(session.id).messages) == 2
        finally:
            store.close_all()
    shutil.rmtree(tmp_path / "disconnected-export")
    assert {p.name for p in tmp_path.iterdir()} == {"library"}


@pytest.mark.parametrize("optimized", [False, True])
def test_library_benchmark_reports_all_metrics(tmp_path, optimized):
    # Invalid synthetic dotenv configuration must never reach Settings.
    (tmp_path / ".env").write_text("LLM_API_BASE_URL=http://synthetic:secret@localhost\n")
    env = dict(
        os.environ,
        GOOGLE_KEEP_PATH=".",
        PYTHONPATH=str(ROOT),
        PYTHONDONTWRITEBYTECODE="1",
        ENABLE_IMAGE_SEARCH="false",
    )
    code = """
import os
import runpy
import sys
def refuse_dotenv(event, args):
    if event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)):
        if os.path.basename(os.fsdecode(args[0])) == '.env':
            raise RuntimeError('dotenv access refused')
sys.addaudithook(refuse_dotenv)
sys.argv = ['bench.run_library_bench', '--counts', '30', '--queries', '4']
runpy.run_module('bench.run_library_bench', run_name='__main__')
"""
    result = subprocess.run(
        [sys.executable, *(["-O"] if optimized else []), "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=120,
    )
    assert result.returncode == 0, "synthetic benchmark failed"
    report = json.loads(result.stdout)
    row = report["measurements"][0]
    for metric in (
        "cold_load_ms",
        "peak_tracemalloc_bytes",
        "initial_docs_per_second",
        "replacement_docs_per_second",
        "chat_write_p95_ms",
        "search_p95_ms",
    ):
        assert row[metric] > 0
    assert row["documents"] == 29  # The generator includes one trashed note.
    assert row["cold_load_encodes"] == 0
    assert row["overlapping_chat_writes"] > 0
    assert row["search_reads"] >= 4
