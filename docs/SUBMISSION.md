# Tomato Live submission

**Ready with limitations.** The public application is appropriate for submission. It serves the verified release and exact evaluator route inventory. The AWS production-host simulator aggregate passed. See the evidence boundaries below.

[Public repository](https://github.com/YashasviJadav03/tomato-live) · [Live application](https://tomato-live-prod.duckdns.org/) · [Swagger](https://tomato-live-prod.duckdns.org/docs) · [OpenAPI](https://tomato-live-prod.duckdns.org/openapi.json) · [Readiness](https://tomato-live-prod.duckdns.org/health/ready)

- Runtime revision [`26cb06a`](https://github.com/YashasviJadav03/tomato-live/commit/26cb06a9a5f86a5474b4f59222e13f0621572b82). [Pinned image and operations](DEPLOYMENT.md#active-installation) · [Release CI](https://github.com/YashasviJadav03/tomato-live/actions/runs/51951101328) · [Current GitHub Actions](https://github.com/YashasviJadav03/tomato-live/actions).
- Submit by **December 27, 2026 at 11:59 PM IST**. Keep hosting and DNS available through **January 31, 2027**.
- [Setup and demo accounts](../README.md) · [Architecture](../ARCHITECTURE.md) · [Evaluator specification](SPEC.md#external-api-contract) · [Performance](PERFORMANCE.md#completed-aws-production-host-evaluator-workload) · [AI disclosure](AI_USAGE.md) · [Walkthrough](WALKTHROUGH.md).

## Submission description

```text
Tomato Live dispatches orders asynchronously with PostgreSQL locks and capacity reservations, with live SSE tracking and grounded support.
It includes intelligent route batching, surge-aware dispatch and distributed Redis rate limiting.
On AWS, 300 orders arrived in 120 seconds with 100 riders. 246 delivered in-window and 54 during drain. Rider-observed offer p99 was 4.86 seconds.
```

383 characters including two line breaks.

## Evaluator access

Use `POST /api/eval/actors` with the documented counts, `near` and `rider_capacity`. Its response supplies role-specific tokens and rider capacities. Use `Authorization: Bearer <token>` for the owning actor. Checkout requires `Idempotency-Key`. The authorized evaluator signs the original payment body as specified and sends `X-Signature: t=<unix seconds>,v1=<hex signature>`. [Exact examples](SPEC.md#external-api-contract)

The [public synthetic demo](https://tomato-live-prod.duckdns.org/demo) lets reviewers preview the customer, restaurant and rider workspaces using synthetic data. Provision only disposable actors if write access is needed. Local named test accounts and mock signing use the loopback setup. Public paid workflows require the evaluator signing client. Provide any requested operator access privately, using an individual account. [Local accounts](../README.md#authentication-and-local-demo-accounts) · [Synthetic demo](../README.md#synthetic-demo)

## December 27 release checks

- An external client validated TLS 1.3 and the certificate currently expiring March 27, 2027. HTTP redirected to HTTPS with 308. Frontend HTML, JS and CSS, customer deep-link HTML, Swagger, OpenAPI, liveness and readiness returned 200. Readiness showed PostgreSQL and Redis up. Liveness returned pinned revision `26cb06a`.
- Live OpenAPI exactly matched the pinned release across 22 paths and 51 component schemas, including all ten required method/path combinations. Anonymous protected reads returned 401, a denied CORS preflight returned 400 and a missing API route returned a JSON 404.
- At 1440 px and 390 px, Chromium rendered the control center, engineering, synthetic demo and Swagger and exposed the engineering navigation during unauthenticated browser checks. The operator previously completed a six-order smoke and later supplied the confirmed 300-order aggregate. [Deployment record](DEPLOYMENT.md) · [Benchmark evidence](benchmarks/phase10-lightsail-evaluator.json)

## Required endpoint mapping

| Method and path | Contract and boundary |
| --- | --- |
| `POST /api/orders` | Customer bearer and required `Idempotency-Key`. Same fingerprint replays the original order. Changed payload conflicts. Order includes `id`, `status` and `total`. |
| `POST /api/orders/{id}/status` | Owning actor and legal transition. Payment before acceptance. Only assigned rider can pick up or deliver. Cancellation policy depends on stage and role. |
| `POST /api/riders/{id}/location` | Matching rider bearer. Validated location, server receive time and 60-second candidate freshness. |
| `POST /api/riders/{id}/offers/{offerId}/accept` | Matching rider bearer. Database-authoritative 30-second offer deadline and atomic assignment. |
| `GET /api/orders/{id}` | Scoped read. Includes `id`, `status`, `total` and separate payment status. |
| `GET /api/orders/{id}/track` | Scoped bearer SSE. Snapshot, `Last-Event-ID`, heartbeat, status, GPS and dynamic ETA. |
| `POST /api/eval/actors` | Environment-gated and rate-limited. Request counts for riders, restaurants and customers, `near` and `rider_capacity`. Returns separate role arrays with IDs and tokens, plus rider `capacity`. Admin creation is outside this route. |
| `GET /api/riders/{id}/offers` | Matching rider bearer. `{"offers":[{"offer_id":"…","order_id":"…"}]}` for still-valid pending offers. |
| `POST /api/payments/webhook` | `id`, `type` and `data.order_id`/`data.amount`. Verifies timestamped raw-body signature and rejects duplicate event IDs. |
| `POST /api/support/ask` | Scoped bearer and order. Executes authorized fact tools, returns grounded order/ETA facts and classifies delay. |

Errors use the `error.code`, `message`, `details` and `request_id` envelope. Compatibility questions about evaluator-unspecified payloads or tool names are tracked in the [specification](SPEC.md#compatibility-questions).

## Feature verification matrix

Evidence labels distinguish **verified publicly** (read-only checks or a scoped release smoke), **verified through production-host simulation** (aggregate observations), and **verified locally or in CI** (tests and local exercises).

| Requirement | Implementation and surface | Verification evidence | Remaining limitation |
| --- | --- | --- | --- |
| M1 · JWT and ownership | Implemented · [auth guards](../backend/app/auth/dependencies.py), [actors](../backend/app/evaluation/router.py), `/api/eval/actors` | Verified publicly: schema, bearer boundary and scoped smoke. Verified through production-host simulation: actor workflow and cross-customer denial. Verified locally or in CI: [identity integration](../backend/tests/integration/test_identity.py). | Admin access is private. |
| M2 · Lifecycle and idempotency | Implemented · [order service](../backend/app/orders/service.py), [policy](../backend/app/orders/policy.py), `/api/orders` and status | Verified publicly: contract and scoped smoke. Verified through production-host simulation: 300 complete lifecycles. Verified locally or in CI: [idempotency and transition races](../backend/tests/integration/test_order_lifecycle.py). | Production aggregate records lifecycle outcomes. |
| M3 · Location and freshness | Implemented · [location ingest](../backend/app/locations/service.py), [spatial candidates](../backend/app/locations/candidates.py), rider location | Verified publicly: contract and movement smoke. Verified through production-host simulation: 2,374 accepted in-window GPS pings. Verified locally or in CI: [location integration](../backend/tests/integration/test_locations.py). | Rate measured from the deployment host. |
| M4 · Durable dispatch | Implemented · [queue](../backend/app/dispatch/queue.py), [dispatch](../backend/app/dispatch/service.py), [acceptance](../backend/app/dispatch/acceptance.py), rider offers | Verified publicly: contracts and expiry/reassignment smoke. Verified through production-host simulation: 300 assignments and zero simulator-observed violations. Verified locally or in CI: [PostgreSQL dispatch tests](../backend/tests/integration/test_dispatch.py). | Production database invariant audit unavailable. |
| M5 · SSE and ETA | Implemented · [tracking](../backend/app/tracking/router.py), [ETA](../backend/app/tracking/eta.py), order tracking | Verified publicly: bearer and replay smoke. Verified through production-host simulation: 101 ETA frames and one verified reconnect. Verified locally or in CI: [tracking integration](../backend/tests/integration/test_tracking.py). | ETA uses estimated distance and speed. |
| M6 · Signed payments | Implemented · [signature](../backend/app/payments/signature.py), [transaction](../backend/app/payments/service.py), webhook | Verified publicly: contract and signed/forged/replayed release smoke. Verified through production-host simulation: 300 paid. Verified locally or in CI: [signature](../backend/tests/unit/test_payment_signature.py) and [replay](../backend/tests/integration/test_order_lifecycle.py) tests. | Mock provider. Evaluator signing key stays private. |
| M7 · Grounded support | Implemented · [tools](../backend/app/support/tools.py), [orchestration](../backend/app/support/service.py), support ask | Verified publicly: contract and fallback smoke. Verified through production-host simulation: 12 grounded fallback answers, zero mismatches. Verified locally or in CI: [support tests](../backend/tests/unit/test_support.py). | External model behavior is implemented but unverified. |
| G1 · Integration races | Implemented · [dispatch](../backend/app/dispatch/service.py), [orders](../backend/app/orders/service.py), worker and status/offer surfaces | Verified locally or in CI: [dispatch races, capacity, expiry and recovery](../backend/tests/integration/test_dispatch.py), [orders and payments](../backend/tests/integration/test_order_lifecycle.py), [identity](../backend/tests/integration/test_identity.py). | Controlled test services. |
| G2 · Configurable simulator | Implemented · [simulator](../backend/app/cli/simulator.py), exercises public APIs | Verified locally or in CI: 200/100 and 300/100. Verified through production-host simulation: 300/100 completed including drain. [Benchmarks](PERFORMANCE.md). | Public run exposed no database audit or peak metrics. |
| Bonus 1 · Route batching | Implemented · [planner](../backend/app/dispatch/routing.py), rider route and tracking | Verified locally or in CI: [routing tests](../backend/tests/unit/test_route_batching.py) and local demonstrations. | Separate public behavioral demo unverified. |
| Bonus 2 · Surge-aware dispatch | Implemented · [pressure policy](../backend/app/dispatch/pressure.py), admin pressure and worker | Verified locally or in CI: [surge tests](../backend/tests/unit/test_surge.py), local expanded-radius nearest eligible selection. | Separate public behavioral demo unverified. |
| Bonus 3 · Distributed rate limit | Implemented · [Redis limiter](../backend/app/core/rate_limit.py), category-specific API surfaces | Verified locally or in CI: [independent clients](../backend/tests/integration/test_redis_rate_limit.py), shared quota, 429, Retry-After and actor isolation. | Separate production quota scenario unverified. |
| Code quality and tests | Implemented · [backend configuration](../backend/pyproject.toml), [frontend](../frontend/package.json), [CI workflow](../.github/workflows/ci.yml) | Verified locally or in CI: lint, formatting, typing, unit and integration tests, frontend build and browser checks. | Documentation and deployed runtime revisions are tracked independently. |
| API documentation | Implemented · [FastAPI application](../backend/app/main.py), `/docs` and `/openapi.json` | Verified publicly: Swagger and exact pinned OpenAPI comparison. | Evaluator-unspecified fields remain documented as compatibility questions. |
| Deployment and migrations | Implemented · [Compose](../compose.production.yaml), [migrations](../backend/alembic/versions), `/health/ready` | Verified publicly: TLS, revision and readiness. Verified locally or in CI: migration upgrade/downgrade coverage. | Single production host. |
| Operational reliability | Implemented · [worker](../backend/app/dispatch/worker.py), [publisher](../backend/app/realtime/publisher.py), [runbook](DEPLOYMENT.md) | Verified publicly: health. Verified through production-host simulation: all orders drained, six services running at final snapshot. Verified locally or in CI: lease and replay tests. | No peak measurements from the production run. |
| Security | Implemented · [auth](../backend/app/auth), [payment](../backend/app/payments), [Caddy](../deploy/Caddyfile), [configuration](../backend/app/core/config.py) | Verified publicly: TLS, denial boundaries and CORS. Verified locally or in CI: ownership, replay and redacted history scan. | Environment secret equality against previously shared local values is unverified. |
| Git and documentation | Implemented · [public history](https://github.com/YashasviJadav03/tomato-live/commits/main/), [spec](SPEC.md), [architecture](../ARCHITECTURE.md), [AI log](AI_USAGE.md) | Verified publicly: repository created December 21, 2026 UTC with genuine development dates December 21–25 and later shipping commits. | Check the exact current documentation commit in Actions. |
| Frontend | Implemented · [SPA routes](../frontend/src/main.tsx), public and role workspaces | Verified publicly: Chromium rendering. Verified locally or in CI: authenticated role actions and tracking. | Current independent public browser verification was read-only. |

## Production benchmark

Seed 3103, 100 riders, 300 orders created in 120 seconds at 2.5 orders/s. The run reports 286 assignments and 246 deliveries during arrival, then 54 more deliveries in drain. All 300 were created, paid, READY, assigned, picked up and delivered. In-window GPS was 19.78/s. READY to observed offer p99 was 4.86 s and READY to assignment p99 was 5.65 s. The simulator recorded zero HTTP 5xx, unexpected 429s or observer violations.

The simulator used HTTPS from the same AWS Lightsail host. Database audit data and operation peaks are absent. The final resource snapshot showed 1,012 MB RAM available and zero swap used, restarts or OOM failures. See [the full measurement record](PERFORMANCE.md#completed-aws-production-host-evaluator-workload).

## Manual submission checklist

- Paste the repository and live application URLs. Include Swagger and this guide where the form allows.
- Paste the three-line description and disclose the scoped benchmark, deterministic support fallback and local bonus evidence.
- Keep credentials out of the form. Reopen the public home and Swagger before sending it.
- Keep the Lightsail instance, static IP, DNS, certificate renewal and backups available through January 31. Observe readiness and host capacity during evaluation. [Operations runbook](DEPLOYMENT.md#operating-the-services)
