# Phase status

## Phase 0 complete — December 21, 2026

- FastAPI factory, environment settings, async PostgreSQL session factory and Redis client lifecycle.
- UTC JSON logs, correlation IDs, sanitized route errors, explicit CORS origins, OpenAPI docs and independent liveness and bounded readiness probes.
- Compose with an explicit migration service, non-root backend image, persistent PostgreSQL volume and loopback-only port bindings.
- Locked dependencies, Ruff and strict mypy, unit and real-service tests, GitHub Actions configuration, architecture and project instructions.

## Verification

| Check | Observed result |
| --- | --- |
| `uv lock --check` and `uv pip check` | Lock current. Installed packages compatible. |
| Ruff lint and format check, strict mypy | Passed across 18 Python files. |
| `pytest -m "not integration" --cov=app` | 20 passed. 97% application statement coverage. |
| `pytest -m integration` | Two passed against PostgreSQL 16.9, PostGIS 3.5.2 and Redis 7.4.12. Verified spatial SQL, active revision, readiness and sanitized connection failure. |
| Alembic offline and online checks | Rendered upgrade SQL. On a fresh database, enabled PostGIS, downgraded to base while retaining the extension and reapplied head. |
| Docker Compose configuration and build | Validated configuration, built and started the stack, observed healthy services and migration exit 0. Verified liveness, readiness and docs over HTTP and API container UID 10001. |
| Wrong PostgreSQL password | HTTP 503 with PostgreSQL down and Redis up. |
| Redis outage in Compose | Liveness stayed HTTP 200. Readiness returned 503 and recovered when Redis restarted. |
| actionlint 1.7.12 | Workflow validation passed locally. See [GitHub Actions](https://github.com/YashasviJadav03/tomato-live/actions) for hosted results. |

Verification used Windows PowerShell, Docker Desktop and Python 3.12.13 on the host. The container ran Python 3.12.16. Compose configuration also validated inside Ubuntu on WSL2. The full WSL2 startup and test walkthrough remains unverified.

## Pending and open

All business functionality is pending, including authentication and actor provisioning, orders, payments, rider locations, dispatch, tracking, AI support, simulator, bonuses and UI. The [public repository](https://github.com/YashasviJadav03/tomato-live) is available. Test logins and deployment are pending later phases. Database readiness checks connectivity, while migration state is verified separately through deployment startup and integration tests.

See [the contract questions](SPEC.md#compatibility-questions) for missing evaluator schemas, money units, SSE details, actor access policy and AI tool names.

## Next phase

Implement authentication and ownership boundaries, evaluation actors behind an environment flag, and initial domain models and migrations. Confirm evaluator-facing schema questions as each endpoint is introduced.
