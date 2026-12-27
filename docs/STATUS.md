# Phase status

## Phase 10 complete and Phase 11 submission packet ready — December 27, 2026

The [public application](https://tomato-live-prod.duckdns.org/) serves `26cb06a`.
External TLS, desktop and mobile Chromium, readiness and the exact OpenAPI
comparison passed. Ten evaluator operations are present. Protected anonymous
reads were denied, and a rejected CORS preflight returned 400.

The operator supplied the passing AWS production-host aggregate after
recovery. All 300 orders were delivered, 246 during arrival and 54 during
drain. The simulator observed zero violations. All six persistent services
were running at the final snapshot. [Full measurement record](PERFORMANCE.md#completed-aws-production-host-evaluator-workload)

The [submission packet](SUBMISSION.md) and [walkthrough](WALKTHROUGH.md) are
ready for manual submission. Production database audit, external-model
behavior and separate public bonus demonstrations remain unverified. The
live release is pinned.

## Phase 9B frontend — December 26, 2026

- Added role-aware browser workspaces for operations, customers, riders and restaurants, plus synthetic onboarding and a benchmark-backed engineering page.
- Added console read endpoints for bounded order lists, rider availability and offers, admin aggregates and persisted decisions, and owner-scoped pickup coordinates. Existing evaluator routes and transactional write paths retain their contracts.
- Local verification passed 292 backend tests, ten frontend unit tests and two Chromium browser scenarios. Browser checks covered 1440, 1024, 768 and 390 px, a paid synthetic delivery across three roles, customer SSE and support, and the admin inspector. [Browser captures](screenshots)
- The local packaged HTTPS rehearsal served the frontend entry paths and compiled JavaScript through Caddy, preserved an unknown API route's JSON 404, and passed the evaluator smoke. Public deployment, production evaluator workload and live provider calls still require authorized hosting and secrets. [Deployment guide](DEPLOYMENT.md)

## Phase 9A production preparation — December 25, 2026

- Added a separate production stack with Caddy HTTPS and streaming, private PostgreSQL/PostGIS and Redis, independent API/worker/publisher, digest-pinned backend deployment and one-shot migrations. The deployment guide covers access, environment settings, startup, rollback and recovery.
- Added a CI-gated release image workflow, a synthetic HTTPS evaluator smoke exercise, and an isolated backup and restore rehearsal. The workflow builds the image, exercises that exact artifact, and publishes its immutable digest only after verification.
- In an isolated local production stack, API, worker and publisher started after the non-superuser migration. An HTTP lifecycle delivered one order after 29.98 seconds of observed offer visibility and recovered SSE with Last-Event-ID. The restore rehearsal recovered that order at revision `0007_ready_pressure`, and the source database still contained it after process restarts. The local registry reported TLS timeouts, so the local test used the cached baseline runtime with current source. Hosted CI carries the clean build and TLS proxy rehearsal.
- Public hosting access, DNS, the exact evaluator webhook secret and live provider configuration remain deployment gates. Previous Phase 8 results are local measurements. [Deployment guide](DEPLOYMENT.md)

## Phase 8 measured locally — December 25, 2026

- Added configurable HTTP simulator modes and a separate contention and recovery exercise. The standard run delivered 200/200. The evaluator run created all 300 in 120 seconds, assigned 280 and delivered 238 in that window, then delivered the remaining 62. It observed 17.81 accepted GPS updates/s against the 20/s schedule.
- Database samples and durable audits reported zero assignment, capacity, history and payment mismatches. Both workloads recorded 20/20 terminal tracking events, verified reconnect and cross-customer isolation, and matched 12/12 sampled terminal support answers per run. The separate live support fixture matched all 30 cases with deterministic fallback.
- Verified compatible and sequential routes, high-pressure nearest rider selection at the expanded radius, real shared quotas and the Redis outage policy. The controlled recovery delivered both orders after a genuine 30-second expiry and validated reacceptance, location clearance and reconnection.
- Local verification passed 289 tests (194 unit and 95 integration) with 61% branch-enabled coverage across the application and CLI. Locked dependency checks, Ruff, strict mypy, actionlint, Compose configuration, Alembic upgrade/drift, health, readiness, docs and checkout/payment smoke passed.
- Clean image rebuild hit a Docker Hub TLS timeout. The unchanged service code ran from the cached Phase 7 runtime against real PostgreSQL and Redis. Public deployment and real model verification are pending. Prioritize public HTTPS, migrations and the deployed evaluator rehearsal before Phase 9 UI polish. [Measurements and deployment checklist](PERFORMANCE.md#phase-8-mixed-workloads)

## Phase 7 implemented and verified locally — December 23, 2026

- Implemented customer support and admin delay inspection with authorized, consistent PostgreSQL snapshots, existing batch-aware tracking ETA, five bounded tools, evidence classification, optional genuine OpenAI-compatible function calling and a deterministic factual renderer.
- The local suite passed 279 tests with 90% branch-enabled support coverage. After the order timeline switched to the existing outbox, 41 targeted support and Phase 6 regression tests passed. Ruff, strict mypy, dependency checks, actionlint and Alembic drift checks also passed.
- The real HTTP exercise passed all 30 cases against PostgreSQL and Redis, with zero unauthorized disclosures in six denial cases. A replacement rider accepted after a genuine 30-second expiry, and support agreed with tracking through movement, pickup and delivery. The API, worker and publisher are running locally on the cached-runtime smoke image. The registry TLS timeout still blocks a standard image build. Live provider verification awaits an authorized key. [Measurements](PERFORMANCE.md#phase-7-evaluation-december-23-2026)
- Phase 6 corrective commit `3a3a770` passed hosted CI. Local automated batching, surge and distributed rate-limit regressions also passed. The standalone live bonus demonstrations and combined workload remain pending. [Phase 6 CI](https://github.com/YashasviJadav03/tomato-live/actions/runs/51391280827)
- Phase 8 handoff: simulator, measured 200-order/100-rider and configurable 300-order/100-rider workload, invariants and latency; integrate support evaluation against real order data before final submission.

## Phase 6 implementation present; live verification pending - December 23, 2026

- Added all three bonus paths: deterministic compatible two-order route plans, rider-owned route and private batch ETA reconciliation; geographic demand/supply and adaptive radius/backoff; distributed Redis token buckets with role-safe source selection and bounded outage behavior.
- Feature flags default enabled. The original lock hierarchy and capacity invariants remain unchanged in code. Added migration 0007 for the paid READY order lookup. No external infrastructure provisioned.
- 151 unit tests passed (92 integration tests deselected), with 44% branch-enabled unit-only coverage; routing 100%, pressure 86%, rate limiter 77%. Ruff lint/format, strict mypy, locked dependency sync/check, Compose configuration validation and actionlint passed locally. Docker Desktop access was denied, and PostgreSQL/Redis loopback ports were unreachable. Real-service integration, migration drift, actual API/worker smoke, combined workload must be completed before calling Phase 6 fully complete; corrective hosted CI subsequently passed (see above).
- See [Phase 6 contracts](SPEC.md#phase-6-bonus-contracts) and [estimator output and pending tests](PERFORMANCE.md#phase-6-bonuses).


## Phase 5 complete — December 22, 2026

- Owning customers can track orders with bearer-authenticated SSE. Snapshot and replay state come from PostgreSQL. Redis notifications wake relevant subscriptions on every API instance.
- The independently runnable outbox publisher acknowledges Redis publication before marking committed order events published. GPS uses latest-point persistence, separate rider revisions and bounded best-effort notification.
- ETA uses stage-specific geodesic estimates. A stale rider's point and ETA clear, and terminal orders close tracking.

## Observed verification

- All 225 tests passed, including 138 unit and 87 real-service integration tests. Branch-enabled coverage was 68% overall, 97% for tracking and 84% for realtime. Ruff, strict mypy, actionlint, locked dependencies and Alembic drift checks passed.
- After reusing the snapshot statement and adjusting the fallback cadence, all 15 targeted tracking tests passed again.
- Real Compose tracking smoke started at PLACED and exercised payment, dispatch, assignment, movement, pickup, replay and delivery.
- The dedicated Redis instance stopped and restarted. During the outage GPS and delivery committed, tracking recovered through PostgreSQL, and the terminal stream closed. The gateway resubscribed and the publisher drained the unpublished events. The reported ETA moved from 535 seconds to 236 as the rider approached pickup, then to 116 at pickup and zero at delivery.
- The checkout, signed payment and replay regression passed. The dispatch regression delivered three orders with one capacity-two rider. The third offer appeared 2.09 seconds after delivery released a slot. A separate offer waited through its genuine 30-second lifetime and late acceptance returned HTTP 409.
- The final live workload held 100 streams and accepted 600 GPS requests at 20/s for 30 seconds. It observed all 600 location revisions and 200 status events, with zero missing terminal events, duplicate or regressing revisions, or unexpected disconnects.
- The final matched ingestion controls sustained 19.99 requests/s on Phase 4B and 20.00 requests/s on Phase 5, with HTTP p99 of 100.99 ms and 108.44 ms, respectively. An earlier run showed higher tails. [Benchmark details](PERFORMANCE.md#phase-5-realtime-tracking)

## Historical Phase 5 open questions and next phase

- Confirm evaluator expectations for SSE payloads, replay semantics and deployment proxy behavior. ETA parameters are baseline estimates and measurements are local.
- Phase 6 can reuse `find_eligible_rider`, `lock_rider`, `occupied_slots` and `DeliveryAssignment` for batching and surge decisions, plus the current geography and per-leg ETA inputs. Distributed rate limiting can share the Redis client while keeping its keys and outage policy explicit.
- Tracking covers the assigned rider and latest point. Advanced routing, surge, rate limiting, support, the simulator, frontend and deployment remain pending.

Phase 4B results are recorded in commit `925d81f`. [Detailed performance measurements](PERFORMANCE.md)
