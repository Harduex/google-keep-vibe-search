# Tag deduplication implementation plan

**Goal:** Complete TASK-9 using approved D1.
**Spec:** [tag-deduplication](../../specs/tag-deduplication.md).
**Architecture:** Reuse SQLite renaming and existing embedding snapshots. Coalesce identical label names before streaming and final assignment.
**Tech stack:** Python, SQLite, React/TypeScript, existing pytest/Vitest helpers.

## Constraints and review focus

Use only synthetic fixtures and isolated test caches/libraries. Preserve assignments, target proposal identity, vault spelling, undo, staged decisions, and meaningful numbered tags. Skip unavailable or invalid embedding evidence. Keep persisted streaming snapshots free of duplicate identities.

## Tasks

- [ ] Add failing tests for exact-name coalescing, streamed card updates, and persistence.
- [ ] Replace suffix creation with coalescing; upsert streamed proposals by identity in frontend and pending persistence.
- [ ] Add failing tests for numbered stored duplicates, dissimilar numbers, missing evidence, exclusions/locks, repeated runs, reload, and undo.
- [ ] Merge verified stored duplicates transactionally at pipeline entry; canonicalize reused manifest names.
- [ ] Run affected tests, full suites, formatting, typecheck, and build. Review the final diff.
- [ ] Close TASK-9, preserve lasting decisions in an ADR, retire completed planning artifacts after local commits.

## Checkpoint

D1 approved. Clean starting tree on master. Implementation runs inline. No real notes, cache files, exports, or logs inspected. Planning artifacts created; regression tests next.
