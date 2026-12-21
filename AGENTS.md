# Tomato Live

Tomato Live dispatches food delivery orders and provides live customer tracking. The backend API and evaluator compatibility take priority.

## Start here

- Read [docs/STATUS.md](docs/STATUS.md) and the relevant sections of [docs/SPEC.md](docs/SPEC.md) before implementing a phase. Use [ARCHITECTURE.md](ARCHITECTURE.md) for design context and inspect only the affected files after that.
- Keep one modular monolith on Python 3.12, FastAPI, async SQLAlchemy, asyncpg, PostgreSQL 16 with PostGIS, and Redis. Run the future dispatch worker separately from the API using the same codebase. Explain architecture changes in the corresponding change.
- Preserve the external /api paths, payload shapes specified in the brief, and /docs. Translate :id to {id} inside FastAPI. Keep unresolved evaluator details explicit in the specification.
- Stay within the requested phase. Use subagents only when explicitly requested.

## Development

- From backend/, run `uv sync --locked`, `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `uv run --locked mypy`, and `uv run --locked pytest -m "not integration"`.
- Run targeted tests during work. Follow [README.md](README.md) for local services, explicit migrations, and integration tests. Test concurrency guarantees against real PostgreSQL.
- Use small typed modules and explicit dependencies. Add abstractions when there is a concrete need. Keep request paths asynchronous and use UTC-aware timestamps.
- Put correctness in constraints and transactions. Preserve one active assignment per order and rider capacity under contention. Lock related rows in a consistent documented order, evaluate expiration with database time after locking, and couple state transitions to durable jobs and events in the same transaction.
- Validate inputs and enforce role and resource ownership. Keep credentials and evaluator webhook secrets in environment variables. Avoid raw tokens, signatures and input values in logs, exception responses, fixtures and Git history.

## Git and records

- Respect existing work. Inspect staged diffs for secrets and run relevant checks before meaningful, atomic Conventional Commits. Use real commit dates and the configured identity. After verifying and committing each requested phase, push main to the configured GitHub origin and confirm the remote commit. Deploy only when separately authorized.
- Update status, relevant specs and architecture, and the AI assistance log with each phase. Distinguish measured results, unexecuted checks, implementation and plans. Record only actual testing and AI use. Never fabricate benchmarks or development history.
