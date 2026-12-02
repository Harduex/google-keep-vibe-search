# Documentation

The [roadmap](ROADMAP.md) owns product priorities, proposed work, and technical follow-ups. Accepted decisions are recorded in [ADR-0001](adrs/ADR-0001-document-storage-and-indexing.md), [ADR-0002](adrs/ADR-0002-project-local-runtime-storage.md), [ADR-0003](adrs/ADR-0003-unified-sqlite-private-library.md), [ADR-0004](adrs/ADR-0004-automatic-keep-startup-sync.md), [ADR-0005](adrs/ADR-0005-project-local-library-and-import-progress.md), and [ADR-0006](adrs/ADR-0006-resumable-image-batches.md). [The root README](../README.md) carries setup and development commands.

## Evolving Harness lifecycle

| Phase                                    | Location                           | Retention                                                                                                           |
| ---------------------------------------- | ---------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Research and brainstorm                  | `docs/research/<feature>.md`       | Keep open questions and evidence while the work is undecided or active.                                             |
| Approved design                          | `docs/specs/<feature>.md`          | Commit before implementation and reconcile with the shipped result before retirement.                               |
| Plan, build, simplify, review, and break | `docs/loop/<feature>/`             | Keep the active checkpoint, contract, and ordered task slices. Delete completed slices in their completion commits. |
| Land                                     | `docs/adrs/ADR-NNNN-<decision>.md` | Preserve lasting as-built decisions. Retire closed research, specs, and execution state in the ADR or drop commit.  |

Create a feature's spec and loop files when that phase begins. Each active feature has one continuation checkpoint advertised from `AGENTS.md`. The build loop initializes its execution state and ignored `.loop/<feature>/` journal through the available skill tooling. Preserve the selected gated or autonomous run mode and provisional rulings in that feature's state.

The [roadmap](ROADMAP.md) owns product direction, horizons, and proposed work, while [docs/backlog/](backlog/) is the local task folder (Backlog.md format) for actionable tasks and ranked `To Do` order. Fold concise ideas into roadmap entries and retain research files when their evidence or technical detail needs a separate home. Each retained proposal links to its roadmap ID.

## Supporting research

Automatic tag deduplication is recorded in [ADR-0007](adrs/ADR-0007-automatic-tag-deduplication.md).

- [Source import UI](research/imports-ui.md) — RM-02.
- [Additional import formats](research/more-importers.md) — RM-05.
- [Local Jev-style search decisions](research/jev-style-search-spike.md) — RM-01.

## Paper trail

1. Commit pre-build research, design, test plans, and implementation plans in planning commits.
2. Fold later artifact edits into the associated planning commit with fixup or squash commits and non-interactive autosquash.
3. At closure, move unfinished work to the roadmap and lasting decisions to an ADR. Keep outstanding verification explicitly open.
4. Delete completed artifacts in the ADR commit or a drop commit whose message records their retention in Git history.
5. Integrate the branch with a merge that retains both artifact creation and removal commits.

Recover retired material by finding its deleting commit with `git log --diff-filter=D -- <path>`, then reading it with `git show <deletion-sha>^:<path>`.

Accepted ADRs retain their decision record. A later design change gets a new ADR, and the old status points to its successor.
