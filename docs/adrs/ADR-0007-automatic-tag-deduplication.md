# ADR-0007 — Automatic tag deduplication

**Date:** 2026-12-02 (as-built: 2026-12-02)

**Status:** Accepted.

**Scope:** TASK-9, duplicate tag naming, stored assignments, and streamed proposal persistence.

## Summary

Identical generated tag names combine into one proposal with the target's spelling and identity. The proposal retains the union of its notes through final classification, within the existing per-note tag cap. Both the review UI and pending storage update that identity instead of appending another card. Updates to a growing merged proposal persist immediately so disconnecting does not restore an older version.

At pipeline entry, a stored tag with a trailing integer can merge into its existing base when their note-embedding centroids have cosine similarity at least `TAG_MERGE_AUTO` (0.85). Each source must qualify against its final target; similarity between adjacent names cannot justify a chain. A base can contain meaningful numbers itself. Missing, partial, zero, or non-finite evidence leaves the candidate separate. Excluded tags and staged decisions protect semantic merge candidates.

Stored merges reuse SQLite's tag rename and suppression handling in one transaction with one undo snapshot. Pending proposals referring to removed names are retired while unrelated proposals and staged decisions survive. Completed manifests are invalidated to prevent removed names from returning. The next run rebuilds the manifest; an incremental request falls back to full categorization when needed. The UI refreshes cached tag and note data when the stream settles, including cancellation or error.

## Verification

69 affected backend tests pass. Synthetic regressions cover exact naming collisions, final assignment preservation with competing tags, similarity chains, missing or invalid evidence, staged and excluded tags, full and incremental runs, reopening SQLite, repeated merges, undo, transactional rollback, stale pending proposals, cancellation, and visible tag refresh. The full frontend suite has 205 passing tests; the production build and frontend lint pass. Full backend verification was interrupted after Windows memory/paging exhaustion during concurrent checks. No real notes, exports, cache contents, or private logs were inspected or processed during development.

## Tradeoffs

Topic similarity is a conservative heuristic, not proof that a number is a collision suffix. Blind number stripping is rejected because meaningful numbered topics can be distinct. Reusing the existing vectors avoids another model or LLM call. Invalidating a manifest costs naming work on the next full run but prevents stale names from recreating duplicates without a schema migration. Completed design and execution artifacts remain in Git history.
