SHELL := /bin/bash
# Bash loads these process-local paths before every recipe, including direct uv/npm calls.
export BASH_ENV := $(CURDIR)/scripts/runtime.sh

.PHONY: setup dev dev-backend dev-frontend test lint format check build eval eval-retrieval

setup:
	@echo "=== Setting up Python backend ==="
	@# Not --all-groups: the gpu and cpu torch profiles conflict by design, so
	@# asking for both is an error. Plain `uv sync` takes the defaults from
	@# pyproject.toml ([tool.uv] default-groups = dev + gpu). On a machine with no
	@# NVIDIA GPU, run `uv sync --no-group gpu --group cpu` instead.
	uv sync --locked
	@echo "=== Setting up Node frontend ==="
	cd client && npm ci
	@if [ ! -f .env ]; then \
		echo "Creating .env from .env.example..."; \
		cp .env.example .env; \
		echo "IMPORTANT: Edit .env and set GOOGLE_KEEP_PATH to your Google Keep export folder."; \
	fi
	@echo "=== Installing git hooks ==="
	uv run --no-sync pre-commit install

dev:
	@echo "Starting backend and frontend..."
	bash scripts/dev.sh

dev-backend:
	uv run --no-sync uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

dev-frontend:
	cd client && npm run dev

test:
	@echo "=== Testing Python backend ==="
	GOOGLE_KEEP_PATH=. uv run --no-sync pytest
	@echo "=== Testing Node frontend ==="
	cd client && npm run test

# Mutating: rewrites files in place. Do not use to satisfy the `make check` gate.
format:
	@echo "=== Formatting Python backend ==="
	uv run --no-sync black app tests
	uv run --no-sync isort app tests
	@echo "=== Formatting/Linting Node frontend ==="
	cd client && npm run fix

# Non-mutating: the CI/checkpoint gate. Never writes to the tree.
check:
	@echo "=== Checking Python formatting ==="
	uv run --no-sync black --check app tests
	uv run --no-sync isort --check-only app tests
	@echo "=== Linting Node frontend ==="
	cd client && npm run lint
	@echo "=== Type-checking Node frontend ==="
	cd client && npx tsc -b
	@echo "=== Testing Python backend ==="
	GOOGLE_KEEP_PATH=. uv run --no-sync pytest
	@echo "=== Testing Node frontend ==="
	cd client && npm run test

# Alias so the old habit fails loudly (non-zero exit) instead of silently rewriting files.
lint: check

build:
	@echo "=== Building Node frontend ==="
	cd client && npm run build

eval:
	@echo "=== Evaluating Categorization Pipeline ==="
	PYTHONPATH=. GOOGLE_KEEP_PATH=. uv run --no-sync python scripts/eval_categorization.py

# Tier-1 retrieval ablation over the synthetic fixture corpus: fast, deterministic, safe to
# run on every change. Tier 2 (real models, real corpora) lives in bench/ — see bench/README.md.
eval-retrieval:
	@echo "=== Evaluating Retrieval Signals (fixture corpus) ==="
	PYTHONPATH=. GOOGLE_KEEP_PATH=. uv run --no-sync python scripts/eval_retrieval.py

-include bench/bench.mk
