# Tomato Live

Tomato Live is a delivery dispatch and customer tracking backend for a city handling 50,000 orders per day. Phase 0 provides the application and infrastructure foundation. The [specification](docs/SPEC.md) records the evaluator-facing contract and planned feature scope.

## Stack

Python 3.12, FastAPI, Pydantic v2 and pydantic-settings, async SQLAlchemy 2, asyncpg, Alembic, PostgreSQL 16 with PostGIS 3.5, Redis 7.4 and Uvicorn. uv manages locked dependencies. Ruff, mypy, pytest and GitHub Actions verify the project.

## Run locally with Docker Compose

Install Docker Desktop on Windows and start its Linux engine. For WSL2, enable Docker Desktop integration for your distro or use a Linux Docker Engine with the Compose plugin. Run commands from the repository root unless the example changes directories.

Copy the template using PowerShell:

```powershell
Copy-Item .env.example .env
```

Or WSL2:

```bash
cp .env.example .env
```

Edit `.env` and set a fresh local `POSTGRES_PASSWORD`. Compose and host commands use this file. The default host ports are 8000 for the API, 5432 for PostgreSQL and 6379 for Redis. Set `API_PORT`, `POSTGRES_PORT` or `REDIS_PORT` to resolve host conflicts, and substitute the chosen API port in the URLs below. All published ports are bound to loopback.

```sh
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps -a
curl.exe -fsS http://127.0.0.1:8000/health/live
curl.exe -fsS http://127.0.0.1:8000/health/ready
```

Use `curl` in place of `curl.exe` on WSL2. Open [interactive API docs](http://127.0.0.1:8000/docs). Successful readiness reports `postgres` and `redis` as `up`. A dependency failure returns HTTP 503 with sanitized statuses in `error.details`. Route responses carry `X-Request-ID` for correlation. Request errors expose a stable code, a sanitized message, details and the same request ID. The Compose `migrate` service normally shows `Exited (0)` after applying the baseline. Use `docker compose down` to stop the services while retaining the database volume.

## Run the API and migrations from the host

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and use the same `.env` created above. To run the host API on a port occupied by the Compose API, stop the Compose API first with `docker compose stop api`.

```sh
docker compose up -d --wait postgres redis
cd backend
uv python install 3.12
uv sync --locked
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env alembic current
uv run --locked --env-file ../.env uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

From the root, run `docker compose run --rm migrate` to apply migrations explicitly with service networking. A migration identity must be able to enable PostGIS. The baseline downgrade clears the revision and preserves the extension.

Settings are read from the environment. `POSTGRES_USER`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT` and required `POSTGRES_PASSWORD` configure PostgreSQL. `REDIS_HOST`, `REDIS_PORT` and optional `REDIS_PASSWORD` configure Redis. Compose uses an unauthenticated Redis instance on the private project bridge with a loopback-only host port. `READINESS_TIMEOUT_SECONDS` defaults to 2 per dependency. Set `CORS_ORIGINS` to a JSON array of explicit origins such as `["http://localhost:5173"]`. Keep local and deployment secrets out of Git.

## Checks

From `backend/`:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest -m "not integration" --cov=app --cov-report=term-missing
uv run --locked alembic upgrade head --sql
```

Run the integration smoke tests after starting PostgreSQL and Redis and applying the migration. Set the opt-in variable in the same shell.

PowerShell:

```powershell
$env:TOMATO_RUN_INTEGRATION = '1'
uv run --locked --env-file ../.env pytest -m integration
Remove-Item Env:TOMATO_RUN_INTEGRATION
```

WSL2:

```bash
TOMATO_RUN_INTEGRATION=1 uv run --locked --env-file ../.env pytest -m integration
```

CI runs these quality checks plus the migration against a fresh database and the service integration smoke tests.

## Feature checklist

- [x] FastAPI factory and lifecycle, OpenAPI, liveness and bounded readiness
- [x] Async persistence and Redis foundations, local containers and PostGIS migration
- [x] Locked tooling, tests, CI configuration and persistent engineering docs
- [ ] Authentication, evaluation actors, orders, payments and location ingestion
- [ ] Dispatch and worker, SSE and ETA, AI support, simulator, bonus features and frontend

**Test login information** Pending authentication and evaluation actor implementation.

**Deployment information** Pending deployment phase. There is no public API URL yet.

See [architecture](ARCHITECTURE.md), [specification](docs/SPEC.md), [phase status](docs/STATUS.md) and [AI usage](docs/AI_USAGE.md).
