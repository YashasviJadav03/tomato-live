# Phase status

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

## Open questions and next phase

- Confirm evaluator expectations for SSE payloads, replay semantics and deployment proxy behavior. ETA parameters are baseline estimates and measurements are local.
- Phase 6 can reuse `find_eligible_rider`, `lock_rider`, `occupied_slots` and `DeliveryAssignment` for batching and surge decisions, plus the current geography and per-leg ETA inputs. Distributed rate limiting can share the Redis client while keeping its keys and outage policy explicit.
- Tracking covers the assigned rider and latest point. Advanced routing, surge, rate limiting, support, the simulator, frontend and deployment remain pending.

Phase 4B results are recorded in commit `925d81f`. [Detailed performance measurements](PERFORMANCE.md)
