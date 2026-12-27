# Tomato Live

[Live application](https://tomato-live-prod.duckdns.org/) ·
[Swagger](https://tomato-live-prod.duckdns.org/docs) ·
[OpenAPI](https://tomato-live-prod.duckdns.org/openapi.json) ·
[Public repository](https://github.com/YashasviJadav03/tomato-live)

[Architecture](ARCHITECTURE.md) · [Performance](docs/PERFORMANCE.md#completed-aws-production-host-evaluator-workload) ·
[Submission and verification](docs/SUBMISSION.md) · [AI usage](docs/AI_USAGE.md)

Tomato Live dispatches food delivery orders to nearby eligible riders and streams
rider movement and ETA to customers. The system is designed for a city with a
50,000-orders-per-day planning target. The public AWS Lightsail release
`26cb06a` passed external HTTPS, frontend, schema and readiness checks.

## Production benchmark highlights

The AWS production-host evaluator run used 100 riders and created 300 orders
in 120 seconds. [Aggregate and measurement limits](docs/PERFORMANCE.md#completed-aws-production-host-evaluator-workload)

| Measure | Result |
| --- | ---: |
| Delivered during arrival / after arrival during drain | 246 / 54 |
| GPS updates accepted per second during arrival | 19.78 |
| READY to rider-observed offer p99 | 4.86 s |
| READY to assignment p99 | 5.65 s |
| HTTP 5xx / unexpected 429s / simulator-observed violations | 0 / 0 / 0 |

The simulator ran on the deployment host over HTTPS. Production database audit
and peak metrics are unavailable. The 50,000-order planning target remains
outside this benchmark.

## Screenshots

| Live operations | Customer tracking | Engineering |
| --- | --- | --- |
| ![Operations dashboard](docs/screenshots/operations-live.png) | ![Customer tracking on mobile](docs/screenshots/tracking-mobile.png) | ![Engineering showcase](docs/screenshots/engineering.png) |

These existing local captures use synthetic accounts and orders.

## Architecture overview

```mermaid
flowchart LR
    Clients["Customer, rider, restaurant, operator"] --> Proxy["Caddy"]
    Proxy --> API["FastAPI and React SPA"]
    API --> DB[("PostgreSQL and PostGIS")]
    Worker["Dispatch worker"] --> DB
    Publisher["Outbox publisher"] --> DB
    Publisher --> Redis[("Redis")]
    API <--> Redis
```

- READY, order history, tracking event and queue insertion share a transaction.
  Separate workers claim due jobs using `SKIP LOCKED` and a fenced lease.
- Rider locks serialize capacity use by valid offers and live assignments.
  A partial unique index enforces one active assignment per order.
- PostgreSQL stores versioned tracking events. Redis wakes subscribers, and
  authenticated SSE can replay missed events or rebuild the current snapshot.
- Local service tests and demos cover route batching, surge-aware dispatch and
  distributed quotas. [Feature-by-feature evidence](docs/SUBMISSION.md#feature-verification-matrix)

## Stack

Python 3.12, FastAPI, Pydantic v2, async SQLAlchemy 2, asyncpg, Alembic, PostgreSQL 16 with PostGIS, GeoAlchemy2, Redis, Uvicorn, PyJWT, and argon2-cffi. uv manages locked dependencies. React, TypeScript, Vite, Tailwind CSS,
TanStack Query, and MapLibre GL JS power the frontend. Ruff, mypy, pytest,
Playwright and GitHub Actions verify the project.

| Path | Contents |
| --- | --- |
| `backend/app/` | API, domain modules, worker, publisher and simulator |
| `backend/alembic/`, `backend/tests/` | Schema migrations and backend checks |
| `frontend/` | React workspaces and browser tests |
| `deploy/`, `.github/workflows/` | Operations and CI |
| `docs/` | Contract, evidence, deployment and interview guide |

## Run locally with Docker Compose

Start Docker Desktop's Linux engine on Windows. For WSL2, enable Docker Desktop integration for the distro or use Docker Engine with Compose. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run from the repository root.

```sh
cd backend
uv python install 3.12
uv sync --locked
uv run --locked python -m app.cli.local_env
cd ..
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps -a
curl.exe -fsS http://127.0.0.1:8000/health/live
curl.exe -fsS http://127.0.0.1:8000/health/ready
```

Use `curl` in WSL2. The initializer uses `.env.example` when creating a local `.env` and fills in missing PostgreSQL, JWT, and payment webhook secrets using the system random source. Existing values are preserved. Compose binds the API, database, and Redis ports to loopback. Change `API_PORT`, `POSTGRES_PORT`, or `REDIS_PORT` in `.env` to resolve host conflicts.

Open [interactive API docs](http://127.0.0.1:8000/docs). The `migrate` service normally shows `Exited (0)` after applying the current revision. Readiness returns HTTP 503 with sanitized dependency statuses during an outage. Route responses carry `X-Request-ID` for correlation. `docker compose down` stops services and retains the database volume.

## Migrations and host development

Run `docker compose run --rm migrate` from the root to apply migrations explicitly, or run the following from `backend/` with the database running.

```sh
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env alembic current
uv run --locked --env-file ../.env alembic check
uv run --locked --env-file ../.env uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Stop the Compose API with `docker compose stop api` first if running the host API on port 8000. Use a separate database for downgrade testing. Downgrading `0003_orders` drops order and payment data. Downgrading `0002_identity` drops identities. The baseline downgrade preserves PostGIS. Provision a migration identity with PostGIS extension privileges when setting up deployment.

Alembic reads PostgreSQL's extension ownership catalog during drift checks. This lets the stock PostGIS image manage its extension tables while Alembic continues to report unexpected application tables.

## Authentication and local demo accounts

From `backend/` after migration, provision the four local demo accounts.

```sh
uv run --locked --env-file ../.env python -m app.cli.demo_accounts
```

The command generates passwords in the ignored `.env.demo.json` at the repository root. Open that file locally and use the credential for the matching email. The accounts are `customer@example.com`, `restaurant@example.com`, `rider@example.com`, and `admin@example.com`. Rerunning the command verifies existing accounts and preserves their credentials. Run it against the local development database.

Use `POST /api/auth/login` with an email and password. Copy the returned `access_token` into Swagger's **Authorize** dialog or send it in the `Authorization: Bearer <token>` header. `GET /api/auth/me` returns the current actor's ID, role, and applicable profile fields. Use `POST /api/eval/actors` for synthetic evaluator credentials. Keep the returned tokens private.

## Evaluation actors

Set `ENABLE_EVAL_ACTORS=true` in the ignored local `.env` when exercising evaluator behavior and rerun `docker compose up -d --wait` to recreate the API with that setting. Set the same flag in the evaluation deployment environment. The route is hidden and returns HTTP 404 when disabled.

When enabled, `POST /api/eval/actors` accepts the [exact request and response contract](docs/SPEC.md#external-api-contract) without an authorization header. It issues time-limited tokens for customers, restaurants, and riders. New riders receive a capacity and need a valid location ping to become dispatch-eligible.

| Setting | Local default or purpose |
| --- | --- |
| `JWT_SECRET` | Required at API startup. Use a randomly generated secret of at least 32 characters. |
| `JWT_ISSUER`, `JWT_AUDIENCE` | `tomato-live` and `tomato-live-api`. |
| `ACCESS_TOKEN_TTL_MINUTES`, `EVAL_TOKEN_TTL_MINUTES` | 60 minutes and 720 minutes. |
| `ENABLE_EVAL_ACTORS` | `false`. |
| `EVAL_MAX_RIDERS`, `EVAL_MAX_RESTAURANTS`, `EVAL_MAX_CUSTOMERS`, `EVAL_MAX_CAPACITY` | 1000 riders, 100 restaurants, 1000 customers, and 20 slots per rider. |
| `POSTGRES_*`, `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD` | Connection settings. The loopback-only Compose Redis uses local unauthenticated access. |
| `CORS_ORIGINS`, `READINESS_TIMEOUT_SECONDS` | JSON array of explicit origins, such as `["http://localhost:5173"]`, and readiness budget per dependency, 2 seconds by default. |

## Checkout and payment smoke test

The [order and payment contract](docs/SPEC.md#order-creation-lifecycle-and-payment) documents both checkout bodies, the role policy, integer INR minor units, and webhook signing. Use Swagger with a customer bearer token to place or retrieve an order and the owning restaurant bearer token to accept a paid order and mark it ready.

Run from `backend/` against the local Compose stack. Set `ENABLE_EVAL_ACTORS=true` in the ignored `.env` and recreate the API before running the smoke test.

```sh
uv run --locked python -m app.cli.local_env
uv run --locked --env-file ../.env python -m app.cli.order_smoke
```

The smoke test creates a new order each time and verifies exactly one recoverable dispatch job. It prints statuses and the order ID. The initializer generates a separate `PAYMENT_WEBHOOK_SECRET` for local development. Recreate the API after adding or changing it. Configure the exact evaluator-provided secret in the evaluation environment. `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` defaults to 300 seconds in either direction.

## Rider location

An authenticated rider posts their own `{"lat":23.0225,"lng":72.5714}` to `/api/riders/{id}/location`. An optional ISO 8601 `recorded_at` with an explicit timezone enables device-order checks. See the [location contract](docs/SPEC.md#rider-location) and [local benchmark commands and results](docs/PERFORMANCE.md).

## Dispatch worker and rider offers

Compose starts a dedicated worker after migrations succeed. Run additional instances with `docker compose up -d --scale worker=2`. Use `docker compose logs -f worker` to see claim, recovery, search latency, capacity contention and offer outcomes. For host development from `backend/`, run `uv run --locked --env-file ../.env python -m app.dispatch.worker`.

Worker settings are listed in `.env.example`. The default process has four concurrent database slots, claims up to four at once, and polls every 250 ms when idle. Jobs lease for 20 seconds. Pending offers expire after 30 seconds. See the [dispatch contract](docs/SPEC.md#dispatch-offer-policy) and [isolated worker smoke and workload](docs/PERFORMANCE.md#phase-4a-dispatch).

## Rider acceptance and fulfillment

Send `POST /api/riders/{id}/offers/{offerId}/accept` with the rider's bearer token and an empty body or `{}`. HTTP 200 includes the offer, assignment, order and rider IDs, the accepted offer state, current order status and original acceptance timestamp. An accepted offer can be retried with the same result identity, including after delivery. A pending offer expires at its PostgreSQL deadline, even if the worker has yet to resolve its row.

The assigned rider can read `GET /api/orders/{id}` for the pickup and delivery points. Send `{"status":"PICKED_UP"}` and then `{"status":"DELIVERED"}` to `POST /api/orders/{id}/status` with that rider's token. Pickup keeps the slot occupied. Delivery releases it and the existing worker retries queued orders on their normal schedule. After delivery the rider can read assignment history with both coordinates omitted. See the [complete contract](docs/SPEC.md#rider-acceptance-and-fulfillment) and [isolated delivery checks](docs/PERFORMANCE.md#phase-4b-fulfillment).

## Customer order tracking

The owning customer can open `GET /api/orders/{id}/track` with their normal bearer token. A stream sends `text/event-stream`. Keep the token in an environment variable or other local client state. PowerShell example with an optional saved cursor from the same order:

```powershell
curl.exe -N -H "Authorization: Bearer $env:TOMATO_CUSTOMER_TOKEN" -H "Last-Event-ID: 12" "http://127.0.0.1:8000/api/orders/$env:TOMATO_ORDER_ID/track"
```

In WSL2 use `curl` and the shell variables `$TOMATO_CUSTOMER_TOKEN` and `$TOMATO_ORDER_ID`. For the first connection omit `Last-Event-ID`. A browser client should use streaming `fetch` with the authorization header. Only owning customers can subscribe, including when an admin can read the ordinary order endpoint.

| SSE event | Meaning |
| --- | --- |
| `snapshot` | Current authorized state on initial connection, after replay and after a visible durable change. |
| `status`, `assignment` | Historical transition metadata in ascending durable version order. Fields are `order_id`, `status`, `assignment_state`, `order_version`, and `occurred_at`. |
| `location`, `availability` | Current state after a newer GPS revision or an online/offline change. These frames carry no SSE ID. |
| `reset` | Current authorized state and a new cursor when the supplied version is ahead or outside the replay window. |

Current-state frames include `order_id`, `status`, `assignment_state`, `rider_id`, `location` (`lat` and `lng`), `location_timestamp`, `location_revision`, `rider_online`, `eta_seconds`, `eta_quality`, `order_version`, and `observed_at`. A numeric SSE ID tracks the order version. GPS revisions are independent and recover through the latest authorized snapshot. Comment heartbeats leave both counters unchanged. Terminal snapshots omit live rider data and close the stream.

Compose starts the outbox publisher alongside the API and dispatch worker. For host development from `backend/`, run `uv run --locked --env-file ../.env python -m app.realtime.publisher`. PostgreSQL retains events for replay. During a Redis outage the gateway periodically reconciles state, location writes continue, and the publisher retries. Configure the production proxy to disable SSE buffering and compression and set its idle timeout above the heartbeat interval. The API image gives existing requests five seconds to finish on shutdown before Uvicorn cancels remaining streams.

ETA uses geodesic distance, a 1.25 road multiplier, 20 km/h, and 120 seconds of pickup handling by default. The estimate carries `eta_quality: "estimated"`. It becomes unavailable when the rider is offline and reaches zero at delivery. Configuration bounds and replay policies are documented in the [tracking specification](docs/SPEC.md#customer-tracking).

## Checks

Run from `backend/`.

```sh
uv lock --check
uv sync --locked
uv pip check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest -m "not integration" --cov=app --cov-report=term-missing
uv run --locked alembic upgrade head --sql
```

For integration tests, have Compose PostgreSQL and Redis running and create a separate database from the repository root. Use your configured PostgreSQL user if it differs from the default.

```sh
docker compose exec -T postgres createdb -U tomato_live -T template0 tomato_identity_test
cd backend
```

PowerShell:

```powershell
$env:POSTGRES_DB = 'tomato_identity_test'
$env:TOMATO_RUN_INTEGRATION = '1'
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env pytest -m integration
Remove-Item Env:POSTGRES_DB, Env:TOMATO_RUN_INTEGRATION
```

WSL2:

```bash
POSTGRES_DB=tomato_identity_test uv run --locked --env-file ../.env alembic upgrade head
POSTGRES_DB=tomato_identity_test TOMATO_RUN_INTEGRATION=1 uv run --locked --env-file ../.env pytest -m integration
```

## Feature checklist

- [x] Application foundation, health checks, repeatable infrastructure, and database migrations
- [x] Identity, password authentication, bearer authorization helpers, and evaluation actors
- [x] Orders, transactional idempotency, signed mock payments, and READY enqueueing
- [x] Rider location ingestion and indexed, freshness-aware candidate selection
- [x] Dispatch workers, capacity reservations, pending offers, and reassignment
- [x] Atomic offer acceptance, rider fulfillment, capacity release, and PostgreSQL race coverage
- [x] Authenticated SSE, outbox publication, reconnect recovery, and baseline ETA
- [x] Grounded customer support and admin delay inspection
- [x] Configurable simulator and local evaluator workload
- [x] Role-aware frontend, operations and engineering showcase
- [x] Public HTTPS, deployed release smoke and six-order workload
- [x] Full production evaluator aggregate recorded

See the [deployment guide](docs/DEPLOYMENT.md) for release and recovery steps.

See [architecture](ARCHITECTURE.md), [specification](docs/SPEC.md), [phase status](docs/STATUS.md), and [AI usage](docs/AI_USAGE.md).

## Phase 6 bonus capabilities

- **Intelligent batching:** `GET /api/riders/{id}/route` (owning rider only) shows accepted-order stops, estimated distance, savings and ETAs. Only compatible pairs are optimized; other orders remain capacity-safe and sequential.
- **Surge-aware dispatch:** `GET /api/admin/dispatch/pressure?lat=23.0225&lng=72.5714` (admin only) reports actual local waiting orders, available slots and the search/retry policy. Surge never changes prices.
- **Distributed quotas:** Redis token buckets by verified actor or trusted peer source, with HTTP 429 and Retry-After. Health and documentation are exempt.

All three flags default to enabled. Phase 8 exercised them over local HTTP with real PostgreSQL and Redis. See [.env.example](.env.example), the [bonus specification](docs/SPEC.md#phase-6-bonus-contracts) and the [observed demonstrations](docs/PERFORMANCE.md#stand-alone-bonus-demonstrations).

## Phase 7: Grounded order support

Customers can call POST /api/support/ask with a Bearer token and JSON:
`{"order_id":"<owned UUID>","question":"Why is my order late?"}`.
The optional `message` alias is accepted instead of `question` (1–512 characters).
An explicit `order_id` controls selection. Without it, support uses a single UUID in
the question or exactly one active owned order. Ambiguous requests ask for clarification.
A missing/invalid token is 401, non-customer role is 403, and absent/unowned
orders are concealed as 404. Invalid payloads are 422.

The response includes answer, order_id, status, eta_seconds, delay_reason,
tools_used, grounded, response_mode, order_version and structured delay evidence.
Clarification has grounded=false and no order facts. The delay object distinguishes
operational_stage, reason and confirmed_delay (an internal dispatch threshold,
not a promised delivery deadline); ETA is nullable and shares the tracking
snapshot, including batch-aware estimates.

Admins can GET /api/admin/orders/{id}/delay. Both endpoints are read-only and
do not expose private coordinates, customer identities or other order IDs.

### Optional real model

Default: SUPPORT_PROVIDER=disabled; deterministic support works with no API key.
To enable genuine OpenAI-compatible function calling, put the following in your
private .env file, not in Git, and restart the API:

    SUPPORT_PROVIDER=openai_compatible
    SUPPORT_MODEL=llama-3.3-70b-versatile
    SUPPORT_BASE_URL=https://api.groq.com/openai/v1
    SUPPORT_API_KEY=<your authorized provider key>

See [Groq tool use](https://console.groq.com/docs/tool-use/overview).
The provider receives only server-generated status, ETA or delay cues and the bounded
results of tools it calls. Free-form question text, identifiers and coordinates stay
in the application. The final provider response selects an intent. The server renders
the factual answer. Missing credentials, provider errors, invalid tool calls, timeouts,
saturation and Redis outages use `deterministic_fallback`.
Provider requests require a successful distributed support quota debit; disabling
rate limiting also disables provider usage. Default quota 10 per actor per
60 seconds, 2 concurrent provider requests per API process, 8-second overall
provider budget and 5 model-requested tool calls.

Reproduce synthetic evaluation from backend:
`uv run --locked python support_eval.py` and
`uv run --locked pytest tests/unit/test_support.py -q`.
The isolated real HTTP exercise uses `uv run --locked --env-file ../.env python -m app.cli.support_exercise`.
See the [evaluation results and setup](docs/PERFORMANCE.md#phase-7-evaluation-december-23-2026).

## Phase 8: Run the simulator

The simulator uses public HTTP APIs and an isolated local stack. It runs the
full order lifecycle with paced arrivals, moving riders, authenticated
tracking and sampled support answers. Start the isolated stack using the
[measurement runbook](docs/PERFORMANCE.md#phase-8-mixed-workloads), then run
from `backend/`:

```powershell
$env:POSTGRES_DB = 'tomato_simulator_bench'
uv run --locked --env-file ../.env python -m app.cli.simulator --mode standard --local-db
uv run --locked --env-file ../.env python -m app.cli.simulator --mode evaluator --local-db
uv run --locked --env-file ../.env python -m app.cli.simulator_recovery
```

Use `--help` for count, arrival, concurrency, movement, tracking, support,
seed and drain options. From WSL2, export `POSTGRES_DB=tomato_simulator_bench`
and run the same uv commands. Use `--allow-remote --url https://YOUR_HOST`
only for an authorized test deployment. Provide its configured mock payment
secret via the environment and omit `--local-db`. Keep result files outside the
working tree or untracked. The [runbook](docs/PERFORMANCE.md#phase-8-mixed-workloads)
also gives the standalone bonus, payment and support verification commands.

## Phase 9B web console

Use Node.js 22 and the locked frontend dependencies. Start the API, worker and
outbox publisher using the current backend source. The Vite proxy defaults to
the API on port 8000.

```powershell
docker compose up -d --wait --build
Set-Location frontend
npm ci
npm run dev -- --host 127.0.0.1
```

Open [the local console](http://127.0.0.1:5173). Set
`TOMATO_API_PROXY=http://127.0.0.1:<port>` in the Vite process environment
when using a different loopback API. The console links to Customer, Rider,
Restaurant, Engineering and Swagger. Use a provisioned admin account for the
operator feed. Sessions use bearer tokens held in memory, so reloads require
sign-in.

### Synthetic demo

1. Enable evaluation actors in the local environment and open **Synthetic
   demo**. Start the demo, then create an order in the customer portal.
2. Copy its full order ID. Pay the synthetic order from `backend/` using the
   same development backend and ignored environment file. If needed, set the
   same `POSTGRES_DB` and pass the API listener with `--port`.

   ```powershell
   uv run --locked --env-file ../.env python -m app.cli.demo_payment ORDER_UUID
   ```

3. Switch to Rider and send a synthetic location. Switch to Restaurant,
   wait for verified payment, accept the order and mark it ready.
4. Switch back to Rider, take the offer, confirm pickup and complete delivery.
   In Customer, inspect tracking and ask a support question. For a continuous
   operator walkthrough, use an admin session in a separate tab. Open the
   delivery in an independently authenticated customer tab to observe live SSE.

The payment command only accepts an unpaid, 100-minor-unit order between
evaluation actors in a loopback database. It uses the existing signed
webhook. The mixed workload simulator remains the tool for sustained runs.

### Frontend checks

From `frontend/`, run `npm ci`, `npm run lint`, `npm run typecheck`,
`npm test` and `npm run build`. For the synthetic browser lifecycle, point
`TOMATO_API_PROXY` at an isolated local API with evaluation actors, worker and
publisher running. Supply its mock `PAYMENT_WEBHOOK_SECRET` through the test
runner environment. The optional `TOMATO_E2E_ADMIN_PASSWORD` enables
operator coverage using the isolated local `admin@example.com` account.
Install Playwright Chromium with `npx playwright install chromium` or set
`PLAYWRIGHT_CHROME` to a local Chromium executable. Run `npm run test:e2e`.

MapLibre uses OpenFreeMap with OpenStreetMap attribution. If external map tiles
fail, order, offer, ETA and route data remain available in text.
[Map provider terms](https://openfreemap.org/tos/) ·
[Production web integration](docs/DEPLOYMENT.md#frontend-release)

### Browser captures

The authenticated captures use real local backend data from dedicated
synthetic accounts.

[Control center](docs/screenshots/control-center.png) ·
[Live operations](docs/screenshots/operations-live.png) ·
[Mobile tracking](docs/screenshots/tracking-mobile.png) ·
[Rider portal](docs/screenshots/rider-portal.png) ·
[Restaurant portal](docs/screenshots/restaurant-portal.png) ·
[Engineering](docs/screenshots/engineering.png)
