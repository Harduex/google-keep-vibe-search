# ADR-0001 — Document storage and incremental indexing

Recorded 2026-11-28 against implementation at `7b469b4`.

**Status** Superseded for user storage and derived persistence by [ADR-0003](ADR-0003-unified-sqlite-private-library.md).

**Scope** Document identity, source imports, persistence, and incremental indexing for maintainers of the local notes application.

## Decision

Source adapters produce a shared document model. SQLite stores documents, tag relationships, import history, and index state. Memory-mapped NumPy files store vectors keyed by content hashes. This supports incremental imports from Keep and Markdown without adding a database service. The application serves one local user through a loopback deployment. Notes and derived indexes require the privacy protections in the project instructions.

## Architecture

```text
┌──────────────────────────────────────────────────┐
│ « SOURCE ADAPTERS »                              │
│ reused Keep and Markdown importers [Python]      │
│ reused SourceDoc and ScanResult contracts        │
└─────────────────────────┬────────────────────────┘
                          │ passes normalized
                          │ documents to [Python]
                          ▼
┌──────────────────────────────────────────────────┐
│ « INGESTION AND STORAGE »                        │
│ reused IngestService and ChangeSet [Python]      │
│ reused documents, tags, doc_tags [SQLite]        │
│ reused imports and index_state [SQLite]          │
│ reused VectorStore matrices and row maps [NumPy] │
└──────────────────────────────────────────────────┘
```

The diagram describes the existing source-to-storage boundary.

## Contract

- `SourceDoc` carries `external_id`, title, body, timestamps, labels, attachments, and source-specific `extra`. `Document` adds `id`, `source_key`, `content_hash`, and `deleted_at`.
- `stable_id(source_key, external_id)` prefixes the source key to the first 16 hexadecimal characters of a 16-byte BLAKE2s digest of the external ID. Content changes preserve references when the external ID remains stable.
- `content_hash(title, body)` hashes `title + "\n" + body` with a 16-byte BLAKE2s digest. Equal title and body values share a vector key.
- Importers expose `key`, `detect`, and `read`. Structured scans report documents and skip reasons. Registered formats are `keep-takeout` and `markdown-dir`.
- `IngestService.ingest(source_key, importer_key, path, dry_run)` returns added, updated, removed, and unchanged buckets. A dry run computes the diff without applying it.
- A live document absent from a later source snapshot is soft-deleted and its tag relationships survive. Restoring identical content is reported as added. A changed hash is reported as updated.
- SQLite uses WAL, foreign keys, an in-process write lock, and thread-local connections. `VectorStore` maintains a float32 matrix and a separate hash-to-row map.

See [the domain model](../../app/domain/model.py), [importer protocol](../../app/importers/base.py), [ingestion](../../app/ingest.py), [SQLite schema](../../app/store/sqlite.py), and [vector storage](../../app/store/vectors.py).

## Import flow

1. Scan and normalize source documents, recording skip reasons.
2. Derive IDs and hashes, then compare with live and soft-deleted rows for that source.
3. Return the dry-run preview or upsert incoming documents and soft-delete missing documents in one SQLite transaction.
4. Embed unique added or updated hashes absent from the vector store, then write their vectors.

## Reasons and consequences

| Decision                       | Reason and consequence                                                                                                                           |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| SQLite for structured state    | Transactions and indexed relationships support repeat imports in one local file. Schema and data migrations remain application responsibilities. |
| Separate identity from content | Text edits preserve references when the external ID stays stable. Importer identity choices determine rename behavior.                           |
| Content-addressed vectors      | Unchanged content reuses embeddings. Each index needs appropriate model and dimension bookkeeping.                                               |
| Memory-mapped vector files     | The OS can page matrix rows into memory. SQLite rows and vector files have separate persistence boundaries.                                      |

| Alternative                                             | Tradeoff behind the decision                                                                                                        |
| ------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| Reparse exports and rebuild embeddings for every change | Whole-corpus work makes small updates expensive.                                                                                    |
| Extend JSON sidecars into the document database         | Cross-file writes complicate transactions, relationships, and import history.                                                       |
| Store vector payloads in SQLite                         | The selected memory-mapped representation supports direct array operations and keeps document schema independent of vector storage. |

## Plan and as-built differences

| Proposal                             | Current implementation                                                                           | Consequence                                                             |
| ------------------------------------ | ------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------- |
| Replace tag JSON sidecars completely | `NoteService` still loads and writes tag and exclusion sidecars alongside SQLite tag facilities. | Full tag-storage consolidation remains unfinished.                      |
| Separate restored bucket             | `ChangeSet` exposes added, updated, removed, and unchanged.                                      | Restorations use existing buckets according to hash and deletion state. |
| Uniform incremental indexes          | Chunk and entity services retain legacy initialization paths.                                    | TF-01 and TF-02 in the roadmap preserve this migration work.            |
| Identity survives export renames     | Keep uses JSON basenames and Markdown uses relative paths as external IDs.                       | A source rename changes identity and can strand existing references.    |

## Failure boundaries

| When                                           | Where                  | Result                                                                                                          |
| ---------------------------------------------- | ---------------------- | --------------------------------------------------------------------------------------------------------------- |
| Keep JSON is malformed or trashed              | Keep importer          | The scan reports a skip reason. Skipped documents are absent from the incoming snapshot.                        |
| A previously live document is absent           | Change-set calculation | The document is soft-deleted and stored tags remain. Review dry-run counts before applying a changed snapshot.  |
| Embedding fails or returns the wrong row count | Embedding phase        | The import fails after document changes commit. Document and vector state require separate recovery assessment. |
| A source external ID changes                   | Identity mapping       | The old ID becomes absent and a new document is added. References remain attached to the old ID.                |

## Operational limits

Tag caches, source-bound image serving, and separate document/vector commits remain part of the running system. Import UI, native editing, and reimport conflict rules are roadmap work. Contract tests use synthetic data and stubbed models.

See [store tests](../../tests/test_store.py), [import tests](../../tests/test_importers.py), [ingestion tests](../../tests/test_ingest.py), and the [roadmap](../ROADMAP.md).
