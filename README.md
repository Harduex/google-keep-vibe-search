# Google Keep Vibe Search

A semantic search and AI chat assistant for your Google Keep notes export. Search by meaning, ask questions across your entire note collection, and surface connections you didn't know existed.

## Features

- **Semantic Search** — Find notes by meaning, not keyword. Powered by `sentence-transformers`.
- **AI Chat with Citations** — Ask questions about your notes; the LLM answers using retrieved context and cites sources as `[Note #N]`.
- **Chat Sessions** — Conversations persist across page reloads. Create, rename, and delete sessions from the sidebar.
- **Multi-Signal RAG** — Retrieval uses your latest message, recent context, and continuity boosting to handle follow-up questions naturally.
- **Note Chunking** — Long notes are split into chunks for higher-precision retrieval with large collections (2000+ notes).
- **Image Search** — Find notes by image content using OpenAI CLIP embeddings (optional).
- **Tag Management** — Assign tags to notes, rename tags inline, merge tags together, remove tags globally, and filter or exclude tags from search results.
- **AI-Powered Categorization** — Automatically discover and organize notes into meaningful categories using AI topic detection. Review, approve, rename, merge, or reject proposals before applying.
- **Tag Manager Dashboard** — Centralized tag management in the Organize tab. View all tags with note counts, rename, merge, or remove them.
- **Clustering & 3D Visualization** — Group notes into semantic clusters and explore them in an interactive 3D scatter plot.
- **Any OpenAI-Compatible LLM** — Works with Ollama, LM Studio, OpenAI, Anthropic (via proxy), or any `/v1/chat/completions` endpoint.

---

## Quick Start

### Prerequisites

