"""Guards for library/cache isolation and atomic SQLite tag persistence."""

import ast
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.core.config import settings
from app.domain import Document, content_hash
from app.services.note_service import NoteService
from app.store import SQLiteStore


def _doc(doc_id: str, labels=None) -> Document:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return Document(
        id=doc_id,
        source_key="keep",
        external_id=f"{doc_id}.json",
        title="Title",
        body="Body",
        created_at=now,
        edited_at=now,
        labels=labels or [],
        attachments=[],
        extra={},
        content_hash=content_hash("Title", "Body"),
    )


class TestCacheIsolation:
    def test_default_keep_source_is_the_synthetic_export(self):
        fixture_dir = Path(__file__).resolve().parent / "fixtures" / "keep"
        assert Path(settings.google_keep_path) == fixture_dir
        assert Path(os.environ["GOOGLE_KEEP_PATH"]) == fixture_dir

    def test_every_test_gets_an_isolated_cache_dir(self, isolate_cache_dir):
        resolved = Path(settings.resolved_cache_dir).resolve()
        assert resolved == Path(isolate_cache_dir).resolve()

    def test_a_real_note_service_writes_only_inside_sqlite_and_never_creates_json_sidecars(
        self, isolate_cache_dir, tmp_path
    ):
        store = SQLiteStore(tmp_path / "library" / "library.sqlite3", create=True)
        try:
            store.upsert_many([_doc("n1", labels=["Recipes"])])
            service = NoteService(store=store)
            service.load_notes()
            service.load_tags()
            service.seed_tags_from_labels()

            assert store.load_all_tags() == {"n1": ["Recipes"]}
            assert not (Path(isolate_cache_dir) / "tags.json").exists()
            assert not (Path(isolate_cache_dir) / "excluded_tags.json").exists()
        finally:
            store.close_all()

    def test_bench_cache_dir_is_never_the_real_cache(self):
        import bench

        resolved = Path(bench.BENCH_CACHE_DIR).resolve()
        assert resolved != bench.REAL_CACHE_DIR
        assert bench.REAL_CACHE_DIR not in resolved.parents

    def test_bench_isolation_assertion_actually_fires(self, monkeypatch):
        import bench

        monkeypatch.setattr(settings, "cache_dir", str(bench.REAL_CACHE_DIR))
        with pytest.raises(RuntimeError, match="real cache"):
            bench.assert_cache_isolated()

        monkeypatch.setattr(settings, "cache_dir", str(bench.BENCH_CACHE_DIR))
        bench.assert_cache_isolated()

    def test_bench_library_isolation_assertion_fires(self, monkeypatch):
        import bench

        monkeypatch.setattr(settings, "library_dir", str(bench.REAL_LIBRARY_DIR))
        monkeypatch.setattr(settings, "library_path", "")
        with pytest.raises(RuntimeError, match="real library"):
            bench.assert_library_isolated()

        monkeypatch.setattr(settings, "library_dir", str(bench.BENCH_LIBRARY_DIR))
        bench.assert_library_isolated()

    def test_sqlite_store_open_aimed_at_real_library_or_cache_is_refused(self):
        import bench
        from tests.conftest import _refuse_real_cache

        with pytest.raises(AssertionError, match="real library directory"):
            _refuse_real_cache(str(bench.REAL_LIBRARY_DIR / "library.sqlite3"), "open SQLiteStore")
        with pytest.raises(AssertionError, match="real cache directory"):
            _refuse_real_cache(str(bench.REAL_CACHE_DIR / "library.sqlite3"), "open SQLiteStore")

    def test_dotenv_library_path_cannot_leak_into_settings_under_pytest(
        self, tmp_path, monkeypatch
    ):
        from app.core.config import Settings

        (tmp_path / ".env").write_text(
            f"LIBRARY_PATH={tmp_path / 'leaked.sqlite3'}\n", encoding="utf-8"
        )
        monkeypatch.chdir(tmp_path)
        s = Settings(google_keep_path="", library_dir=str(tmp_path / "isolated"))
        assert s.resolved_library_path == str(tmp_path / "isolated" / "library.sqlite3")

    def test_dotenv_library_path_cannot_leak_into_bench(self, tmp_path):
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parent.parent
        (tmp_path / ".env").write_text(
            f"LIBRARY_PATH={tmp_path / 'leaked.sqlite3'}\n", encoding="utf-8"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo_root)
        env["GOOGLE_KEEP_PATH"] = "."
        env.pop("LIBRARY_PATH", None)
        code = (
            "import pathlib, bench; "
            "bench.assert_library_isolated(); "
            "from app.core.config import settings; "
            "p = pathlib.Path(settings.resolved_library_path).resolve(); "
            "assert bench.BENCH_LIBRARY_DIR.resolve() in p.parents, f'leaked: {p}'"
        )
        res = subprocess.run(
            [sys.executable, "-c", code],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, res.stderr


class TestScriptsImportBenchFirst:
    @staticmethod
    def _first_import_lines(source: str):
        tree = ast.parse(source)
        bench_at = app_at = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name == "bench" or name.startswith("bench."):
                    if bench_at is None or node.lineno < bench_at:
                        bench_at = node.lineno
                elif name == "app" or name.startswith("app."):
                    if app_at is None or node.lineno < app_at:
                        app_at = node.lineno
        return bench_at, app_at

    def _script_paths(self):
        scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
        return sorted(scripts_dir.glob("*.py"))

    def test_scripts_dir_is_present(self):
        assert self._script_paths(), "no scripts found — this guard would pass vacuously"

    def test_every_script_touching_app_imports_bench_first(self):
        offenders = []
        for path in self._script_paths():
            bench_at, app_at = self._first_import_lines(path.read_text(encoding="utf-8"))
            if app_at is None:
                continue
            if bench_at is None or bench_at > app_at:
                offenders.append(f"{path.name}: app@{app_at} bench@{bench_at}")
        assert not offenders, (
            "these scripts import an app module before bench, so `settings` binds to the "
            f"REAL cache dir and a force_refresh run can destroy it: {offenders}"
        )

    def test_the_guard_fires_on_the_unfixed_import_order(self):
        unfixed = "from app.core.config import settings\nimport bench\n"
        bench_at, app_at = self._first_import_lines(unfixed)
        assert app_at == 1 and bench_at == 2
        assert bench_at > app_at


class TestAtomicTagWrites:
    def test_invalid_tag_batch_rolls_back_and_preserves_existing_tags(self, tmp_path):
        store = SQLiteStore(tmp_path / "library.sqlite3", create=True)
        try:
            store.upsert_many([_doc("n1")])
            service = NoteService(store=store)
            service.load_notes()
            service.load_tags()
            service.tag_notes(["n1"], "Recipes")

            with pytest.raises(ValueError, match="Invalid note IDs"):
                service.tag_notes(["n1", "missing-id"], "Travel")

            assert store.load_all_tags() == {"n1": ["Recipes"]}
        finally:
            store.close_all()
