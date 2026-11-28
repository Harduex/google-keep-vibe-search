# ADR-0002 — Project-local runtime storage

Recorded 2026-11-28 against implementation at `7b469b4`.

**Status** Accepted, as-built.

**Scope** App-managed environments, models, tool caches, and temporary files during setup and development on Windows and Linux.

## Decision

The checkout contains the Python environment, managed Python downloads, model caches, package caches, and temporary files used through supported entry points. A shared manifest defines relative paths, and wrappers apply them before third-party imports or tool launches. This makes storage predictable while retaining existing setup and development commands. Application state defaults to `cache/`, subject to `CACHE_DIR`. Notes, credentials, derived indexes, and sessions remain protected by project privacy rules. A configured hosted LLM endpoint receives retrieved note context.

## Architecture

```text
┌────────────────────────────────────────────────────────┐
│ « RUNTIME ENTRY POINTS »                               │
│ reused app/runtime-paths.env manifest                  │
│ reused Python package bootstrap [Python]               │
│ reused setup, dev, and Make wrappers [Shell]           │
└────────────────────────────┬───────────────────────────┘
                             │ routes managed files into
                             │ [Filesystem]
                             ▼
┌────────────────────────────────────────────────────────┐
│ « PROJECT STORAGE »                                    │
│ reused .venv/ environment                              │
│ reused .runtime/ Python, models, caches and temp files │
│ reused client/node_modules/ dependencies               │
│ reused cache/ application state by default             │
└────────────────────────────────────────────────────────┘
```

The diagram describes storage managed by the existing entry points.

## Contract

- `app/runtime-paths.env` is the shared manifest. Python resolves entries against the checkout root before importing model and cache libraries.
- `.venv/` holds the Python environment. `.runtime/` holds managed Python, model caches, tool caches, and temporary files. Frontend dependencies live in `client/node_modules/`.
- `app/__init__.py` calls `configure_storage()`. Python sets `tempfile.tempdir` and ensures the configured directory exists.
- `Invoke-ProjectRuntime` applies environment values during the PowerShell action and restores previous values in `finally`.
- `scripts/runtime.sh` exports the same paths into the sourcing shell. Make recipes source that wrapper before running tools.
- Setup uses uv-managed Python and disables Python registry installation. System uv, Node, Git, GPU drivers, source exports, and external LLM providers keep their own installation and storage responsibilities.
- Git and Docker exclusions cover runtime files, secrets, exports, derived data, and diagnostics. Exclusions depend on filenames and provenance review before committing.

See [the manifest](../../app/runtime-paths.env), [Python bootstrap](../../app/runtime.py), [PowerShell wrapper](../../scripts/runtime.ps1), [Bash wrapper](../../scripts/runtime.sh), and [setup instructions](../../README.md#local-storage).

## Initialization flow

1. Resolve paths from the checkout root, keeping storage independent of the caller's working directory.
2. Apply settings before importing libraries or launching tools that select caches on first use.
3. Create the temporary directory before Python or child tools need it.
4. Restore the caller's process environment after a PowerShell action completes or raises an error.

## Reasons and consequences

| Decision                                        | Reason and consequence                                                                                                     |
| ----------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| Share one manifest                              | Python, PowerShell, and Bash consume the same relative paths. Storage changes must remain supported by each entry point.   |
| Apply settings before dependency initialization | Libraries often select caches during import. Early configuration prevents first use from choosing inherited global caches. |
| Keep settings within launched processes         | Users retain global configuration. Manual tool invocations need the wrapper to inherit project paths.                      |
| Preserve environments and global caches         | Setup retains installed data. A checkout can retain an environment whose interpreter lives elsewhere.                      |

| Alternative                                             | Tradeoff behind the decision                                                  |
| ------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Change global environment or home directory             | This couples unrelated tools and projects to the checkout's storage choices.  |
| Configure storage after initialization                  | Dependencies can already have selected cache or temporary directories.        |
| Automatically migrate or delete environments and caches | Moving shared state can disrupt working installations and unrelated projects. |

## Plan and as-built differences

| Approved intent                          | Current implementation                                                    | Consequence                                                                    |
| ---------------------------------------- | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| Keep managed files in the checkout       | Environment-based library and tool configuration implements the boundary. | OS-managed files and tools that ignore settings retain their storage behavior. |
| Preserve setup and development workflows | Shared loaders wrap commands and propagate native command failures.       | Manual tools need the appropriate runtime wrapper.                             |
| Preserve installations                   | Existing environments and global caches remain in place.                  | Rebuilding an old environment can be necessary to use managed Python.          |

## Failure boundaries

| When                                                 | Where                   | Result                                                          |
| ---------------------------------------------------- | ----------------------- | --------------------------------------------------------------- |
| A PowerShell action raises an error                  | `Invoke-ProjectRuntime` | Previous environment values are restored in `finally`.          |
| A dependency chooses storage before the wrapper runs | Direct tool invocation  | Files can use that dependency's own defaults.                   |
| The manifest is missing or invalid                   | Runtime initialization  | Reading or parsing fails and initialization stops.              |
| An old environment points outside the checkout       | Existing `.venv/`       | Setup preserves it. Rebuilding requires deliberate maintenance. |

## Operational limits

Storage configuration provides predictable locations within cooperating processes. OS-managed files, external providers, and manual tools require their own operational decisions. Git exclusions leave already-tracked files tracked, so provenance and leak review remain necessary.

[Runtime storage tests](../../tests/test_runtime_storage.py) exercise initialization and wrappers with synthetic inputs. [README](../../README.md#local-storage) carries current operator commands.
