# Tomato Live project specification

Tomato processes 50,000 food delivery orders per day in one city. When food is ready, the nearest eligible available rider must be offered the order within seconds. Each order can have at most one active assignment, each rider stays within capacity, and customers receive live rider locations and updated ETAs.

## Evaluation and delivery

- The backend API is the highest priority. Automated tests run against the live deployment, followed by a 20-minute technical walkthrough.
- Scope includes all mandatory and good-to-have requirements and all three bonuses. The additional differentiation items below are planned.
- Develop December 21–25, 2026. Perform final verification December 26. Submit by December 27, 2026 at 11:59 PM IST. Keep deployment available through January 31, 2027.
- The final Git repository must be public with genuine commits across five development days. Keep honest records of dates, benchmarks, tests, AI use and completion.
- [Public deployment evidence](SUBMISSION.md) records the December 27 release and distinguishes verified behavior from unresolved evaluator expectations. The [AWS production-host measurements](PERFORMANCE.md#completed-aws-production-host-evaluator-workload) document the completed evaluator profile.

## Approved stack

Use Python 3.12, FastAPI, Pydantic v2, pydantic-settings, SQLAlchemy 2.x async, asyncpg, Alembic, PostgreSQL 16, PostGIS, redis-py asyncio, Uvicorn and uv. Add GeoAlchemy2 with spatial models. Use Ruff, mypy, pytest, pytest-asyncio, HTTPX, pytest-cov and GitHub Actions. Add Hypothesis when a property-based test needs it. Use Docker and Docker Compose.

The implemented frontend uses React, TypeScript, Vite, Tailwind CSS, MapLibre GL JS and TanStack Query. Keep one modular monolith with an independently runnable worker. The architecture excludes Kafka, Kubernetes, Celery, RabbitMQ and microservices.


## External API contract

Use these public URLs. In FastAPI, write path parameters with braces, e.g. `/api/orders/{id}`. Keep endpoints directly under `/api`. Interactive OpenAPI documentation is at `/docs`. Order JSON includes `id`, `status` and `total`.

| Method and path | Supplied requirements |
| --- | --- |
| `POST /api/orders` | Requires `Idempotency-Key`. |
| `POST /api/orders/:id/status` | Update order lifecycle status. |
| `POST /api/riders/:id/location` | Ingest a rider location ping. |
| `POST /api/riders/:id/offers/:offerId/accept` | Accept an offer atomically. |
| `GET /api/orders/:id` | Return authorized order data. |
| `GET /api/orders/:id/track` | Authenticated, per-order Server-Sent Events stream. |
| `GET /api/riders/:id/offers` | Return the offer list below. |
| `POST /api/eval/actors` | HTTP 200 with the exact shapes below when enabled. Accepts unauthenticated requests. |
| `POST /api/auth/login` | Project-defined password login with email and password. |
| `GET /api/auth/me` | Project-defined bearer-authenticated identity and applicable profile fields. |
| `POST /api/payments/webhook` | Verify and process the signed event below. |
| `POST /api/support/ask` | Answer status and delay questions using real, authorized order data through tool calls. |

Password login uses `POST /api/auth/login` with a password-enabled actor.

```json
{"email": "customer@example.com", "password": "<password>"}
```

A successful login returns HTTP 200 with the following shape. `expires_in` reflects the configured lifetime in seconds.

```json
{
  "access_token": "<JWT>",
  "token_type": "bearer",
  "expires_in": 3600,
  "actor": {"id": "13255e48-1565-4e9a-bc25-416711651375", "role": "customer"}
}
```

`GET /api/auth/me` requires `Authorization: Bearer <JWT>`. It returns `id` and `role`, plus `rider_capacity` for a rider profile or `restaurant_name` for a restaurant profile.


Offer list response

```json
{
  "offers": [
    {"offer_id": "...", "order_id": "..."}
  ]
}
```

Evaluation actor request

```json
{
  "riders": 100,
  "restaurants": 10,
  "customers": 200,
  "near": {"lat": 23.0225, "lng": 72.5714},
  "rider_capacity": 2
}
```

Evaluation actor response

```json
{
  "riders": [{"id": "...", "token": "...", "capacity": 2}],
  "restaurants": [{"id": "...", "token": "..."}],
  "customers": [{"id": "...", "token": "..."}]
}
```

`ENABLE_EVAL_ACTORS` defaults to false. A disabled deployment returns HTTP 404 and omits the route from OpenAPI. Enable it on the evaluation deployment. The enabled route requires no login, bearer token, or additional header. Categories accept nonnegative integer counts and return empty arrays when the count is zero. The coordinates must be finite with latitude in [−90, 90] and longitude in [−180, 180]. Capacity must be positive. Count defaults cap a request at 1000 riders, 100 restaurants, and 1000 customers with up to 20 slots per rider. Environment settings can adjust those caps.

Actors are generated in one transaction with new UUIDs and time-limited JWTs. Evaluation actors are token-only and can never have the admin role. Restaurant pickup points start at the supplied center. Rider locations are unset until the rider sends a valid ping.

Webhook body

```json
{
  "id": "...",
  "type": "payment.succeeded",
  "data": {"order_id": "...", "amount": 100}
}
```

The header is `X-Signature: t=<unix seconds>,v1=<hex signature>`. Compute HMAC-SHA256 over the exact timestamp text, an ASCII period and the original raw request body bytes. The evaluator supplies a required webhook secret. Store it exclusively in deployment environment variables. Keep it out of tracked files, docs, fixtures, logs and Git history.

## Order creation, lifecycle, and payment

These checkout forms are project conventions pending confirmation of the evaluator's full schema and units. Currency defaults to INR. All money uses integer minor units, with a positive order total of at most 1,000,000,000,000. Each item has a positive unit price and quantity from 1 to 1000. Itemized orders allow up to 100 items and calculate the total on the server. A supplied total must match the item sum.

```json
{
  "restaurant_id": "13255e48-1565-4e9a-bc25-416711651375",
  "items": [{"name": "Paneer Tikka", "quantity": 2, "unit_price": 15000}],
  "delivery_location": {"lat": 23.0225, "lng": 72.5714}
}
```

```json
{
  "restaurant_id": "13255e48-1565-4e9a-bc25-416711651375",
  "total": 30000,
  "delivery_location": {"lat": 23.0225, "lng": 72.5714}
}
```

The minimal form assigns a mock checkout amount and stores no items. An authenticated customer supplies `Idempotency-Key` with 1–128 visible ASCII characters and no whitespace. A customer/key pair returns the original HTTP 201 snapshot after matching retries even if the order has advanced. Different normalized payloads return HTTP 409 with `IDEMPOTENCY_CONFLICT`. Different customers can share a key. Failed checkout transactions release the key.

`GET /api/orders/{id}` returns the order, items, status and payment state, currency, restaurant, and lifecycle timestamps. The owning customer and restaurant can see delivery coordinates. Explicit operational admin reads omit delivery coordinates. Assigned riders can see their own order according to the [assignment access policy](#rider-acceptance-and-fulfillment). Ownership mismatches return 404.

`POST /api/orders/{id}/status` accepts `{"status":"ACCEPTED"}` or a cancellation with `{"status":"CANCELLED","reason":"Item unavailable"}`. Repeated or illegal transitions return HTTP 409 with `INVALID_ORDER_TRANSITION`. Cancellation rules are project policy.

| Transition | Authorized actor and prerequisite |
| --- | --- |
| PLACED → ACCEPTED | Owning restaurant. Unpaid orders return 409 with `PAYMENT_REQUIRED`. |
| ACCEPTED → READY | Owning restaurant. The paid transition commits with exactly one pending dispatch job. |
| PLACED → CANCELLED | Owning customer or restaurant. |
| ACCEPTED → CANCELLED | Owning restaurant with a nonempty reason. |
| READY → PICKED_UP | Active rider assigned to the paid order. The assignment must be ACTIVE and continues to occupy its slot. |
| PICKED_UP → DELIVERED | Same assigned rider. The assignment must be PICKED_UP. Committing both states releases its slot. |

There is no admin transition override. DELIVERED and CANCELLED are terminal. READY, PICKED_UP, and DELIVERED cannot be cancelled.

The payment webhook accepts a body of at most 16 KiB. To sign it, compute HMAC-SHA256 with `PAYMENT_WEBHOOK_SECRET` over the ASCII Unix timestamp, a literal period, and the unmodified body bytes. Hex-encode the digest and send `X-Signature: t=<timestamp>,v1=<hex>`. The default freshness window is ±300 seconds. Missing, malformed, ambiguous, forged, or stale signatures return 401 without consuming the event ID. Configure the exact provided evaluator secret on the evaluation deployment.

A valid matching payment returns HTTP 200 and sets payment state to SUCCEEDED while preserving fulfillment state. Reusing a processed event ID returns 409 with `PAYMENT_EVENT_REPLAYED`, including reuse for another order. Another event for a paid order returns `ORDER_ALREADY_PAID`. Wrong amounts return `PAYMENT_AMOUNT_MISMATCH`. Verified late payments are recorded and flagged for refund review. Cancelling an already paid order sets the same flag. The lifecycle remains CANCELLED and refund processing is pending.

## Rider location

`POST /api/riders/{id}/location` accepts a bearer token for the active rider identified in the path. Other roles receive HTTP 403 and mismatched rider IDs are concealed with HTTP 404. Coordinates accept finite numbers in the global latitude and longitude ranges. Unknown fields and boolean coordinates are rejected.

```json
{"lat": 23.0225, "lng": 72.5714}
```

The HTTP 200 body includes `rider_id`, `accepted`, `last_seen_at`, and `revision`. Optional `recorded_at` is an ISO 8601 observation time with a timezone. Timestamps more than 60 seconds old or five seconds ahead of the PostgreSQL statement time return HTTP 422. Within that window, duplicate and older device observations return `accepted: false` without changing the row, freshness, or revision. An untimestamped ping is accepted in database write order and preserves the device timestamp watermark. Device times never define online status.

Candidates require `last_seen_at > statement_timestamp() - interval '60 seconds'`. At exactly 60 seconds, riders are offline. Candidate selection is internal and respects active rider accounts, distance from the restaurant pickup, exclusions, and an exact-distance sort with UUID tie breaking.

## Dispatch offer policy

`GET /api/riders/{id}/offers` returns HTTP 200 for the authenticated active rider matching the path.

```json
{"offers":[{"offer_id":"<uuid>","order_id":"<uuid>"}]}
```

The array is empty when there are no pending offers valid at PostgreSQL statement time. Entries sort by creation time and offer UUID. Missing or invalid authentication returns 401, other roles return 403, and another rider's path returns 404.

Offers reserve one slot for exactly 30 seconds. At expiry they stop counting toward capacity and vanish from reads even if their stored state is still PENDING. The worker explicitly resolves an expired row before issuing a replacement. It prefers never-tried eligible riders before making another offer to a previously tried rider. A resolved rider can be reconsidered after a 10-second default cooldown. Existing offers remain visible during their window to active owners even if location freshness subsequently drops. Acceptance revalidates freshness, activity, ownership, capacity and expiration under lock.

An unavailable rider pool reschedules the READY order with bounded jittered backoff. Jobs remain recoverable. Signed payment and READY are required to issue a reservation.

## Rider acceptance and fulfillment

`POST /api/riders/{id}/offers/{offerId}/accept` requires the owning active rider's bearer token. Send no body or `{}`. The project-defined HTTP 200 response uses UUIDs and a UTC timestamp. The evaluator brief specifies the route and leaves its response schema open.

```json
{
  "offer_id": "<uuid>",
  "order_id": "<uuid>",
  "assignment_id": "<uuid>",
  "rider_id": "<uuid>",
  "status": "ACCEPTED",
  "order_status": "READY",
  "accepted_at": "2026-12-22T09:30:00Z"
}
```

A replay of the same accepted offer returns the original assignment ID and timestamp, with the current order status. It performs no writes even after delivery or after the original deadline. New acceptance requires database time strictly before `expires_at` after all row lock waits. The worker resolves expired offers. A live offer loses its reservation if the rider becomes ineligible during acceptance. That revocation and immediate requeue commit before HTTP 409. A fresh eligible rider who moves outside the initial search radius keeps the reservation. The capacity check counts all live holds and assignments except the hold being converted, then adds the proposed assignment.

| HTTP | Acceptance errors |
| --- | --- |
| 401 | `AUTHENTICATION_REQUIRED` or `INVALID_TOKEN` for missing or invalid authentication. |
| 403 | `FORBIDDEN` for authenticated non-riders. |
| 404 | `NOT_FOUND` for a missing offer or ownership mismatch. |
| 409 | `OFFER_EXPIRED`, `OFFER_REVOKED`, `RIDER_INELIGIBLE`, `ORDER_NOT_READY`, or `ORDER_ALREADY_ASSIGNED` for a conflict. |

Authorized order reads add an optional `assignment` object with `id`, `rider_id`, `state`, and `accepted_at`. The order fields `picked_up_at` and `delivered_at` appear once recorded. A rider with a pending offer or without their own assignment receives 404 for GET and status updates. The assigned rider sees `pickup_location` and `delivery_location` as latitude and longitude while the assignment is ACTIVE or PICKED_UP. Delivered history remains visible to that rider with both points omitted. The original idempotent creation response remains the checkout snapshot.

Send `{"status":"PICKED_UP"}` or `{"status":"DELIVERED"}` to the existing status endpoint using the assigned rider's bearer token. Both transitions update the assignment, order, history and outbox atomically. An inconsistent assignment transition returns 409 `INVALID_ASSIGNMENT_TRANSITION`. The committed delivery releases one slot. The worker continues scheduled retries for queued orders, using backoff to avoid polling an unavailable rider continuously.

## Customer tracking

`GET /api/orders/{id}/track` takes the owning customer's bearer JWT and returns `text/event-stream`, `Cache-Control: no-store, no-cache, no-transform`, and `X-Accel-Buffering: no`. Missing and invalid authentication return 401. Other customer orders and missing orders return 404. Riders, restaurants, and admins receive 403. Admin tracking would require a separate operations route. Account activity, ownership and customer role are rechecked during reconciliation. The stream closes on loss of authorization, JWT expiry, terminal status, disconnect, or a timed-out write.

Current-state `snapshot`, `reset`, `location`, and `availability` frames use the same typed fields documented in the [tracking API guide](../README.md#customer-order-tracking). `status` and `assignment` are historical metadata. They include the status and optional assignment state at that event's version, and omit location and rider identity. Dispatch offers and payment bookkeeping advance the private order version. The public stream reports lifecycle and accepted assignment changes. Replay runs before a current snapshot on a resumed connection.

Save the last numeric SSE ID for this order and send it in `Last-Event-ID` on reconnect. IDs come from durable order versions. Snapshots checkpoint the current version if the preceding frame did not already carry it. A malformed cursor returns 422 `INVALID_EVENT_CURSOR`. A version ahead of the order or older than the replay limit produces a `reset` snapshot. GPS updates and heartbeat comments carry no ID. A GPS revision identifies the latest stored point for a rider. Intermediate pings may coalesce under backpressure, and reconnect returns the latest authorized point.

Rider fields are null before assignment. During active fulfillment a fresh location is exposed only to the owning customer. At 60 seconds without a valid ping, availability becomes offline and the location and ETA are cleared. The last observation timestamp and revision may remain for offline diagnostics. Terminal orders emit a final snapshot and close. Delivery sets ETA to zero and cancellation leaves it null.

The baseline has three quality values, `estimated`, `complete`, and `unavailable`. READY with a fresh active rider uses rider-to-pickup plus pickup-to-destination geodesic distance and pickup handling. PICKED_UP uses rider-to-destination distance. PLACED, ACCEPTED, unassigned READY and offline delivery have unavailable estimates.

| Setting | Default and allowed range |
| --- | --- |
| `TRACKING_SPEED_KMH` | 20, from 3 to 100 |
| `TRACKING_ROAD_MULTIPLIER` | 1.25, from 1 to 4 |
| `TRACKING_PICKUP_SECONDS` | 120, from 0 to 1,800 |
| `TRACKING_RECONCILE_SECONDS` | 5, from 0.25 to 30 |
| `TRACKING_HEARTBEAT_SECONDS` | 15, from 0.25 to 60 |
| `TRACKING_SEND_TIMEOUT_SECONDS` | 5, from 0.25 to 30 |
| `TRACKING_MAX_STREAMS` | 256 per API process, from 1 to 5,000 |
| `TRACKING_READ_CONCURRENCY` | 4 background snapshot reads per API process, from 1 to 10 |
| `TRACKING_REPLAY_LIMIT` | 100 versions, from 1 to 1,000 |
| `REALTIME_PUBLISH_TIMEOUT_SECONDS` | 0.25, from 0.05 to 2 |
| `OUTBOX_BATCH_SIZE` | 32 rows, from 1 to 128 |
| `OUTBOX_IDLE_SECONDS` | 0.25, from 0.05 to 10 |

## Mandatory scope

### M1. Authentication and authorization

Use JWT authentication for customer, restaurant, rider, and admin roles. Phase 1 implements identity, password login, bearer authentication, role and ownership helpers, consistent errors, and evaluation actor generation. M1 also requires applying these checks to later business endpoints.

Project authorization policy for future routes

- Customers create orders and can read, track, and ask support about their own orders.
- Restaurants view their own orders, accept them when paid, and mark their own accepted orders ready.
- Riders update their own location, view and accept their own offers, and update pickup and delivery of assigned orders.
- Admins can access explicitly authorized operational data and operations. Every role uses the same identity boundary and admins have no automatic impersonation permission.
- Unauthenticated calls return HTTP 401 with a bearer challenge. Role and visible ownership failures return HTTP 403. Protected lookups can return HTTP 404 to conceal resource existence.

### M2. Order lifecycle

Progress through `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`. Define explicit cancellation rules. Keep payment state separate and require successful payment before restaurant acceptance. Create orders transactionally and idempotently, validate a request fingerprint, handle concurrent duplicates safely and record auditable status history.

### M3. Location management

Ingest pings at a five-second cadence. Store latest points as PostgreSQL PostGIS geography with indexed radius queries and efficient upserts. Use server-authoritative freshness, mark a rider offline after 60 seconds without a valid ping and exclude stale riders directly in candidate selection.

### M4. Dispatch

Run selection asynchronously in an independently runnable worker backed by a durable PostgreSQL queue. Insert the dispatch job atomically with READY. Claim jobs using `FOR UPDATE SKIP LOCKED`. Choose the nearest eligible available rider within a radius, issue offers valid for 30 seconds, and try another eligible rider after expiry. Enforce capacity across transactions and one active assignment per order. Accept offers atomically using consistent lock ordering and database-authoritative expiration after locking. Define pending offer reservations. Use leases, retries, crash recovery and idempotent worker behavior. Avoid starvation and unnecessary busy polling.

### M5. Live tracking

Authenticate per-order SSE and validate customer ownership. Stream rider locations, order status and dynamic ETA. Send heartbeats and support reconnect and recovery. Use a transactional outbox for important durable events and Redis Pub/Sub for realtime fan-out. Recover through database snapshots or persisted events. Keep tokens out of URLs.

### M6. Payments

Use a mock provider, verify the exact raw body with HMAC-SHA256 and constant-time signature comparison, enforce timestamp freshness and reject malformed or forged signatures. Use unique provider event IDs for replay protection, verify the order and exact amount, and change payment state atomically. Use integer minor units or another explicit exact monetary policy. Currency arithmetic must exclude floating point.

### M7. AI support

Use a real tool-calling workflow. Verify order ownership before tool execution and ground answers in database facts. Classify delays for operations. Supply a deterministic fallback when the LLM is unavailable. Resist prompt injection, redact tool execution logs, and keep the provider integration replaceable. Never fabricate status or ETA.

## Good-to-have scope

- **G1. Integration tests** Exercise real database races, duplicate assignment prevention, capacity contention, expiration, concurrent idempotency, payment replay, worker recovery and authorization boundaries.
- **G2. Simulator** Support a 200-order and 100-moving-rider scenario and a configurable evaluation scenario of 300 orders and 100 riders over 120 seconds. Use public APIs to simulate restaurant actions, signed mock payments, rider offer acceptance, moving coordinates, pickup and delivery. Use a reproducible seed, exercise reassignment and capacity turnover, and report measured results and invariant violations.

## Bonus scope

1. **Two-order batching** Enforce pickup and delivery precedence, calculate additional travel distance, apply a maximum detour, route within capacity and protect deliveries from delay.
2. **Surge-aware assignment** Estimate demand and supply geographically, adapt radius and retry behavior, prioritize waiting orders and preserve nearest eligible rider expectations.
3. **Distributed rate limiting** Use Redis, define limits by endpoint category, return `Retry-After`, accommodate evaluator bursts and document Redis outage policy.

## Additional differentiation

Dispatch decision timelines, order event history, assignment explanations, operational metrics including queue health and dispatch latency, a live operations frontend, customer tracking UI and interactive simulation controls with safeguards.

## Compatibility questions

- Confirm evaluator-defined schemas for order creation, status changes, location pings, offer acceptance and support questions, plus the corresponding response/status codes and extra required order fields.
- Confirm ID types, exact money units/currency, webhook freshness and retry expectations, lifecycle role and cancellation rules, and idempotency response and conflict semantics.
- Confirm authentication endpoint conventions, token transport for tracking, SSE event names, payloads and reconnect semantics, and exact AI tool names and argument/response schemas.
- Confirm any environment-specific limits needed beyond the supplied actor generation workloads. Preserve the unauthenticated enabled route and its exact request and response fields.
- Confirm deployment submission metadata, test login requirements and evaluator acceptance criteria for the bonuses. Track assumptions as proposed until confirmed.

## Phase 6 bonus contracts

### Rider route

`GET /api/riders/{id}/route` requires a valid rider bearer token and its matching rider ID (403 for other roles, 404 for another rider). The JSON fields are:

- `classification`: EMPTY, UNAVAILABLE (missing or stale location), SEQUENTIAL, or BATCHED.
- `reason`, `active_assignment_count`.
- `stops`: remaining accepted-order stops (order_id, kind PICKUP/DROPOFF, coordinates lat/lng, arrival_seconds, leg_distance_meters); no pending offers.
- `total_distance_meters`, `total_duration_seconds`, `baseline_distance_meters`, `distance_saved_meters` are null if unavailable/empty.
- `eta_seconds` and `additional_delay_seconds`: maps keyed by accepted order UUID. Negative delay is an improvement.

For two unpicked orders A and B, six valid sequences preserve each pickup before its drop-off: PA DA PB DB, PA PB DA DB, PA PB DB DA, PB DB PA DA, PB PA DB DA, PB PA DA DB. Already-picked-up orders retain only drop-off stops. The sequential baseline follows acceptance timestamp then UUID. The first commitment must not be delayed by more than 180 seconds or 25% of its baseline ETA, whichever is smaller. Candidates must save at least 50 estimated meters; the lowest-distance feasible sequence wins deterministically using precedence-preserving enumeration. Pickup handling is 120 seconds by default, distance is great-circle times 1.25, and effective speed is 20 km/h. This is an estimator, not a routing-network measurement. If either pair constraint fails, use sequential planning. Pending offers are considered provisionally in the worker but never exposed in the accepted route. The existing SSE schema remains intact: a paired ETA can change without a cursor increment, emitted as an unversioned snapshot during reconciliation.

### Admin dispatch pressure

`GET /api/admin/dispatch/pressure?lat=...&lng=...` requires admin bearer authentication and finite validated coordinates. Returns waiting_orders, available_slots, demand_to_supply_ratio (null at zero supply), zero_supply, surge_level, effective_radius_meters, retry_seconds, observed_at. Demand counts paid READY orders inside the base pickup radius without active assignments or live offers. Supply sums nonnegative remaining slots of geographically nearby fresh active riders after active assignments and unexpired offers. Empty demand is NORMAL even with zero supply. NORMAL means demand <= supply; ELEVATED means supply < demand <= 2 times supply; HIGH means demand > 2 times supply. By default the search radius is 5/7.5/10 km respectively (bounded by max of base and configured maximum) and retry base is 2/1.5/1 seconds, followed by existing bounded exponential backoff and jitter. Candidate order remains exact nearest eligible with UUID ties. Pressure never determines whether capacity, ownership, or freshness is valid.

### Rate limits

Token bucket defaults below are burst capacity and refill per 60 seconds, not a sliding-window count. All deployed API instances must share Redis, namespace and limits.

| Category | Tokens per minute | Principal |
| --- | ---: | --- |
| Rider location | 120 | Verified actor |
| Offer polling | 240 | Verified actor |
| Offer acceptance | 60 | Verified actor |
| Order creation | 120 | Verified actor |
| Order status | 240 | Verified actor |
| Reads (orders, auth/me, rider route, admin pressure and order delay) | 600 | Verified actor |
| Customer support | 10 | Verified actor |
| SSE connection initiation | 60 | Verified actor |
| Login | 10 | Trusted peer source |
| Evaluation provisioning | 20 | Trusted peer source |
| Payment webhook | 6000 | Trusted peer source |

HTTP 429 uses existing error envelope with RATE_LIMIT_EXCEEDED and integer Retry-After seconds. Redis failures time out within the default 150 ms limiter budget: authenticated core endpoints and webhook fail open, login and provisioning return 503 RATE_LIMIT_UNAVAILABLE with Retry-After. HMAC and replay checks remain authoritative. The default Docker server disables forwarding-header processing; no application code trusts arbitrary X-Forwarded-For. Behind a proxy, configure only known trusted proxies and strip spoofed headers upstream. Health, docs and individual SSE events are exempt.

## Phase 7 support contracts

POST /api/support/ask (customer only) and GET /api/admin/orders/{id}/delay
(admin only) implement M7. The documented response names and tool names are
project decisions, not evaluator-specified details. Request schema: optional
order_id UUID, question (message alias) with 1–512 characters, nonblank,
no extra fields. An explicit UUID selects the order. Without it, a single
identifiable UUID or unique active owned order may be resolved. Multiple or no
matches require clarification. An unowned or missing selected order returns 404.

The response mode is llm_tools only after successful provider tool invocation
and intent parsing, deterministic_fallback otherwise, or clarification with
grounded=false and nullable order fields. Safe snapshot evidence includes
order status/payment, assignment state and freshness, ETA quality, observed time, stage
duration, expired/pending offers, dispatch attempts and measured local pressure.
The admin path shares the classification without exposing coordinates.
Provider calls require a successful Redis quota debit. A Redis outage preserves
deterministic answers. The provider receives coarse intent cues and scoped tool
results, and the server renders the answer.
The default provider is disabled. See README and architecture for configuration,
grounding contract, thresholds and limitations.

## Phase 8 workload contract

- G2 standard mode schedules 200 orders and 100 capacity-two riders. Evaluator
  mode schedules 300 orders at 0.4-second intervals across a 120-second arrival
  window with the same rider count and capacity. Both use real JWTs, signed
  payments and public lifecycle routes. Five-second GPS intervals are staggered.
- Arrival schedule, HTTP completion and drain are recorded independently.
  Movement uses accelerated synthetic travel at the simulator's GPS cadence.
  Tracking ETA remains the real application's estimate for reported positions.
- Portable verification uses API and SSE observations. An optional isolated
  PostgreSQL audit samples committed invariants and checks durable records. The
  normal workload excludes intentional faults. The recovery exercise separately
  covers expired offers, duplicate acceptance and rider reconnection.
- The CLI requires explicit HTTPS authorization for remote workloads and
  accesses PostgreSQL only for explicitly selected isolated local verification.
  The application exposes no simulator control endpoint.
