#!/usr/bin/env bash
set -e

cd "$(dirname "$0")/.."
ROOT=$(pwd)
source "$ROOT/scripts/runtime.sh"

echo "=== Google Keep Vibe Search - Setup ==="
echo ""

echo "Installing Python dependencies with uv..."
# Not --all-groups: the gpu and cpu torch profiles conflict by design, so asking
# for both is an error. Plain `uv sync` takes pyproject's defaults (dev + gpu).
uv sync --locked "$@"
echo "  (no NVIDIA GPU? re-run as: ./scripts/setup.sh --no-group gpu --group cpu)"

echo "Installing frontend dependencies..."
cd client
npm ci
cd "$ROOT"

if [ ! -f ".env" ]; then
  echo "Creating .env from .env.example..."
  cp .env.example .env
  echo ""
  echo "IMPORTANT: Edit .env and set GOOGLE_KEEP_PATH to your Google Keep export folder."
  echo "  Example: GOOGLE_KEEP_PATH=/home/$USER/Takeout/Keep"
else
  echo ".env file already exists."
fi

echo "Installing git hooks..."
uv run --no-sync pre-commit install

echo ""
echo "Setup complete! To start developing:"
echo "  make dev"
echo ""
