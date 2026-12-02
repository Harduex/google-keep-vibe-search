---
id: TASK-9
title: 'Automatically merge duplicate tags in the tagging pipeline'
status: Backlog
labels: [tags, organize]
dependencies: []
ordinal: 6000
created_date: '2026-12-02 20:39'
---

## Description

As a user, I want the tagging pipeline to automatically merge duplicate tags into the main tag so that notes about the same topic stay together without manual cleanup.

For example, "Topic 1" should merge into "Topic" when both represent the same tag. Naming a tag with an existing tag's name should merge it into that tag.

## Acceptance Criteria

- [ ] Running the tagging pipeline automatically merges existing duplicates, including numbered variants of the same tag, into the main tag. All associated notes retain that tag, and duplicate tags disappear.
- [ ] During pipeline naming, when a tag receives an existing tag's name, its notes automatically join the existing tag without creating a numbered variant.
- [ ] Merging requires no separate cleanup action or per-merge user approval.
- [ ] Merged tags and note assignments remain correct after reload and repeated merges.
- [ ] Distinct tags with meaningful numbers remain separate.
