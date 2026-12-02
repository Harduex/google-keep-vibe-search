# Product roadmap

Help users find the right notes, get answers they can trace to those notes, and organize or import their collections with confidence. Keep note processing local, preserve search quality in Bulgarian and English, and protect user-applied tags and source data.

The long-term direction is an AI-capable note-taking app where users create and manage their own notes, with Google Keep as one of its import sources.

Horizons show recommended sequencing. Proposed work is unscheduled. Technical follow-ups and verification carryovers appear below. Actionable tasks and ranked `To Do` order live in [docs/backlog/](backlog/). Lasting decisions live in [ADR-0001](adrs/ADR-0001-document-storage-and-indexing.md), [ADR-0002](adrs/ADR-0002-project-local-runtime-storage.md), [ADR-0003](adrs/ADR-0003-unified-sqlite-private-library.md), [ADR-0004](adrs/ADR-0004-automatic-keep-startup-sync.md), [ADR-0005](adrs/ADR-0005-project-local-library-and-import-progress.md), and [ADR-0006](adrs/ADR-0006-resumable-image-batches.md).

## Now

Active ranked tasks live in [docs/backlog/](backlog/).

## Next

| ID         | Outcome                                                                        | Status and next decision                                                                                                                                                                                                                                                                                  |
| ---------- | ------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| RM-08 (N1) | Create, edit, save and reopen a native note on a fresh install.                | Start with N1a. Saving must work without an import or a running AI model. [Acceptance criteria](#native-notes-milestones) Tasks: TASK-1                                                                                                                                                                   |
| RM-09 (N2) | Find newly written and edited notes alongside imported notes.                  | Start with N2a after N1a. Reuse the existing search engine. [Acceptance criteria](#native-notes-milestones) Tasks: TASK-2                                                                                                                                                                                 |
| RM-02      | Import and manage sources from the UI, including on a fresh install.           | Proposed. Automatic Keep startup sync and inline status/conflict notices shipped in [ADR-0004](adrs/ADR-0004-automatic-keep-startup-sync.md) (old library modal removed); remaining UI controls and migration from `GOOGLE_KEEP_PATH` need review. [Import UI idea](research/imports-ui.md) Tasks: TASK-4 |
| RM-01      | Find better evidence in search and chat with a local Jev-style decision model. | Research spike requested. Establish the current baseline and test local candidates before proposing a product change. [Spike](research/jev-style-search-spike.md) Tasks: TASK-3                                                                                                                           |
| RM-04      | Make text search ready sooner on a cold start.                                 | Proposed. Measure entity indexing and optional CLIP startup costs before selecting a change. [TF-01 and TF-03](#technical-follow-ups) Tasks: TASK-5                                                                                                                                                       |

## Later

| ID           | Outcome                                                                                                        | Status and next decision                                                                                                                                                                                                                                                                                                                           |
| ------------ | -------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| N1b, N2b–N2d | Recover earlier edits, preserve edits on reimport, then extend chat, tagging and related notes across sources. | N1b can begin after native saving. The AI features can ship independently after native search. [Acceptance criteria](#native-notes-milestones)                                                                                                                                                                                                     |
| RM-10 (F1)   | Pin and unpin notes to keep useful notes easy to reach across all sources.                                     | Proposed, unscheduled. Read-only Keep pin display and filtering shipped in [ADR-0004](adrs/ADR-0004-automatic-keep-startup-sync.md); in-app pin/unpin persistence and overrides remain open before implementation.                                                                                                                                 |
| RM-05        | Import Apple Notes, Standard Notes, and plain-text folders.                                                    | Proposed. Depends on RM-02 for in-app access. Verify available export formats and choose which importer to build first. [Importer ideas](research/more-importers.md)                                                                                                                                                                               |
| RM-06        | Retag a selected subset of notes and optionally replace generated tags.                                        | Proposed. Define the tag provenance and preview or undo behavior before designing replacement. [Scoped retagging idea](#scoped-retagging)                                                                                                                                                                                                          |
| RM-07        | Explore the system's tags and related topics through an intuitive, interactive topic graph.                    | Proposed, unscheduled. Visualize tags and their connections; let users explore related topics and open the associated notes. Define connection meaning and navigation before implementation. [Tag exploration ideas](#tag-exploration)                                                                                                             |
| RM-11 (F3)   | Rediscover notes through an adaptive Explore feed across all sources.                                          | Proposed, unscheduled, following F1. Adapt NotesExplorer's recommendation engine to the existing document store and embeddings. Learn from likes, dismissals, and reading activity, with pins as an additional interest signal. Keep liking and pinning distinct, reduce repeats, and support topic-focused exploration and personalization reset. |
| RM-13        | Improve the local agent through AI-led evaluation and optimization.                                            | Proposed, unscheduled research. Use Codex or another AI agent to establish a baseline, exercise the local agent, and iteratively improve prompts, tools, context budgets, and stopping rules. Compare answer/citation quality, task completion, and latency on held-out synthetic scenarios. Tasks: TASK-12                                        |
| RM-14        | Make the existing note connections visualization intuitive and useful for exploring related notes.             | Proposed, unscheduled. User reports the current view is barely usable. Reproduce usability problems with synthetic notes, then redesign and validate navigation and connection clarity. Separate from the tag topic graph in RM-07 and the smoke checks in TASK-8. Tasks: TASK-10                                                                  |
| RM-15        | Start a contextual conversation from a note card and make the agent useful in more workflows.                  | Proposed, unscheduled; brainstorm first. Add a "Chat about this note" entry point with the selected note as context. Decide context scope, conversation placement, and session behavior before implementation; identify other useful chat entry points. Tasks: TASK-11                                                                             |

## Native notes milestones

Keep one backend and one authoritative document store. The editor writes native notes directly to that store. Keep and Markdown importers write the same document format and retain source identity for reimports. The text encoder and note vector index support the features that need them. Saving and reopening a note must work while AI is unavailable.

| ID  | Usable increment                                                                                          | Ready when                                                                                                                                                                                                                                                                                   |
| --- | --------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| N1a | Write the first native note.                                                                              | On a fresh install with no import configured, create a note, edit it, restart the app, and reopen the saved text under the same ID. A failed save leaves the draft available to retry. Tasks: TASK-1                                                                                         |
| N2a | Find a newly written or edited note. Follows N1a.                                                         | Search returns native and imported notes together. After an edit, search finds the revised text under the original ID. One index owns note ID-to-vector alignment and refreshes derived vectors when content, text preparation, or the model changes. Tasks: TASK-2                          |
| N1b | Restore an earlier edit and safely edit imported notes. Follows N1a and can proceed independently of N2a. | Restore a prior revision under the same note ID. Reimporting preserves app edits, tags, pin choices and references. Before enabling edits on imported notes, decide how to resolve concurrent source and app edits. The proposed default is to keep the local edit and surface the conflict. |
| N2b | Ask questions across sources. Follows N2a.                                                                | A chat answer can cite native and imported notes together. Each citation opens the intended note even after an edit or index rebuild.                                                                                                                                                        |
| N2c | Organize a mixed collection. Follows N2a.                                                                 | Organize can propose a tag for a group containing both native and imported notes. Approving it updates the intended IDs, including when some notes have no text vector.                                                                                                                      |
| N2d | Find notes related to an open note. Follows N2a.                                                          | Opening a native or imported note can surface related notes from either source using the existing index. This can ship independently of the tag exploration work in RM-07.                                                                                                                   |

## Delivered

- **RM-12:** Unified isolated SQLite database for user storage with versioned up/down migrations, automatic Keep startup sync, project-local runtime storage, and synthetic verification ([ADR-0003](adrs/ADR-0003-unified-sqlite-private-library.md), [ADR-0004](adrs/ADR-0004-automatic-keep-startup-sync.md), [ADR-0005](adrs/ADR-0005-project-local-library-and-import-progress.md); [scope and acceptance criteria](#unified-user-storage)). Legacy cleanup (`P6`) remains a separate owner operation.
- **RM-03:** Saved chat citations and `context_notes` are restored in `loadSession` (`useChat.ts`) per [ADR-0003](adrs/ADR-0003-unified-sqlite-private-library.md).
- Tag chips filter the unified Notes list, and the Organize tag manager opens and previews notes for a tag.
- Categorization reruns use proposal identities, deduplicate streamed names, and preserve reused vault-tag spelling.
- Resolved technical follow-ups: `TF-02` (chunk embeddings rebuild from `VectorStore` in `chunking_service.py`), `TF-04` (`_is_cache_valid()` replaced by `_try_load_from_sqlite()` in `entity_service.py`), and `TF-05` (covered by `RM-03`).

## Technical follow-ups

These entries preserve unfinished work from retired plans. They are unscheduled and require current verification before implementation. Historical measurements remain in Git history.

| ID    | Origin          | Follow-up and next check                                                                                                                                                                                                                                                           |
| ----- | --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| TF-01 | T40             | `EntityService` is wired into `lifespan.py` with SQLite; measure cold-start entity indexing cost to support RM-04. Tasks: TASK-5                                                                                                                                                   |
| TF-03 | T40             | Measure optional CLIP initialization and decide whether text readiness can precede it. Supports RM-04. Tasks: TASK-5                                                                                                                                                               |
| TF-06 | T31             | Check and remove inert utility-class strings in `LoadingScreen.tsx` when touching that component.                                                                                                                                                                                  |
| TF-07 | T10             | Consolidate tagging diagnostics into named logging with centralized redaction. Review ad-hoc prints and failure-log writes using synthetic inputs. Tasks: TASK-7                                                                                                                   |
| TF-08 | T09             | Verify callers of the organize action `merge` and remove that literal if the client no longer emits it.                                                                                                                                                                            |
| TF-09 | T02             | Verify the hosted CI result for the original bootstrap work. The retired plan carried this as unverified. Local cleanup provides no new CI evidence.                                                                                                                               |
| TF-10 | Notes-tab merge | Run the outstanding UI sanity pass with synthetic notes. Check browse/search transitions, sorting, filters, bulk tag/export, 3D focus, Organize navigation, and image-search navigation. Tasks: TASK-8                                                                             |
| TF-11 | 3D redesign     | Run the outstanding WebGL smoke check with a synthetic corpus, including a 20k-point case. Check picking, filtering, ghosts, legend isolation, edge labels, multi-hop navigation, and theme switching. Tasks: TASK-8                                                               |
| TF-12 | RM-02           | Decide retention and garbage collection for unreferenced attachment hashes when app-managed attachment storage is designed. Preserve attachments through soft deletion and restoration.                                                                                            |
| TF-13 | Image embedding | Implemented: 32-image CLIP batches, per-batch saves/restart reuse, and progress counters. Synthetic verification complete; owner verification pending. [ADR-0006](adrs/ADR-0006-resumable-image-batches.md). Profile CPU decoding and SQLite reads if they still limit throughput. |

## Ideas retained from the storage proposal

These entries preserve the retired proposal's unselected capabilities. Original estimates remain in Git history. Check existing behavior and validate the user need before promoting an idea into a planned initiative.

| ID    | Idea                                                               | Next decision                                                                          |
| ----- | ------------------------------------------------------------------ | -------------------------------------------------------------------------------------- |
| PI-01 | Watch source folders and import changes automatically.             | Define scheduling, complete-snapshot detection, and failure recovery.                  |
| PI-02 | Extend tag and date scoping across search and chat.                | Review existing filters and identify remaining user-visible gaps.                      |
| PI-03 | Incrementally tag newly imported notes.                            | Evaluate existing centroid assignment against RM-06 scope and provenance requirements. |
| PI-04 | Export app tags into a Keep-shaped export or Markdown frontmatter. | Define explicit export and conflict handling that protect original sources.            |
| PI-05 | Show a digest of newly added or edited notes.                      | Define how import history and timestamps select changes.                               |
| PI-06 | Surface duplicate and near-duplicate notes in Organize.            | Evaluate thresholds and the user's review workflow.                                    |
| PI-07 | Save searches and apply tag rules during import.                   | Define persisted filters, provenance, and reversible application.                      |

## Backlog details

### Unified user storage

[As-built architecture](adrs/ADR-0003-unified-sqlite-private-library.md)

RM-12 consolidates the user library into one SQLite database. Owner acceptance starts with a fresh library and a backed-up Keep export. Legacy conversion is outside scope.

| Area               | Acceptance criterion                                                                                                                                                                                                                                       |
| ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Authoritative data | Store notes, source metadata, tags and assignments, exclusions, pin states, user preferences, chat sessions and messages, citations, import history, and pending AI proposals and review decisions in SQLite.                                              |
| Derived data       | Store note, chunk, image, and tagging embeddings plus entity indexes and categorization state in the same database. Record model, text-preparation, dimension, and content identity needed to reuse or invalidate derived data safely.                     |
| Attachments        | Import image and other note attachments into the database. Imported notes and attachments remain usable when the original export folder is unavailable.                                                                                                    |
| Isolation          | Give the user library an explicit storage location independent of source exports and runtime installation files. All persistent user-related reads and writes use this database. In-memory indexes can be reconstructed from it.                           |
| Initial schema     | Initialize an empty database through a numbered init migration, such as `0001_init`, with paired up/down operations and recorded schema versions. Fresh startup applies the initial schema reliably.                                                       |
| Schema evolution   | Provide explicit upgrade, downgrade, and status operations with ordered versions and transactional behavior where SQLite supports it. Verify init up, init down, and init up again against disposable test databases, including failed migration handling. |
| Functional parity  | Preserve incremental imports and embedding reuse, tag operations, chat sessions and citations, and attachment access through the unified store. Validate these flows using synthetic data.                                                                 |
| Backup and reset   | Provide a consistent database backup/restore workflow. The owner will reimport from an existing backup for this reset. Destructive schema downgrades and library resets are explicit operations.                                                           |

Runtime packages and downloaded model weights belong to installation storage.

RM-12 follow-ups:

- **P6** Optional legacy cleanup: confirm a restorable owner backup and review exact targets before any deletion. Personal-data cleanup is outside engineering acceptance.
- **L4-6** Reset mounted chat state after restoring a replacement library.

  Tasks: TASK-6

### Scoped retagging

RM-06 covers categorization of newly imported notes, a filtered subset, or an explicit selection, with add and replace modes.

| Decision              | Question to settle                                                                                                      |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| Tag provenance        | Does replace clear every tag or only generated assignments? Preserve user tags and imported Keep labels.                |
| Reversibility         | Define preview and undo before allowing replacement. The current one-generation backup has no user-facing restore flow. |
| Incremental reuse     | Evaluate the existing centroid-based assignment path for untagged notes before adding a separate mechanism.             |
| UI scope              | Decide whether selection starts from Notes or a scope control in Organize.                                              |
| Adjacent capabilities | Consider near-synonym tag deduplication and grouping tags by generation run once provenance is available.               |

### Tag exploration

RM-07 proposes an interactive topic graph built from the tags created in the system, building on the shipped in-place tag filtering and Organize previews. Users can select a tag, explore connected topics, and open the associated notes. Keep exploration intuitive as the number of tags grows. Evaluate co-occurring tags, subtopics, shared entities, and semantic neighbors to decide what connections represent.

| Decision        | Question to settle                                                                     |
| --------------- | -------------------------------------------------------------------------------------- |
| Navigation      | Do related tags narrow Notes in place or open a focused view?                          |
| Combining tags  | Define AND/OR behavior and how tag exploration composes with an active search.         |
| Evidence        | Check existing tag samples and note connections before adding a tag co-occurrence API. |
| Graph usability | Define clear connection labels, topic focus, and navigation for large tag collections. |
