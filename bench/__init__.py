"""Benchmark package — and the one place that keeps benchmarks out of the real cache.

Two hazards, both of which have actually fired:

1. `settings` is constructed the moment `app.core.config` is first imported, reading
   `CACHE_DIR` from the environment *at that instant*. A runner that sets
   `os.environ["CACHE_DIR"]` after importing `app.search` is too late: the already-built
   settings object still resolves to the repo's `cache/`, and `VibeSearch(force_refresh=True)`
   then overwrites the user's real `embeddings.npz` and `notes_hash.json` with benchmark
   data. So the environment is set **here**, at package import, before any bench module can
   pull in an app module.
2. The previous guard in this file checked `"app.core.config.settings" in sys.modules`,
   which is never true — `sys.modules` is keyed by module name, never by attribute — so it
   passed unconditionally. `assert_cache_isolated()` below actually resolves the path and
   compares it.
"""

import os
import sys
from pathlib import Path

# Privacy assertions
keep_path = os.getenv("GOOGLE_KEEP_PATH")
pytest_fixture = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "keep"
using_pytest_fixture = "pytest" in sys.modules and keep_path == str(pytest_fixture)
if keep_path not in (None, "", ".", "./") and not using_pytest_fixture:
    raise RuntimeError(
        "Privacy assertion failed: GOOGLE_KEEP_PATH is set to a real path. "
        "Benchmarks must only run with GOOGLE_KEEP_PATH=. to avoid touching user notes."
    )

BENCH_DIR = Path(__file__).parent
REPO_ROOT = BENCH_DIR.parent
CORPORA_DIR = BENCH_DIR / "corpora"
RUN_DIR = BENCH_DIR / ".run"
REAL_CACHE_DIR = (REPO_ROOT / "cache").resolve()


REAL_LIBRARY_DIR = (REPO_ROOT / ".runtime" / "library").resolve()

CORPORA_DIR.mkdir(exist_ok=True)
RUN_DIR.mkdir(exist_ok=True)

# One fresh cache and library per process, i.e. per benchmark run.
BENCH_CACHE_DIR = RUN_DIR / f"cache_{os.getpid()}"
BENCH_LIBRARY_DIR = RUN_DIR / f"library_{os.getpid()}"
_PRE_OVERRIDE_LIBRARY_TARGETS = tuple(
    Path(raw).resolve()
    for raw in (os.environ.get("LIBRARY_PATH"), os.environ.get("LIBRARY_DIR"))
    if raw and raw.strip()
)

# Under pytest, isolation belongs to the suite's own autouse fixture — bench must not fight
# it for the environment, and `app.core.config` is legitimately imported first there.
_UNDER_PYTEST = "pytest" in sys.modules

if not _UNDER_PYTEST:
    BENCH_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    BENCH_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["CACHE_DIR"] = str(BENCH_CACHE_DIR)
    os.environ["LIBRARY_DIR"] = str(BENCH_LIBRARY_DIR)
    os.environ["LIBRARY_PATH"] = ""
    os.environ["GOOGLE_KEEP_PATH"] = keep_path if keep_path in (".", "./") else ""

    if "app.core.config" in sys.modules:
        raise RuntimeError(
            "app.core.config was imported before bench/__init__.py, so `settings` may "
            "already point at the real cache/library. Import bench (or a bench.* module) first."
        )


def assert_cache_isolated() -> None:
    """Fail loudly if the app's resolved cache or library dir is the real one."""
    from app.core.config import settings

    resolved = Path(settings.resolved_cache_dir).resolve()
    if resolved == REAL_CACHE_DIR or REAL_CACHE_DIR in resolved.parents:
        raise RuntimeError(
            f"Refusing to run: the app resolved its cache to {resolved}, which is the real "
            f"cache. Benchmarks must never read or write it."
        )
    assert_library_isolated()


def assert_library_isolated() -> None:
    """Fail loudly if the app's resolved library path points at the real library."""
    from app.core.config import settings

    resolved_lib = Path(settings.resolved_library_path).resolve()
    if resolved_lib == REAL_LIBRARY_DIR or REAL_LIBRARY_DIR in resolved_lib.parents:
        raise RuntimeError(
            f"Refusing to run: the app resolved its library to {resolved_lib}, which is the real "
            f"library. Benchmarks must never read or write it."
        )
    if resolved_lib == REAL_CACHE_DIR or REAL_CACHE_DIR in resolved_lib.parents:
        raise RuntimeError(
            f"Refusing to run: the app resolved its library inside the real cache ({resolved_lib})."
        )
    for target in _PRE_OVERRIDE_LIBRARY_TARGETS:
        if resolved_lib == target or target in resolved_lib.parents:
            raise RuntimeError(
                f"Refusing to run: the app resolved its library to {resolved_lib}, matching "
                f"protected target {target}."
            )
    if not _UNDER_PYTEST:
        bench_lib = BENCH_LIBRARY_DIR.resolve()
        if resolved_lib != bench_lib and bench_lib not in resolved_lib.parents:
            raise RuntimeError(
                f"Refusing to run: the app resolved its library to {resolved_lib} outside "
                f"benchmark directory {bench_lib}."
            )
