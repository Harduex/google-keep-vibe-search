# Copilot Instructions

See `AGENTS.md` for project rules, `docs/README.md` for the Evolving Harness documentation lifecycle, `docs/adrs/` for accepted architecture decisions, and `docs/ROADMAP.md` for product direction and open technical work.

## Conventions

- Python: black + isort formatting (line-length=100). TypeScript: prettier + eslint.
- Run tests before committing: `pytest` (backend), `cd client && npm test` (frontend).
- Read existing code before modifying. Favor minimal, surgical changes.
