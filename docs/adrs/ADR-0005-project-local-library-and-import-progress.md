# ADR-0005 — Project-local library and terminal import progress

**Date:** 2026-11-29 (as-built: 2026-11-29)

**Status:** Accepted. Image-vector caching and progress extended by [ADR-0006](ADR-0006-resumable-image-batches.md).

**Scope:** Replaces the external default library location from ADR-0003 and extends the project-local storage convention from ADR-0002.

## Summary

The SQLite library defaults to `.runtime/library/library.sqlite3` under the checkout, independent of the current working directory. Existing `.runtime*/` and SQLite ignore patterns cover the database, sidecars, and default backups. Explicit `LIBRARY_PATH` and `LIBRARY_DIR` retain precedence. Docker Compose mounts the same project-local library directory. Existing external libraries are not silently migrated or deleted by application startup.

The import pipeline prints flushed `[import]` stage messages for scanning, attachments, normalization, matching, diff, commit, embedding, vector publication, and live-index refresh. Scanning reports every 100 files and on completion; attachment staging reports every 25 attachments and on completion. Embedding invokes the existing model interface in groups of up to 128 texts and reports completed counts after each group. An unchanged import reports zero new embeddings. Vector publication still occurs only after all batches succeed and the corpus generation remains valid.

## Decisions

| Decision                                 | Reason                                                                                                                        |
| ---------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| Anchor library storage to the checkout   | Keeps the database beside the project and avoids dependence on the launching directory or user profile.                       |
| Reuse immediate console output           | Matches startup's existing console convention and avoids hidden application INFO logs. PowerShell launches Python unbuffered. |
| Print fixed labels and numeric metadata  | Reports work without disclosing note text, filenames, paths, prompts, or exception messages.                                  |
| Publish vectors after complete inference | A failed later batch exposes progress without leaving a partially published vector set.                                       |

## Verification

Isolated tests cover checkout-relative defaults, explicit overrides, stage order, attachment and embedding counts, no-op imports, vector consistency, and privacy. A 260-note synthetic import verifies multiple completed batches; a later-batch failure verifies no partial publication or leaked exception text. Runtime and privacy suites include platform-specific skips. No real import is run for verification.

## Plan to as-built

The implementation follows the approved storage and tracing scope. Database reset is an explicit owner operation, separate from automatic application behavior. Completed planning artifacts remain available in Git history.
