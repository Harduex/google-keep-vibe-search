# ADR-0003 — Unified private SQLite library

**Date:** 2026-11-29

**Status:** Accepted. Superseded in part by [ADR-0004](ADR-0004-automatic-keep-startup-sync.md) for startup sync, read-only Keep pins, and frontend library controls, and [ADR-0005](ADR-0005-project-local-library-and-import-progress.md) for the default library location and terminal tracing. Engineering acceptance uses synthetic data; personal-data cleanup remains a separate owner operation.

**Scope:** Storage, import, recovery, and privacy for the owner and maintainers of the local notes application.

## Summary

One SQLite database owns the user's documents, attachments, organizational state, preferences, chat history, citations, and derived indexes. The application opens the committed library immediately and checks the configured export once in the background per launch. A verified backup can restore these records into a fresh installation and supports offline browsing, searching, attachment viewing, and citation navigation. Standard SQLite and owner-only OS permissions keep setup and recovery simple. A readable database copy contains plaintext, including original attachment bytes. Existing split stores stay outside the cutover. The owner initializes a fresh library and selects their backed-up export.

## Architecture

```
┌───────────────────────────────────────────────────────────────────────┐
│ « Browser »                                                           │
│ Library panel and onboarding (NEW)                                    │
│ Opaque attachment URLs and imported pin display (NEW)                         │
│ Server preferences and historical citation navigation (NEW)           │
└───────────────────────────────────┬───────────────────────────────────┘
                                    │ calls into the API [HTTP]
                                    ▼
┌───────────────────────────────────────────────────────────────────────┐
│ « FastAPI and application services »                                  │
│ 4 library routes and 2 preference routes (NEW)                        │
│ Attachment lookup routes (NEW)                           │
│ Startup check and restore admission guard (NEW)                       │
│ Import, search, chat and tag contracts (reused)                       │
└───────────────────────────────────┬───────────────────────────────────┘
                                    │ reads and writes to the library
                                    │ [SQLite]
                                    ▼
┌───────────────────────────────────────────────────────────────────────┐
│ « Selected SQLite library »                                           │
│ 30 application tables in versioned migration 0001 (NEW)               │
│  Documents, observations, sources, imports, conflicts and attachments │
│  Tags, exclusions, proposals, chat, citations and preferences         │
│  Vectors, chunks, entities and index state                            │
│ Owner-only directory, backup and restore staging (NEW)                │
└───────────────────────────────────────────────────────────────────────┘
┌───────────────────────────────────────────────────────────────────────┐
│ « External inputs »                                                   │
│ Keep Takeout folders and configured model provider (reused)           │
│ Operating system filesystem permissions (reused)                      │
└───────────────────────────────────────────────────────────────────────┘
```

The loopback API fronts one selected library. Model downloads and provider credentials live outside it.

## Contract

| Boundary           | Behavior                                                                                                                                                                                                                                      |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Library selection  | `LIBRARY_DIR` selects the containing directory and `LIBRARY_PATH` can select the database directly. `GOOGLE_KEEP_PATH` is optional.                                                                                                           |
| Startup and import | `GET /api/library/status` reports structural counts, readiness and background state. `POST /api/library/import` accepts a local folder path. An unavailable path returns 404 and an incomplete import preserves the prior committed snapshot. |
| Attachments        | `GET /api/attachments/{attachment_id}` serves original bytes by opaque identifier. The compatibility image route uses the same library lookup.                                                                                                |
| Recovery           | `POST /api/library/backup` accepts an optional `destination_path`. `POST /api/library/restore` requires `backup_path`. Invalid backups return 400, missing paths 404 and active work that cannot drain returns retryable 503.                 |
| User state         | `GET /api/preferences` and `PATCH /api/preferences` read and update allowlisted preferences. Chat stores each completed assistant message with its citation mapping before acknowledging completion.                                          |
| Privacy            | Private API responses are marked `Cache-Control: no-store`. Diagnostics contain allowlisted metadata. Provider keys enter through process configuration.                                                                                      |
| Schema             | Paired SQL migrations define the schema. `python -m app.store.migrate` exposes explicit init, status, upgrade and downgrade operations.                                                                                                       |

## Flow

1. Open the selected owner-private directory, validate the schema, and load compatible vectors into memory. Open the committed library even if the source is offline.
2. Stage the source scan and resolve document identity within the same logical source. Apply a verified native ID or an unambiguous one-to-one corroborated match. Preserve uncertain records for review.
3. Commit complete source changes together. Compare text, source metadata, and attachment payloads independently. Publish derived work only against the generation it read.
4. Create a backup with the SQLite backup API and verify its integrity, schema, and foreign keys. Restore through a private staging directory, drain active work, close connections, and activate the complete replacement. Keep the prior library recoverable.

## Decisions and alternatives

| Decision                                                                         | Reason                                                                                                                                                                                                  |
| -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Versioned SQL with explicit migration operations                                 | A single schema definition makes forward and reverse changes reviewable. Startup refuses unsupported schemas instead of attempting repair.                                                              |
| Owner-private directories, standard SQLite, WAL, and full commit synchronization | Retains native backup and restore support while enforcing OS access boundaries. Volume encryption can protect the disk offline. An application passphrase would add key recovery and backup complexity. |
| SQLite owns vector payloads and references, with an in-memory search index       | Preserves the existing search engine while eliminating separate durable vector caches. Input digests and embedding profiles permit exact reuse.                                                         |
| Opaque attachment IDs into the selected library                                  | Preserves attachment access after export removal and removes the need to serve files from the export.                                                                                                   |
| Conservative replacement matching                                                | File names can be reused and equal text can describe distinct notes. An unresolved match adds owner review but protects existing records and their history.                                             |
| Fresh initialization and explicit first import                                   | Legacy conversion would bind the new data store to obsolete formats and unverified artifacts. The owner selects the authoritative source export.                                                        |

## Failure modes

| Condition                                          | Result                                                                                        |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| Missing, incomplete, or ambiguous export           | The prior library remains available. Uncertain matches appear for review.                     |
| Stale index worker                                 | Reject publication and retain the current generation.                                         |
| Unreadable attachment or failed write              | Abort the import without publishing a partial snapshot.                                       |
| Invalid backup, busy restore, or failed activation | Reject or retry and preserve the previous recoverable library.                                |
| Changed or missing citation source                 | Show the historical citation and indicate the source status.                                  |
| Provider unavailable                               | Local library functions remain available. Inference requires a reachable configured provider. |

## Verification

Synthetic live acceptance covered startup replacement, encoder reuse on recheck, tag review and grounded chat with a local provider, backup and offline restore, and the migration lifecycle. Personal notes and the owner library are excluded from engineering verification. Legacy cleanup requires a separate owner decision on exact targets.
