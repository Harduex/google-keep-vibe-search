-- RM-12 initial unified SQLite library schema (D1-D6).
-- Sole definition of schema creation; paired with 0001_init.down.sql.

-- Library-level metadata & monotonic corpus generation counter.
CREATE TABLE library_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT INTO library_meta (key, value, updated_at)
VALUES ('corpus_generation', '0', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

-- D1: Logical sources, documents, observed filenames, per-note user state, imports & conflicts.
CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    importer_key TEXT NOT NULL,
    label TEXT NOT NULL,
    last_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_checked_at TEXT,
    last_successful_import_id INTEGER
);

CREATE TABLE documents (
    id TEXT PRIMARY KEY,
    source_key TEXT NOT NULL REFERENCES sources(id),
    external_id TEXT NOT NULL,
    source_native_id TEXT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT,
    created_usec INTEGER,
    edited_at TEXT,
    edited_usec INTEGER,
    labels_json TEXT NOT NULL DEFAULT '[]',
    attachments_json TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    content_hash TEXT NOT NULL,
    metadata_hash TEXT NOT NULL DEFAULT '',
    attachments_hash TEXT NOT NULL DEFAULT '',
    deleted_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_documents_source ON documents(source_key);
CREATE INDEX idx_documents_source_external ON documents(source_key, external_id);
CREATE UNIQUE INDEX idx_documents_source_native_id
    ON documents(source_key, source_native_id)
    WHERE source_native_id IS NOT NULL;
CREATE INDEX idx_documents_hash ON documents(content_hash);
CREATE INDEX idx_documents_deleted ON documents(deleted_at);

CREATE TABLE document_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    source_key TEXT NOT NULL REFERENCES sources(id),
    observed_filename TEXT NOT NULL,
    first_seen_import_id INTEGER,
    last_seen_import_id INTEGER,
    UNIQUE(source_key, doc_id, observed_filename)
);
CREATE INDEX idx_doc_observations_source_file
    ON document_observations(source_key, observed_filename);

CREATE TABLE document_user_state (
    doc_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    pinned_override INTEGER CHECK (pinned_override IN (0, 1) OR pinned_override IS NULL),
    updated_at TEXT NOT NULL
);

CREATE TABLE imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key TEXT NOT NULL REFERENCES sources(id),
    importer_key TEXT NOT NULL DEFAULT 'keep-takeout',
    status TEXT NOT NULL DEFAULT 'committed',
    trigger TEXT NOT NULL DEFAULT 'manual',
    source_path_digest TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    added INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    metadata_updated INTEGER NOT NULL DEFAULT 0,
    attachments_updated INTEGER NOT NULL DEFAULT 0,
    removed INTEGER NOT NULL DEFAULT 0,
    unchanged INTEGER NOT NULL DEFAULT 0,
    restored INTEGER NOT NULL DEFAULT 0,
    ambiguous INTEGER NOT NULL DEFAULT 0,
    error_category TEXT
);
CREATE INDEX idx_imports_source ON imports(source_key, id DESC);

