# Phase status

## Phase 1 complete — December 21, 2026

- Actors and rider and restaurant profiles in PostgreSQL. Alembic revision `0002_identity` adds the identity schema and the restaurant pickup GiST index.
- Argon2id password login, HS256 bearer authentication, PostgreSQL-authoritative actor identity, and role and ownership helpers.
- Atomic evaluation actor generation behind `ENABLE_EVAL_ACTORS`, disabled by default. The enabled route issues token-only identities and never creates admins.
- Repeatable local demo provisioning for all four roles and safe Swagger authentication documentation. Local credentials are in ignored files.

## Observed verification

| Check | Result |
| --- | --- |
| uv lock, locked sync, installed package compatibility, Ruff lint and formatting, strict mypy, actionlint | Passed. |
| Python tests against PostgreSQL 16.9, PostGIS 3.5.2, and Redis 7.4.12 | 70 passed, including 43 unit and 27 integration tests. Combined application statement coverage was 96%. |
| Alembic | Existing development database upgraded from `0001_enable_postgis` to `0002_identity`. Fresh isolated database upgraded, downgraded one revision with PostGIS retained, and re-upgraded. Offline SQL rendered and `alembic check` found no drift. |
| Docker and real HTTP | Compose configuration, build and startup passed. After the API container restarted and became healthy, both health endpoints, Swagger, enabled evaluation, and login plus bearer identity for all four local demo roles returned HTTP 200. The local stack remains running. |
| Evaluation batch | One localhost HTTP request took 425.5 ms on Windows with PostgreSQL/PostGIS in Docker. HTTP 200 returned 100 riders with capacity 2, 10 restaurants, and 300 customers. All 410 IDs were distinct and every token authenticated. Geography and persisted rows were verified and the exercise's rows were removed from the isolated database. A separate controlled PostGIS insert failure verified rollback. |

See [GitHub Actions](https://github.com/YashasviJadav03/tomato-live/actions) for hosted runs. Phase 0 foundation results are recorded in commit `af62d66`.

## Pending and open

M1 still needs role and ownership checks at the business endpoints. Evaluator actors have no rider location until the location phase. The unauthenticated evaluator route is intended for the evaluation environment. Distributed rate limiting, actor cleanup and public demo account distribution remain future work. No external API deployment is recorded.

See [compatibility questions](SPEC.md#compatibility-questions) for request schemas, money units, SSE details, and support tool names.

## Next phase

Implement transactional orders, request fingerprinting and idempotent creation. Add the signed payment webhook with provider replay protection and enforce restaurant acceptance only after successful payment.
