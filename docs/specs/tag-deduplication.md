# Automatic tag deduplication

**Date:** 2026-12-02
**Scope:** TASK-9, automatic duplicate merging in the tagging pipeline.

## Contract

Identical generated names share one proposal and union their note assignments instead of receiving numeric suffixes. The surviving proposal keeps its identity and existing vault spelling. A numbered existing tag merges into its existing unnumbered base only when their note-embedding centroids have cosine similarity at least `TAG_MERGE_AUTO` (0.85). Missing, partial, zero, or non-finite evidence leaves the numbered tag alone. Stored merges reuse SQLite tag rename transactions, suppression handling, and undo snapshots. Repeated runs and reloads preserve all assignments.

## Decisions

- D1 (approved): exact names merge automatically; numbered variants require topic similarity. Blind suffix stripping can destroy meaningful numbered tags.
- Use existing note embeddings, not an additional LLM call or a new model.
- Respect excluded tags and staged decisions for semantic numbered merges. Exact naming collisions retain the target proposal identity.
- Keep NDJSON frame types and review controls. Repeated proposal identities update the existing streamed card and pending snapshot.
- No schema changes, new dependencies, separate cleanup endpoint, or processing of the real corpus during development.

## Failure behavior

Stored merges are atomic and undoable. A failed merge leaves assignments unchanged and produces the existing redacted error frame. Insufficient evidence leaves the candidate separate. Existing unrelated semantic consolidation remains outside this change.
