# ADR-0004 — Automatic Keep startup sync

**Date:** 2026-11-29 (as-built: 2026-11-29)

**Status:** Accepted.

**Scope:** Replaces the explicit first-import decision and frontend library modal from ADR-0003.

## Summary

Every startup checks GOOGLE_KEEP_PATH in the background, including an empty library. A content fingerprint includes normalized notes and attachment bytes, independent of modification times. A fingerprint matching the last successful import skips staging, matching, embedding, and import writes. Content must still be read to establish that it is unchanged; model loading and index validation remain independent. The application opens the saved library immediately and refreshes views when import changes are committed. An unset path disables automatic sync; startup never falls back to a remembered source path.

The Private Library modal and folder toggle are removed. An inline notice reports sync progress, failures, and notes requiring review. Missing or unconfigured exports show setup guidance only when the library is empty; a saved library opens quietly. Pending matches offer the existing update-existing, import-separately, and skip actions. Existing notes remain protected while matches are unresolved.

## Decisions

| Decision                                       | Reason                                                                                       |
| ---------------------------------------------- | -------------------------------------------------------------------------------------------- |
| Automatic first and subsequent imports         | Configuring GOOGLE_KEEP_PATH already selects the startup source.                             |
| Reuse the startup worker and matching pipeline | Existing atomic commits, locks, conflict persistence, and deletion protection remain intact. |
| Inline conflict notification                   | Uncertain matches remain actionable without requiring a settings modal.                      |
| Keep administration and recovery APIs          | Removing frontend controls does not remove backup/restore or explicit API capabilities.      |

## Failure behavior

Missing export files and an unavailable folder preserve the committed library. Imports add or update notes; they never infer deletions from absence. Keep pin state is displayed and filtered, without an app pin mutation route or controls. Existing schema columns remain compatible. Failed sync is reported inline. Conflict resolution failures retain the pending record and display an error. Completed startup sync invalidates cached views even when it finishes before the first status response.

## Verification

Synthetic isolated tests cover automatic first import, subsequent additions and edits, offline preservation, cleared configuration, conflict actions, and notices. Backend regressions cover startup, imports, attachments, recovery, and isolation using disposable synthetic libraries. Frontend tests, build, and lint cover the client contract, with existing warnings. Browser visual verification was not run against the private corpus.

## Plan to as-built

The implementation adds initial-completion query invalidation to handle fast first imports. No matching heuristic or schema changes were needed. The closeout stores the successful fingerprint in existing library metadata only after inference succeeds. Synthetic restart, same-size/same-mtime note and attachment edits, missing/offline sources, and backup/restore checks cover the final import contract. The completed spec and plan are retained in Git history.