CREATE TABLE import_conflicts (
    id TEXT PRIMARY KEY,
    import_id INTEGER NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    source_key TEXT NOT NULL REFERENCES sources(id),
    status TEXT NOT NULL DEFAULT 'pending',
    incoming_external_id TEXT NOT NULL,
    incoming_payload_json TEXT NOT NULL,
    candidate_doc_ids_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    resolved_doc_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX idx_import_conflicts_status ON import_conflicts(status, created_at DESC);

-- D2: Deduplicated attachment bytes and per-document attachment metadata.
CREATE TABLE attachment_payloads (
    digest TEXT PRIMARY KEY,
    byte_size INTEGER NOT NULL,
    content BLOB NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE document_attachments (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    original_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    payload_digest TEXT NOT NULL REFERENCES attachment_payloads(digest),
    created_at TEXT NOT NULL,
    UNIQUE(doc_id, ordinal)
);
CREATE INDEX idx_doc_attachments_doc ON document_attachments(doc_id);
CREATE INDEX idx_doc_attachments_digest ON document_attachments(payload_digest);

-- D3: Tags, provenance, manual suppressions, undo snapshots, categorization runs & proposals.
CREATE TABLE tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    is_excluded INTEGER NOT NULL DEFAULT 0 CHECK (is_excluded IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE doc_tags (
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    provenance TEXT NOT NULL DEFAULT 'manual',
    proposal_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (doc_id, tag_id)
);
CREATE INDEX idx_doc_tags_tag ON doc_tags(tag_id);

CREATE TABLE doc_tag_suppressions (
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tag_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (doc_id, tag_name)
);

CREATE TABLE tag_undo_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reason TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE categorization_runs (
    id TEXT PRIMARY KEY,
    granularity TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    corpus_generation INTEGER NOT NULL DEFAULT 0,
    model_id TEXT,
    params_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE categorization_clusters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES categorization_runs(id) ON DELETE CASCADE,
    cluster_key TEXT NOT NULL,
    tag_name TEXT NOT NULL,
    member_doc_ids_json TEXT NOT NULL,
    centroid BLOB,
    centroid_dim INTEGER,
    note_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE(run_id, cluster_key)
);

CREATE TABLE tag_proposals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES categorization_runs(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    proposal_type TEXT NOT NULL DEFAULT 'classic',
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    staged_action TEXT,
    staged_new_name TEXT,
    staged_merge_target TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_tag_proposals_status ON tag_proposals(status, ordinal);

CREATE TABLE proposal_decisions (
    idempotency_key TEXT PRIMARY KEY,
    run_id TEXT REFERENCES categorization_runs(id) ON DELETE SET NULL,
    applied_at TEXT NOT NULL,
    result_json TEXT NOT NULL
);

-- D4: Chat sessions, ordered messages, citations, and session context.
CREATE TABLE chat_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE chat_messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'complete',
    created_at TEXT NOT NULL,
    UNIQUE(session_id, ordinal)
);
CREATE INDEX idx_chat_messages_session ON chat_messages(session_id, ordinal);

CREATE TABLE chat_session_context (
    session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    message_id TEXT NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    cited_content_hash TEXT NOT NULL,
    note_title_snapshot TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_id, message_id, ordinal)
);

CREATE TABLE message_citations (
    message_id TEXT NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
    display_ordinal INTEGER NOT NULL,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    cited_content_hash TEXT NOT NULL,
    chunk_locator TEXT,
    note_title_snapshot TEXT NOT NULL DEFAULT '',
    verification_json TEXT,
    PRIMARY KEY (message_id, display_ordinal)
);
CREATE INDEX idx_message_citations_doc ON message_citations(doc_id);

-- D5: Derived vectors, profiles, reference tracking, chunks, entities, and index state.
CREATE TABLE embedding_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purpose TEXT NOT NULL,
    model_id TEXT NOT NULL,
    model_revision TEXT NOT NULL DEFAULT '',
    preprocessing_version TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    representation TEXT NOT NULL DEFAULT 'float32',
    created_at TEXT NOT NULL,
    UNIQUE(purpose, model_id, model_revision, preprocessing_version, dimension, representation)
);

CREATE TABLE vectors (
    profile_id INTEGER NOT NULL REFERENCES embedding_profiles(id) ON DELETE CASCADE,
    input_digest TEXT NOT NULL,
    vector BLOB NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, input_digest)
);

CREATE TABLE vector_refs (
    profile_id INTEGER NOT NULL REFERENCES embedding_profiles(id) ON DELETE CASCADE,
    owner_type TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    corpus_generation INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_id, owner_type, owner_id),
    FOREIGN KEY (profile_id, input_digest) REFERENCES vectors(profile_id, input_digest) ON DELETE CASCADE
);
CREATE INDEX idx_vector_refs_digest ON vector_refs(profile_id, input_digest);

CREATE TABLE document_chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    chunking_version TEXT NOT NULL,
    start_offset INTEGER NOT NULL DEFAULT 0,
    end_offset INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL,
    text_digest TEXT NOT NULL,
    UNIQUE(doc_id, chunking_version, chunk_index)
);
CREATE INDEX idx_document_chunks_doc ON document_chunks(doc_id);

CREATE TABLE entity_canonicals (
    canonical TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    corpus_generation INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE entity_aliases (
    surface_lower TEXT PRIMARY KEY,
    canonical TEXT NOT NULL REFERENCES entity_canonicals(canonical) ON DELETE CASCADE,
    corpus_generation INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE entity_mentions (
    canonical TEXT NOT NULL REFERENCES entity_canonicals(canonical) ON DELETE CASCADE,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    PRIMARY KEY (canonical, doc_id)
);
CREATE INDEX idx_entity_mentions_doc ON entity_mentions(doc_id);

CREATE TABLE index_state (
    name TEXT PRIMARY KEY,
    index_version INTEGER NOT NULL DEFAULT 1,
    profile_id INTEGER REFERENCES embedding_profiles(id) ON DELETE SET NULL,
    corpus_generation INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ready',
    content_hash TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

-- D6: Typed, allowlisted user preferences.
CREATE TABLE user_preferences (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
