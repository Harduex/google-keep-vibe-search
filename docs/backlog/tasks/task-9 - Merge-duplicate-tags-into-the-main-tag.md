---
id: TASK-9
title: "Automatically merge duplicate tags in the tagging pipeline"
status: Done
labels: [tags, organize]
dependencies: []
ordinal: 6000
created_date: "2026-12-02 20:39"
---

## Description

As a user, I want the tagging pipeline to automatically merge duplicate tags into the main tag so that notes about the same topic stay together without manual cleanup.

For example, "Topic 1" should merge into "Topic" when both represent the same tag. Naming a tag with an existing tag's name should merge it into that tag.

## Acceptance Criteria

- [x] Running the tagging pipeline automatically merges existing duplicates, including numbered variants of the same tag, into the main tag. All associated notes retain that tag, and duplicate tags disappear.
- [x] During pipeline naming, when a tag receives an existing tag's name, its notes automatically join the existing tag without creating a numbered variant.
- [x] Merging requires no separate cleanup action or per-merge user approval.
- [x] Merged tags and note assignments remain correct after reload and repeated merges.
- [x] Distinct tags with meaningful numbers remain separate.

Implemented in [ADR-0007](../../adrs/ADR-0007-automatic-tag-deduplication.md). Numbered variants require topic similarity of at least 0.85 against the final merge target. Verified with synthetic data: 69 affected backend tests, 205 frontend tests, lint, and production build. Full backend verification was interrupted by Windows memory/paging limits.
