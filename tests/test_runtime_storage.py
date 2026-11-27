"""Storage checks use only the standard library and synthetic subprocesses.

Run directly with `python tests/test_runtime_storage.py` without loading the app's
pytest conftest or any corpus/model dependencies.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RuntimeStorageTests(unittest.TestCase):
    def test_import_configures_storage_before_loading_libraries(self):
        env = dict(
            os.environ,
            HF_HOME="/outside/models",
            HF_TOKEN_PATH="/outside/token",
            TMP="/outside/tmp",
        )
        script = """
import json, os, sys, tempfile
import app
from app.runtime import storage_paths
paths = storage_paths()
assert all(os.environ[key] == str(path) for key, path in paths.items())
assert tempfile.gettempdir() == str(paths['TMPDIR'])
assert 'huggingface_hub' not in sys.modules
assert 'torch' not in sys.modules
print(json.dumps({'count': len(paths)}))
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertGreater(json.loads(result.stdout)["count"], 10)

    def test_paths_are_absolute_and_independent_of_working_directory(self):
        sys.path.insert(0, str(ROOT))
        from app.runtime import storage_paths

        for path in storage_paths().values():
            self.assertTrue(path.is_absolute())
            self.assertTrue(path.is_relative_to(ROOT))

    @unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell is unavailable")
    def test_powershell_setup_uses_local_paths_and_restores_environment(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as directory:
                project = Path(directory) / "project with spaces"
                (project / "scripts").mkdir(parents=True)
                for name in ("setup.ps1", "runtime.ps1"):
                    shutil.copy(ROOT / "scripts" / name, project / "scripts" / name)
                (project / "app").mkdir()
                shutil.copy(ROOT / "app/runtime-paths.env", project / "app/runtime-paths.env")
                (project / "client").mkdir()
                (project / ".env").touch()
                script = r"""
$ErrorActionPreference = 'Stop'
$env:HF_HOME = 'outside-models'
$env:UV_MANAGED_PYTHON = 'false'
$global:uvCalls = 0
$global:npmCalls = 0
function uv {
    $global:uvCalls++
    if ($env:HF_HOME -ne (Join-Path (Get-Location) '.runtime/models/huggingface')) {
        throw 'model path escaped the project'
    }
    if ($env:UV_MANAGED_PYTHON -ne 'true') { throw 'Python is not managed' }
    if ($env:UV_PYTHON_INSTALL_REGISTRY -ne 'false') { throw 'Python registry install is enabled' }
    $global:LASTEXITCODE = [int]$env:FAIL_INSTALL
}
function npm {
    $global:npmCalls++
    if ($env:npm_config_cache -ne (Join-Path (Split-Path (Get-Location)) '.runtime/npm-cache')) {
        throw 'npm cache escaped the project'
    }
    $global:LASTEXITCODE = 0
}
$caught = $false
try { & './scripts/setup.ps1' -Cpu } catch {
    if ($_.Exception.Message -ne 'Python dependency installation failed.') { throw }
    $caught = $true
}
if ($env:HF_HOME -ne 'outside-models' -or $env:UV_MANAGED_PYTHON -ne 'false') {
    throw 'caller environment was not restored'
}
if ($env:FAIL_INSTALL -eq '1') {
    if (!$caught -or $global:uvCalls -ne 1 -or $global:npmCalls -ne 0) {
        throw 'failed install continued'
    }
} elseif ($caught -or $global:uvCalls -ne 2 -or $global:npmCalls -ne 1) {
    throw 'setup did not complete'
}
"""
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                    cwd=project,
                    env=dict(os.environ, FAIL_INSTALL=str(int(fail))),
                    capture_output=True,
                    text=True,
                    check=True,
                )

    @unittest.skipUnless(os.name != "nt" or os.getenv("TEST_BASH"), "Linux Bash is unavailable")
    def test_bash_setup_uses_local_paths_and_stops_on_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as directory:
                project = Path(directory) / "project with spaces"
                (project / "scripts").mkdir(parents=True)
                for name in ("setup.sh", "runtime.sh"):
                    shutil.copy(ROOT / "scripts" / name, project / "scripts" / name)
                (project / "app").mkdir()
                shutil.copy(ROOT / "app/runtime-paths.env", project / "app/runtime-paths.env")
                (project / "client").mkdir()
                (project / ".env").touch()
                script = r"""
set -e
export HF_HOME=outside-models
export UV_MANAGED_PYTHON=false
uv() {
    test "$HF_HOME" = "$PWD/.runtime/models/huggingface" || return 8
    test "$UV_MANAGED_PYTHON" = true || return 9
    test "$UV_PYTHON_INSTALL_REGISTRY" = false || return 13
    if [[ "$1" == sync ]]; then
        test "$*" = 'sync --locked --no-group gpu --group cpu' || return 10
        return "$FAIL_INSTALL"
    fi
    test "$*" = 'run --no-sync pre-commit install' || return 11
}
npm() {
    test "$npm_config_cache" = "${PWD%/client}/.runtime/npm-cache" || return 12
}
export -f uv npm
status=0
bash scripts/setup.sh --no-group gpu --group cpu || status=$?
test "$status" = "$FAIL_INSTALL"
test "$HF_HOME" = outside-models
test "$UV_MANAGED_PYTHON" = false
"""
                subprocess.run(
                    [os.getenv("TEST_BASH", "bash"), "-c", script],
                    cwd=project,
                    env=dict(os.environ, FAIL_INSTALL=str(int(fail))),
                    capture_output=True,
                    text=True,
                    check=True,
                )

    def test_sensitive_paths_are_ignored_but_source_is_not(self):
        ignored = [
            ".runtime/models/token",
            ".runtime.bak/models/file",
            ".venv/file",
            "cache/store.db",
            "cache.bak-2026/data",
            ".env.backup",
            ".env~",
            "nested/.env",
            "debug.log",
            "debug.log.1",
            "notes_cache.json",
            "notes_cache.json.bak",
            "entity_index.json",
            "embeddings.npz",
            "vectors.npy",
            "store.db-wal",
            "Takeout/Keep/note.json",
            "secrets/api-key",
            "debug-dumps/prompt.txt",
            "private.key",
        ]
        tracked = [".env.example", "tests/fixtures/notes.py", "uv.lock"]
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "-z", "--stdin"],
            cwd=ROOT,
            input="\0".join(ignored + tracked) + "\0",
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(set(result.stdout.rstrip("\0").split("\0")), set(ignored))

    @unittest.skipUnless(os.name != "nt", "Native Linux Bash is unavailable")
    def test_make_shell_initializes_storage_before_running_commands(self):
        subprocess.run(
            [
                "bash",
                "-c",
                'test "$HF_HOME" = "$PWD/.runtime/models/huggingface" '
                '&& test "$UV_MANAGED_PYTHON" = true '
                '&& test "$UV_PYTHON_INSTALL_REGISTRY" = false',
            ],
            cwd=ROOT,
            env=dict(os.environ, BASH_ENV=str(ROOT / "scripts/runtime.sh")),
            capture_output=True,
            text=True,
            check=True,
        )


if __name__ == "__main__":
    unittest.main()
