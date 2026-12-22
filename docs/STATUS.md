# Phase status

## Phase 4A complete — December 22, 2026

- Compose runs a separate PostgreSQL dispatch worker. The existing READY transaction still enqueues one durable job.
- `0005_dispatch` adds rider offers and the assignment schema, partial pending-offer and active-assignment uniqueness, and composite offer identity.
- The worker claims jobs with SKIP LOCKED, fences each claim with a unique token, reserves rider capacity under lock, and resolves and replaces expired offers.
- Active riders can fetch their own current offers from `GET /api/riders/{id}/offers`.

## Observed verification

| Check | Result |
| --- | --- |
| Locked dependency checks, Ruff lint and format, strict mypy, actionlint | Passed. |
| Local tests | 194 passed, including 130 unit and 64 integration. Statement coverage was 74% overall, 88.4% for dispatch, 92% for dispatch service and 100% for queue code. Standalone CLI and process behavior were exercised in Compose. |
| PostgreSQL contention | Eight competing claimers produced one lease. Five workers processed 20 jobs against one capacity-two rider and produced two offers. With capacities 1, 2 and 3, five workers produced six offers across 20 jobs. Zero capacity or uniqueness violations. |
| Recovery and filtering | Full closest candidates, strict expiry and delayed cleanup, stale and recovered leases, expiry during a rider-lock wait, rollback after offer insertion, explicit retries, assignment slot accounting, exact offers response, and worker draining passed. |
| Alembic | Development upgraded from `0004_locations`. Fresh upgrade, isolated downgrade, re-upgrade, offline SQL, and metadata drift passed. |
| Docker and HTTP | Local API, PostgreSQL, Redis and worker running. Health, Swagger, OpenAPI and Phase 2 checkout/payment/READY smoke passed. |
| Real dispatch smoke | First offer 144.35 ms after READY. It lasted 30 seconds and was replaced 145.70 ms after expiry. Exactly one valid pending offer remained. |
| 100-order isolated workload | Two workers, 100 fresh riders with capacity two, 100 unique first offers at 29.0/s. Zero duplicate valid offers, capacity violations or worker errors. READY-to-first-offer p50/p95/p99 were 1,149.78/2,246.13/2,299.27 ms. |

See [performance and reproduction](PERFORMANCE.md#phase-4a-dispatch) and [hosted CI](https://github.com/YashasviJadav03/tomato-live/actions). Phase 3 results are recorded in commit `94730ae`.

## Phase 4B handoff

Use `lock_order`, the job row lock, `lock_rider`, then offer and assignment locks in that order. Read database time after the locks and call `offer_is_live`. Revalidate ownership, READY and paid state, role, freshness, distance and capacity. The capacity helpers accept `exclude_offer_id` for converting an existing reservation. Update the offer to ACCEPTED, insert one ACTIVE assignment, mark the job DONE and append an outbox event in one transaction. Pickup and delivery should use that assignment as the authorization source. PICKED_UP still occupies the slot. DELIVERED releases it under the same rider lock.
