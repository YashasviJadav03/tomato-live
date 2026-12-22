# Phase status

## Phase 4B complete — December 22, 2026

- Own-offer acceptance converts the reservation to an ACTIVE assignment, appends one durable event and clears the dispatch lease in the same transaction.
- Assigned riders can read their order, pick it up and deliver it. Delivery releases the slot when the assignment and order commit together. Delivered history omits both coordinates.
- Migration 0006 adds the full order/rider assignment lookup index. PostgreSQL still enforces one active assignment per order.

## Observed verification

| Check | Result |
| --- | --- |
| Quality and regression | Locked dependencies, Ruff lint and format, strict mypy and actionlint passed. All 210 tests passed, including 130 unit and 80 PostgreSQL/PostGIS and Redis integration tests. Branch-enabled coverage was 70% overall, 96% for acceptance and 95% for order service. |
| Races and rollback | Twenty concurrent accepts returned one assignment and one acceptance event. Requests waiting on either the rider profile or account lock crossed the database deadline and returned 409. Old and replacement offers, lease fencing, assignment authorization, role/location/capacity revalidation, eight-way pickup and delivery, capacity turnover and both rollback injections passed. |
| Migrations | Local Compose reached 0006. Fresh upgrade, isolated downgrades to 0005 and base, preserved table and PostGIS checks, re-upgrade and offline SQL passed. Alembic passed drift checks on both database layouts and detected a deliberately unmodeled table in the isolated database. |
| Compose and HTTP | Local API, PostgreSQL and Redis healthy with the dispatch worker running. Health, Swagger, OpenAPI, checkout, payment replay, genuine 30-second offer expiry and late HTTP 409 passed. Three paid orders delivered with one capacity-two rider. The next offer arrived 1,722.55 ms after capacity release. All three jobs finished. |
| 100-rider, 300-order workload | Two workers completed 300 assignments and deliveries in 48.64 s. Across 116 database observations there were zero duplicate assignments, overlapping claims or capacity violations. Zero HTTP server errors, expired offers or queued orders at the end. |
| Hosted verification | GitHub Actions runs quality and integration checks, including the migration round trip. [GitHub Actions](https://github.com/YashasviJadav03/tomato-live/actions) |

See [measured results and reproduction](PERFORMANCE.md#phase-4b-fulfillment) and the [exact acceptance contract](SPEC.md#rider-acceptance-and-fulfillment). Phase 4A results are recorded in commit `b0d1572`.

## Open questions and next phase

- Confirm evaluator expectations for acceptance response fields and error codes, tracking payloads, bearer-token handling for SSE and reconnect semantics. Current acceptance fields are project-defined.
- Backlog turnover uses scheduled PostgreSQL retries and jitter. This phase exercised local Compose and isolated workloads. Public deployment verification remains pending.
- Phase 5 can build authenticated customer tracking and ETA from the assignment, latest rider point and versioned order outbox. Start with [the tracking interfaces](../ARCHITECTURE.md#planned-tracking). Redis publication, SSE and ETA are pending, along with AI support, the full simulator, bonuses and frontend.
