"""Configure project-local storage before importing model and cache libraries."""

import os
import tempfile
from pathlib import Path
from typing import Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def storage_paths() -> Dict[str, Path]:
    paths = {}
    for line in Path(__file__).with_name("runtime-paths.env").read_text().splitlines():
        if line and not line.startswith("#"):
            name, relative = line.split("=", 1)
            paths[name] = PROJECT_ROOT / relative
    return paths


def configure_storage() -> None:
    paths = storage_paths()
    # tempfile falls back to a global location if its configured directory is absent.
    paths["TMPDIR"].mkdir(parents=True, exist_ok=True)
    for name, path in paths.items():
        os.environ[name] = str(path)
    tempfile.tempdir = str(paths["TMPDIR"])
