# Project-local storage

Approved scope: retain setup/dev commands on Windows and Linux. Keep Python,
dependencies, model downloads and tool caches in the project. Keep the configured
Keep source and external LLM provider unchanged. Never migrate or inspect real data.

Use `.venv/` for the environment, `.runtime/` for managed Python, downloaded models,
tool caches and temporary files, and the existing `cache/` for app data. Configure
paths in child processes before third-party imports. Use supported storage options;
do not change HOME, global configuration or PATH permanently. System uv, Node, Git
and GPU drivers remain prerequisites. Existing global caches are left untouched.

## Implementation

- [x] Share a storage-path manifest between Python, PowerShell and Bash. Initialize
      Python paths at package import, pass CLIP its explicit download directory, and
      test subprocess initialization with synthetic data and hostile inherited paths.
- [x] Apply storage paths to setup/dev scripts and Make commands. Restore the
      caller's environment on Windows; use child-process exports on Linux. Keep CPU/GPU
      selection and dependency pins intact. Check native command failures explicitly.
- [x] Ignore runtime files, data exports, secrets, dumps and backups without hiding
      synthetic fixtures. Check representative paths and tracked filenames safely.
- [x] Document storage and limitations. Run isolated tests, exercise both shell
      environment loaders, and check formatting and diffs. Do not start the real app.

## Review focus

Paths with spaces; inherited global cache overrides; imports before settings;
PowerShell environment restoration on failure; .env/cache backups; synthetic
fixtures remain trackable. Runtime isolation is storage configuration, not an OS
sandbox. An existing virtual environment may need rebuilding to use local Python;
never remove it automatically. No commits or publishing are required by this task.

Review corrections: Docker context exclusions also cover runtime data and secrets;
the Hugging Face token path is local even when the caller overrides it globally.
Make commands no longer install Node through nvm or implicitly resync Python.
Verification uses standalone standard-library tests because the checkout's existing
virtual environment cannot execute in either the Windows or WSL environment here.
