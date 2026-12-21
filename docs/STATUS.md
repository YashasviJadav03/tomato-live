# Phase status

## Phase 2 complete — December 21, 2026

- Customer checkout with transactional idempotency, itemized and total-only INR minor-unit requests, and role-scoped order reads and lifecycle changes.
- Signed payment webhooks with exact amount checks, replay protection, and refund review for paid cancelled orders.
- Alembic `0003_orders` adds orders, items, status history, idempotency, payment events, dispatch jobs, and the transactional outbox. READY atomically enqueues one job.

## Observed verification

| Check | Result |
| --- | --- |
| Locked dependencies, compatibility, Ruff lint and format, strict mypy, actionlint | Passed. |
| Tests with PostgreSQL, PostGIS, and Redis | 148 passed, including 107 unit and 41 integration tests. Combined application statement coverage was 86%. |
| Alembic | Existing development DB upgraded from `0002_identity`. A fresh isolated DB upgraded, downgraded to Phase 1 with identities and PostGIS retained, and upgraded again. Offline SQL rendered and metadata drift checks passed. |
| Docker | Compose config, image build, startup, liveness, readiness, and Swagger HTTP checks passed. The local API remains running. |
| HTTP smoke | Actor generation 200, create 201, matching replay 201, unpaid acceptance 409, payment 200, payment replay 409, paid acceptance 200, READY 200, read 200. Order `b35205ff-e09f-4340-a991-b35de4027e7a` was READY and SUCCEEDED with exactly one PENDING job. |

### Coordinated PostgreSQL races

The test harness held a database lock and verified that at least two independent request sessions were waiting in PostgreSQL before releasing it.

| Race | Observed result |
| --- | --- |
| 20 identical creates | Twenty HTTP 201 responses with one order, reservation, initial history row, and initial outbox event. |
| 6 conflicting creates | One HTTP 201 and five HTTP 409 responses. |
| 20 identical payments | One HTTP 200 and nineteen replay conflicts with one payment side effect. |
| 8 distinct payments against one order | One HTTP 200 and seven already-paid conflicts. |
| 2 orders with the same payment event ID | One HTTP 200 and one replay conflict. Exactly one order was paid. |
| 8 READY requests | One HTTP 200 and seven transition conflicts. Exactly one job was inserted. |
| Two-request payment and acceptance, cancellation and acceptance, and payment and cancellation races | Results matched the serial policy. No unpaid order entered ACCEPTED. The cancelled paid order was flagged for refund review. |
| Forced write failures | Checkout released the key, payment resubmission succeeded, and failed enqueueing rolled back the READY state, job, history, and event. |

See [GitHub Actions](https://github.com/YashasviJadav03/tomato-live/actions) for hosted runs. Phase 1's verification record is in commit `f849fb6`.

## Pending and next phase

The queue holds pending jobs for the future worker. Rider access, pickup, and delivery require real assignments. Refund execution, event publication, SSE, and external deployment are pending. See the [contract questions](SPEC.md#compatibility-questions) for evaluator schema and money-unit uncertainties.

Phase 3 can implement PostGIS rider location ingestion, freshness checks, and indexed candidate selection.