- [uv](https://docs.astral.sh/uv/) (downloads an app-local Python 3.10+ when needed)
- Node.js 20.19+ and npm, available on PATH
- Git
- A [Google Takeout](https://takeout.google.com/) export with Keep selected
- An LLM endpoint (Ollama recommended for local use)

### 1. Export your Google Keep notes

1. Go to [Google Takeout](https://takeout.google.com/)
2. Select only **Keep**
3. Download and extract the ZIP file

### 2. Run the setup script

**Linux / macOS:**

```bash
make setup
```

**Windows (PowerShell):**

```powershell
.\scripts\setup.ps1
```

This creates a Python virtual environment via `uv`, installs all dependencies, installs frontend packages, copies `.env.example` → `.env` on first run, and installs the pre-commit git hooks.

For a machine without an NVIDIA GPU, use `./scripts/setup.sh --no-group gpu --group cpu`
on Linux or `.\scripts\setup.ps1 -Cpu` on Windows.

### 3. Edit `.env`

Open `.env` and set at minimum:

```env
GOOGLE_KEEP_PATH=/home/user/Takeout/Keep   # or C:\Users\user\Takeout\Keep on Windows
LLM_MODEL=llama3                            # model name available in your LLM provider
```

See [Configuration](#configuration) for all options.

### 4. Start the development servers

**Linux / macOS:**

```bash
make dev
```

**Windows (PowerShell):**

```powershell
.\scripts\dev.ps1
```

| Service  | URL                        |
| -------- | -------------------------- |
| Frontend | http://localhost:5173      |
| Backend  | http://localhost:8000      |
| API docs | http://localhost:8000/docs |

### Local storage

The setup and dev commands keep app-managed storage inside this checkout:

| Directory                          | Contents                                                                 |
| ---------------------------------- | ------------------------------------------------------------------------ |
| `.venv/`                           | Python environment and installed packages                                |
| `client/node_modules/`             | Frontend dependencies                                                    |
| `.runtime/python/`                 | Python versions downloaded by uv                                         |
| `.runtime/models/`                 | Embedding, reranking, verification and optional CLIP models              |
| `.runtime/` (other subdirectories) | Package/tool caches and temporary files                                  |
| `.runtime/library/`                | SQLite library: notes, attachments, vectors, tags, chats and preferences |
| `cache/`                           | Legacy cache artifacts, unless `CACHE_DIR` overrides it                  |

Storage settings apply to the launched processes; Windows scripts restore the
caller's environment afterward. Neither platform changes global configuration or
installs Node through nvm. Select your Node version before running the commands.
Keep exports remain at `GOOGLE_KEEP_PATH`. LLM providers are separate services:
their models and storage remain wherever the provider manages them.

Existing global caches are neither migrated nor deleted. Models may therefore be
downloaded again into `.runtime/`. An existing `.venv` can still refer to an older,
external Python; setup does not deliberately delete environments or user data.
Environments are specific to their OS; Windows and Linux need separate checkouts.

The shared storage paths are in `app/runtime-paths.env`. Python applies them before
importing app dependencies, including when the backend is launched directly. For
manual **tool** commands, load them first in the current shell:

```bash
source scripts/runtime.sh
# uv, npm and git commands now inherit the project-local cache paths
```

```powershell
. .\scripts\runtime.ps1
Invoke-ProjectRuntime { uv run --no-sync pytest }
```

Make recipes load these paths automatically. Tools run outside these entry points
(including Git hooks launched by an IDE) can still use their own default caches.
System uv, Node, Git, GPU drivers and OS-managed files remain outside this checkout;
this configures storage rather than providing an OS sandbox.

Runtime directories, secrets, database/vector files, common export directories,
backups and diagnostic output are ignored by Git. Synthetic fixtures and sanitized
`.env.example` remain versioned. Git exclusions do not remove files already tracked
and cannot detect private data copied into arbitrary source files. Avoid putting
note text or prompts in logs, including ignored logs.

---

## LLM Providers

Set `LLM_API_BASE_URL` and `LLM_MODEL` in your `.env` to point at any OpenAI-compatible endpoint.

| Provider         | `LLM_API_BASE_URL`          | `LLM_API_KEY`   |
| ---------------- | --------------------------- | --------------- |
| Ollama (default) | `http://localhost:11434`    | _(empty)_       |
| LM Studio        | `http://localhost:1234/v1`  | _(empty)_       |
| OpenAI           | `https://api.openai.com/v1` | your OpenAI key |
| Anthropic proxy  | your proxy URL              | your key        |

---

## Configuration

All settings are read from `.env`. Copy `.env.example` to get started.

| Variable                       | Default                                 | Description                                                                |
| ------------------------------ | --------------------------------------- | -------------------------------------------------------------------------- |
| `GOOGLE_KEEP_PATH`             | _(required)_                            | Path to your Google Keep export folder                                     |
| `LLM_PROVIDER`                 | `ollama`                                | LLM provider (`ollama`, `openai`, `anthropic`, or any LiteLLM-supported)   |
| `LLM_API_BASE_URL`             | `http://localhost:11434`                | OpenAI-compatible API base URL                                             |
| `LLM_API_KEY`                  | _(empty)_                               | API key (leave empty for local providers)                                  |
| `LLM_MODEL`                    | `ornith-1.0-9b`                         | Model name to use for chat                                                 |
| `MAX_RESULTS`                  | `300`                                   | Maximum search results returned                                            |
| `SEARCH_THRESHOLD`             | `0.3`                                   | Minimum similarity score (0.0–1.0). Lower = more results                   |
| `CHAT_CONTEXT_NOTES`           | `10`                                    | Number of notes injected as context per chat message                       |
| `CHAT_MAX_RECENT_MESSAGES`     | `6`                                     | Number of recent messages kept verbatim in context window                  |
| `CHAT_SUMMARIZATION_THRESHOLD` | `12`                                    | Total messages before older ones are summarized                            |
| `ENABLE_IMAGE_SEARCH`          | `false`                                 | Enable CLIP-based image search (downloads ~350 MB model on first use)      |
| `IMAGE_SEARCH_THRESHOLD`       | `0.2`                                   | Minimum image similarity score                                             |
| `EMBEDDING_MODEL`              | `paraphrase-multilingual-MiniLM-L12-v2` | Sentence-transformers model used for note and query embeddings             |
| `LLM_TEMPERATURE`              | `0.1`                                   | Sampling temperature for chat                                              |
| `LLM_MAX_TOKENS`               | `2048`                                  | Maximum tokens in a chat completion                                        |
| `LLM_CONTEXT_WINDOW`           | `131072`                                | Context window assumed when packing the prompt                             |
| `AGENT_MAX_STEPS`              | `5`                                     | Hard ceiling on agent retrieval steps per message                          |
| `DEFAULT_SOURCE_KEY`           | `keep`                                  | Importer used for the automatic first-boot import (`keep`, `markdown-dir`) |
| `LIBRARY_DIR`                  | `.runtime/library/`                     | Library directory anchored to this checkout; contains `library.sqlite3`    |
| `LIBRARY_PATH`                 | _(unset)_                               | Explicit database path; overrides `LIBRARY_DIR`                            |
| `CACHE_DIR`                    | `./cache/`                              | Legacy cache location; does not select the SQLite library                  |
| `FORCE_CACHE_REFRESH`          | `false`                                 | Set `true` to ignore cached notes/embeddings on startup                    |

Tuning values that are not deployment concerns — rerank window sizes, clustering
parameters, agent thresholds — are module constants rather than environment
variables, each with a comment saying what it trades off. See
`app/services/*/constants.py`.

---

## Security & supported configuration

**This app is single-user and loopback-only by design. It has no authentication, and
adding some would be an architecture change, not a hardening task** — `tags.json` and
`store.db` are single-corpus, with no notion of who owns a note.

What that means in practice, and what the code already does to hold the line:

- **CORS** is restricted to the local dev client origins, with `allow_credentials=False`
  (nothing in the app uses cookies or credentialed requests).
- **Request bodies are capped at 8 MiB**, rejected with `413` before being buffered.
- **A small in-process per-IP rate limiter** (60 requests/60 s) sits in front of the
  expensive routes — search, chat, embeddings, organize. It is cheap insurance against a
  runaway client pinning the GPU, **not a security control**; do not mistake it for one.
- **Docker publishes both ports on `127.0.0.1` only**, so `docker compose up` does not
  expose the app to your network.

All of the above lives in `app/core/security.py` as module constants.

**Before exposing this to anything beyond localhost** you would need, at minimum: real
authentication and a per-user data model; a durable rate limiter that survives restarts
and works across processes; TLS termination; and a review of every route that reads or
writes the corpus. Binding to `0.0.0.0` without those publishes your notes to your
network.

**Your notes stay on your machine** as long as your LLM endpoint is local (Ollama, LM
Studio). Pointing `LLM_API_BASE_URL` at a hosted provider sends retrieved note text to
that provider as part of each chat request.

## Docker

```bash
cp .env.example .env
# Edit .env: set GOOGLE_KEEP_PATH and LLM settings
docker compose up -d
```

Access the app at http://localhost (port 80 → frontend, port 8000 → backend API).
Both are published on `127.0.0.1` only — see [Security](#security--supported-configuration).
The backend image carries a healthcheck with a generous start period, because the first
boot may import and embed the whole corpus.

The Python image installs the CUDA build of torch by default. For a machine without an
NVIDIA GPU, install the `cpu` dependency group instead — the two are declared as
conflicting groups in `pyproject.toml`, so pick exactly one.

**Ollama networking in Docker:**

| Setup                          | `LLM_API_BASE_URL`                  |
| ------------------------------ | ----------------------------------- |
| Native Ollama + Docker Desktop | `http://host.docker.internal:11434` |
| Native Ollama + Linux Docker   | `http://172.17.0.1:11434`           |
| Ollama in same Compose stack   | `http://ollama:11434`               |

---

## Development

- [Documentation and Evolving Harness lifecycle](docs/README.md)
- [Product roadmap](docs/ROADMAP.md)
- [Document storage and indexing decision](docs/adrs/ADR-0001-document-storage-and-indexing.md)
- [Project-local runtime storage decision](docs/adrs/ADR-0002-project-local-runtime-storage.md)

### Project structure

```
app/                    # FastAPI backend
  core/
    config.py           # Pydantic BaseSettings (all env vars)
    lifespan.py         # App startup/shutdown — boots from the store, heavy models lazy
    dependencies.py     # FastAPI Depends() injection
    exceptions.py       # Custom exception handlers
    security.py         # CORS allow-list, body-size cap, per-IP rate limiter
    redact.py           # safe_exc / safe_meta — keeps note text out of errors and logs
  domain/               # Content-addressed document model (SourceDoc, Document, ChangeSet)
  store/                # SQLite document store + mmapped vector store (keyed by content_hash)
    sqlite.py           #   documents, tags, imports history, per-index staleness ledger
    vectors.py          #   one .npy matrix per index kind, memory-mapped
  importers/            # Pluggable importers → SourceDoc (keep-takeout, markdown-dir)
  ingest.py             # The single writer: importer stream → ChangeSet (diff/upsert)
  models/               # Pydantic request/response models
  services/
    note_service.py     # Thin read/tag façade over the store
    search_service.py   # Wraps VibeSearch
    retrieval_orchestrator.py  # Multi-signal retrieval: query, chunk, entity, rerank
    chat_service.py     # LLM calls, streaming, RAG orchestration
    session_service.py  # Chat session persistence (JSON files)
    chunking_service.py # Note → chunks for high-precision retrieval
    citation_service.py # Parse [Note #N] citations from responses
    verification_service.py / grounding_service.py  # NLI citation checks
    reranker_service.py # Cross-encoder rerank of the fused candidate window
    entity_service.py   # Named-entity index folded into every query
    categorization_service.py  # Smart Tags: cluster → name → apply
    llm_client.py       # Every LLM call goes through here (LiteLLM)
    agent/              # PydanticAI agent loop: tools, state, stopping rules, constants
    tagging/            # Clustering, sampling, c-TF-IDF keywords, embedding cache
    search/             # BM25 index and search constants
  routes/               # One file per API route group (incl. POST /api/imports)
  prompts/
    system_prompts.py   # LLM system prompt templates
  search.py             # VibeSearch: embedding + scoring (build / apply incremental)
  image_processor.py    # CLIP image embeddings

client/                 # React + TypeScript frontend (Vite)
  src/
    components/
      Chat/             # Chat tab: sessions sidebar, messages, context panel
      NoteCard.tsx      # Note display with tag chips and actions
      Notes/            # Unified browsing, search, filters, sorting and bulk actions
      Organize/         # Smart Tags AI categorization and Tag Manager dashboard
      Visualization/    # 3D note map, filtering and connections
      TagFilter/        # Tag inclusion filter with inline rename
    hooks/              # useSearch, useChat, useTags, useOrganize, ...

tests/                  # pytest backend tests
  conftest.py           # Synthetic fixture corpus + isolated cache dir (autouse)
  test_store.py         # SQLite + vector store round-trips, idempotence, concurrency
  test_importers.py     # keep-takeout + markdown-dir importers
  test_ingest.py        # ingestion diff/upsert contract tests
  test_search_cache.py  # VibeSearch.build / apply incremental indexing
  test_redaction.py     # No raw exception text reaches a response body or stdout

scripts/                # setup / dev entry points, plus the two eval harnesses
bench/                  # Tier-2 benchmarks over public corpora (never part of make check)
```

The corpus is no longer "a folder of JSON files re-parsed on every change". It is a
durable SQLite document store (`cache/store.db`) plus a memory-mapped vector store
(`cache/vectors/`), populated once via an importer and updated incrementally —
editing one note re-embeds only that note, not the whole corpus. See
[ADR-0001](docs/adrs/ADR-0001-document-storage-and-indexing.md) for the storage contract and its current limits.

### Running tests

**Unified Command (Linux / macOS):**

```bash
make test
```

**Backend (manual):**

```bash
uv run pytest
```

**Frontend (manual):**

```bash
cd client && npm test
```

### Code formatting

**Check only, non-mutating (also what CI runs):**

```bash
make check    # black --check, isort --check-only, eslint, tsc -b, pytest, vitest run
```

`make lint` is an alias of `make check` — it does **not** rewrite files.

**Rewrite files in place:**

```bash
make format   # black, isort, npm run fix (prettier --write + eslint --fix)
```

**Python (manual):**

```bash
uv run black app tests
uv run isort app tests
```

**TypeScript (manual):**

```bash
cd client && npm run fix
```

### Git hooks

`make setup` runs `pre-commit install` so the hooks in `.pre-commit-config.yaml` run on every commit.
To install them manually: `uv run pre-commit install`.

---

## How it works

1. **Ingestion & storage** — Notes are read once by a pluggable importer
   (`keep-takeout` for a Google Keep export, `markdown-dir` for an
   Obsidian-style folder) into content-addressed documents stored in a SQLite
   document store (`cache/store.db`), with dense vectors in a memory-mapped
   store (`cache/vectors/`) keyed by each note's content hash. A `POST /api/imports`
   call (or a first boot with a default source configured) runs the diff/upsert
   pipeline: only added or edited notes are embedded, so re-importing an
   unchanged export is a no-op and adding 12 notes to a 2,000-note store costs
   12 embeddings, not 2,012.

2. **Startup** — The app opens the document store and memory-maps the vectors,
   rather than re-parsing and re-embedding the export. Subsequent boots load in
   seconds; only a note whose content hash is absent from the vector store is
   ever encoded. The heavy models a plain search never touches — the
   cross-encoder reranker, the NLI verification and grounding models, and the
   chunk index — are constructed on first use and cached, not at boot.

3. **Semantic search** — Your query is embedded with the same model. Cosine similarity ranks notes. An optional keyword overlap score is blended in for better precision on exact matches.

4. **Image search** — If enabled, attached images are embedded with OpenAI CLIP. Image similarity scores are merged with text scores via Reciprocal Rank Fusion.

5. **Chat / RAG & Agentic Mode** — On each message, the backend runs multi-signal retrieval (latest message + recent context + topic + chunk-level search + continuity boost), injects the top notes into a structured system prompt, and streams the LLM response token-by-token. An agentic loop uses PydanticAI to execute 1-3 query probes per step across 3 search tools (`search_notes`, `search_chunks`, `filter_by_tag`) with PydanticAI validation retries and pure-math deterministic stopping (coverage thresholds, novelty ratios, max steps). Agent loop thresholds and internal limits are configured in `app/services/agent/constants.py`. The final `done` event includes verified `[Note #N]` citations.

6. **Chunking** — Notes longer than 500 characters are split into paragraph-level chunks that are embedded independently, enabling higher-precision retrieval in large collections.

7. **Sessions** — Chat histories are persisted as JSON in `./cache/chat_sessions/`. The session sidebar lets you switch, rename, and delete conversations.

8. **Tag Management** — Tags can be managed from multiple locations:
   - **Search results** — The Tag Filters panel excludes tagged notes from results; individual tags can be removed from notes via badge buttons.
   - **All Notes** — The Tag Filter panel supports filtering by tag with inline rename.
   - **Note cards** — Each tag badge supports inline rename and removal.
   - **Organize tab** — The Tag Manager dashboard provides centralized rename, merge (combine two tags into one), and removal.
   - **AI Categorization** — Smart Tags uses UMAP + HDBSCAN clustering and LLM naming to propose categories. Proposals can be approved, renamed, merged, or rejected before applying.

---

## Troubleshooting

**Keep export sync** — Set `GOOGLE_KEEP_PATH` to the folder containing your exported `.json` files. Every startup checks that folder automatically, including the first import, and applies new and edited notes in the background. The app shows sync progress and an inline review notice when a note cannot be matched safely. Open **Review import conflicts** to update an existing note, import it separately, or skip it. Content checks include attachments; unchanged sources skip staging, matching, and import writes. Missing export files and unavailable folders preserve saved notes. Keep pins are displayed without editing controls. An unset path disables automatic sync. Backup and restore remain available through `/api/library/backup` and `/api/library/restore`.

**Slow first start** — The first import embeds every note (and, if enabled, every image), which takes a few minutes on a large corpus. Subsequent boots open the SQLite store and memory-map the vectors in seconds, and re-imports only embed notes whose content changed.

**Terminal import progress** — `[import]` lines identify scanning, attachment staging, normalization, matching, diff, database commit, embedding, vector publication, and index refresh. File and attachment counts advance during scanning/staging; embedding counts advance after each batch of up to 128 texts. Output is flushed immediately and contains only stage names, numeric counts, and timings, never note contents or filenames. A matching or commit stage stays visible until that operation finishes.

**Chat not responding** — Verify your LLM endpoint is reachable: `curl http://localhost:11434/v1/models` for Ollama. Check that `LLM_MODEL` matches an available model.

**Image search disabled** — Set `ENABLE_IMAGE_SEARCH=true`. The CLIP model (~350 MB) downloads automatically on first use.

---

## License

MIT License
