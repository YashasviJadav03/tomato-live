# Tomato Live architecture

## System boundaries

The FastAPI process serves health, identity, evaluation actors, orders, payment webhooks, rider locations, fulfillment, and authenticated customer tracking. Its lifespan owns the connection resources, password verifier, and shared Redis subscriber.

```mermaid
flowchart LR
    Client["Clients and evaluator"] --> API["FastAPI"]
    API -- "Identity and profile reads and writes" --> DB[("PostgreSQL 16 / PostGIS")]
    API --> Cache[("Redis")]
    Migration["Alembic one-shot migration"] --> DB
    API -- "Orders, rider locations, acceptance, fulfillment, outbox" --> DB
    Worker["Dispatch worker"] -- "claim, offer, retry" --> DB
    Publisher["Outbox publisher"] -- "claim committed events" --> DB
    Publisher -- "version notices" --> Cache
    Cache -- "order and GPS wake-ups" --> API
    API -- "authenticated order SSE" --> Client
```

The modular monolith keeps HTTP adaptation, domain rules and database transactions within one backend. Rider location, indexed candidate selection, concurrent offers, fulfillment and customer tracking are operational locally. Routes validate and authorize. Application services own domain rules and transaction boundaries. The worker runs as a separate process and shares settings and transaction logic. HTTP handlers record READY and enqueue work within the same transaction.

### Public system context

```mermaid
flowchart LR
    Roles["Customer, rider, restaurant, operator"] --> Browser["Role workspaces in browser"]
    Browser --> Caddy["Public HTTPS on Caddy"]
    Evaluator["Evaluator HTTP and signed payment client"] --> Caddy
    Caddy --> App["React assets and FastAPI"]
    App -. "Optional provider call with scoped facts" .-> Model["External model disabled in production"]
```

The public application's runtime revision and topology are recorded in the
[deployment runbook](docs/DEPLOYMENT.md#active-installation). The web UI,
evaluator APIs and Swagger share one origin.

## Implemented foundation

The application factory reads environment settings and opens engine and Redis clients on lifespan startup. Connections are lazy, letting liveness report that the process is running during dependency outages. Request readiness probes run concurrently with independent time budgets. Failed dependencies return only status labels. Context middleware generates or propagates a bounded request ID, normalizes unexpected HTTP failures and logs structured events without payloads or exception messages. Configure Uvicorn with access logging disabled to keep URL and query values out of logs. CORS uses explicit origins and Starlette handles protocol preflight responses.

Compose waits for PostgreSQL before running Alembic as a one-shot migration and starts the API after migration success and Redis health. The migration enables PostGIS and preserves it on downgrade. Application import and startup do not migrate. For deployment, plan a migration identity with extension/schema privileges and a less privileged runtime identity.

## Implemented identity and authorization

```mermaid
erDiagram
    ACTORS ||--o| RIDER_PROFILES : "rider profile"
    ACTORS ||--o| RESTAURANT_PROFILES : "restaurant profile"
    ACTORS {
      uuid id PK
      string role
      string email UK
      string password_hash
      boolean is_active
      boolean is_evaluation
      timestamptz created_at
      timestamptz updated_at
    }
    RIDER_PROFILES {
      uuid actor_id PK,FK
      int capacity
      timestamptz created_at
    }
    RESTAURANT_PROFILES {
      uuid actor_id PK,FK
      string name
      geography pickup_location
      timestamptz created_at
    }
```

An actor stores a lowercase role and either password credentials with a normalized unique email or token-only evaluation identity. Database checks enforce role and credential form, forbid evaluation admins, and require positive rider capacity. Evaluation and demo provisioning couple a role-specific profile to its actor in the same transaction. Restaurant pickup points use WGS 84 geography with a GiST index. Actor deletion cascades to the two profile tables. Prefer deactivating actors once audited business records reference them, and use explicit retention policies for those records.

Password login uses salted Argon2id with 19 MiB, two passes, and one lane, following the OWASP minimum for this parameter set. Each process allows four concurrent verification jobs on worker threads. Missing accounts use a randomly generated dummy hash with the same parameters. Password login and evaluation responses carry `Cache-Control: no-store`. [OWASP password storage guidance](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html#argon2id)

The API verifies HS256 JWT signatures, mandatory claims, issuer, audience, and time bounds through PyJWT. It resolves the UUID to an active PostgreSQL actor on each authenticated request, including a role match with the signed claim. Endpoint policies separately require allowed roles or resource ownership. Elevated roles are named explicitly by each resource policy. [PyJWT API reference](https://pyjwt.readthedocs.io/en/stable/api.html)

Evaluation generation issues local UUIDs and tokens and runs up to three bulk insert calls, one per table, in a single transaction. Restaurant points start at the requested center. Rider profiles provide capacity without supplying a rider location or freshness. The route is registered only when enabled at startup.

## Implemented order transactions

Orders reference the customer actor and the authoritative restaurant profile. Delivery points use WGS 84 geography with longitude first. Order items use an order-and-position primary key. Foreign keys restrict deletion of business and audit history. Amounts are bounded integers in INR minor units. The orders table requires successful payment for the accepted, ready, picked-up, and delivered states.

```mermaid
sequenceDiagram
    participant A as Customer request A
    participant B as Customer request B
    participant DB as PostgreSQL
    A->>DB: Insert reservation for customer and key
    B->>DB: Insert same key with ON CONFLICT DO NOTHING
    Note over B,DB: B waits for the first transaction
    alt A creates successfully
        A->>DB: Insert order, items, initial history and outbox event
        A->>DB: Commit all records
        DB-->>B: Conflict on committed reservation
        B->>DB: Read fingerprint and original snapshot
        Note over B,DB: Matching payload returns 201, different payload returns 409
    else A rolls back
        A->>DB: Release uncommitted reservation
        DB-->>B: B can reserve the key and create
    end
```

The deferred order foreign key allows reserving a UUID and a complete HTTP snapshot before inserting the order. PostgreSQL READ COMMITTED gives the retry a fresh statement snapshot after it waits on the unique key. Fingerprints include normalized item order, amounts, currency, restaurant, and coordinates. A redundant matching total and JSON key ordering do not change the fingerprint. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/16/transaction-iso.html)

Payments and status changes lock the order row first and then inspect current state. Payment uses a global provider event primary key and a unique successful payment per order. The verified body digest is audit data. The webhook verifies the original bytes with the standard Python HMAC implementation before parsing or opening a business transaction. [Python HMAC documentation](https://docs.python.org/3.12/library/hmac.html)

The order version increases for each committed payment, lifecycle change, or recorded dispatch decision. Status history records lifecycle transitions and can have version gaps. The outbox uniquely keys order plus version. READY inserts the job in the same transaction as the new state, history, and outbox, so a failure cannot leave an undispatchable READY order. A single row per order can be leased, rescheduled, or reclaimed later. Partial indexes cover pending work and expiring leases.

### Payment transaction sequence

```mermaid
sequenceDiagram
    participant Evaluator as Authorized mock signer
    participant API as Payment webhook
    participant DB as PostgreSQL
    Evaluator->>API: Send exact body and timestamp signature
    API->>API: Validate timestamp, HMAC and body schema
    API->>DB: Begin transaction and lock order
    API->>DB: Check order amount and claim unique provider event
    alt Valid current event
        API->>DB: Update payment state and append order event
        API->>DB: Commit together
        API-->>Evaluator: Payment result
    else Invalid or duplicate event
        API-->>Evaluator: Error envelope
    end
```

Checkout and the webhook use integer minor units. Cancelling and paying
serialize on the same order row. If payment succeeds on an order already
cancelled, or a paid order is subsequently cancelled, the service records
refund review. The mock workflow leaves refunds to review.
[Webhook service](backend/app/payments/service.py) · [Order transitions](backend/app/orders/service.py)

## Delivery data model

| Records | Relationships and constraints |
| --- | --- |
| Rider offer | Each offer references one order and one rider profile. One stored PENDING offer per order holds a slot until its deadline. |
| Delivery assignment | Composite offer identity ties the assignment to the accepted offer, order, and rider. Partial uniqueness allows one active assignment per order. The order/rider index supports assignment-backed reads and history. |
| Dispatch job | One durable row per order. Acceptance commits it as DONE and clears its worker claim. |
| Tracking history | SSE uses the versioned outbox and current assignment and location rows for recovery. |

## Order lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED: payment succeeded and restaurant accepts
    ACCEPTED --> READY: restaurant marks ready and enqueues dispatch
    READY --> PICKED_UP: assigned rider picks up
    PICKED_UP --> DELIVERED: assigned rider delivers
    PLACED --> CANCELLED: owning customer or restaurant
    ACCEPTED --> CANCELLED: owning restaurant with reason
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Payment remains separate from fulfillment. A paid cancellation or late payment on a cancelled order requires refund review and preserves the terminal lifecycle. See the [transition table](docs/SPEC.md#order-creation-lifecycle-and-payment).

## Dispatch transactions

The mutation hierarchy is **order → dispatch job → one rider profile → offer → assignment**. Claiming is a separate job-only transaction that commits before processing. Order mutations and acceptance share the order lock. The rider lock uses NO KEY UPDATE, which serializes other capacity writers while allowing key-share FK checks from location ingestion. A failed candidate recheck releases its lock at the end of that transaction before trying another rider.

```mermaid
sequenceDiagram
    participant API
    participant DB as PostgreSQL
    participant Worker
    API->>DB: Commit READY and one pending job
    Worker->>DB: Claim due rows with SKIP LOCKED and commit unique tokens
    Worker->>DB: Lock order then job and validate lease
    Worker->>DB: Rank fresh in-radius candidates with capacity before LIMIT
    Worker->>DB: Lock rider and recheck occupancy in a new SQL statement
    Worker->>DB: Write offer and outbox event, fence job update, commit
```

Active or picked-up assignments plus pending offers with expiry strictly later than database time consume slots. The advisory lookup correlates both counts to the candidate before LIMIT. After the rider lock, a fresh READ COMMITTED statement checks occupancy, role, activity, freshness and proximity. The order and job locks protect current state and claim ownership. A contender waits briefly for the nearest rider and rechecks. If that candidate became ineligible, a new transaction tries the next ranked rider. The limit on contention retries bounds time and lock exposure. [PostgreSQL row locks and SKIP LOCKED](https://www.postgresql.org/docs/16/sql-select.html#SQL-FOR-UPDATE-SHARE)

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> LEASED: Due claim with a unique token
    LEASED --> LEASED: Expired lease reclaimed with a different token
    LEASED --> PENDING: Offer deadline or retry time
    LEASED --> DONE: Order no longer needs offers or rider accepts and clears the claim
    PENDING --> DONE: Rider accepts before the deadline
```

A claim's unique token fences reacquisition even by the same process. The worker checks database wall-clock time after locks and again in the final job update after flushing business writes. If the update cannot match the current unexpired claim, all business writes roll back. A crash before processing or during a transaction leaves a lease that another worker can reclaim. Database failures emit a sanitized exception type and schedule a retry with capped backoff. A failed retry update leaves the lease recoverable. The worker does not enter FAILED automatically. Operators can review repeated failure logs and `last_failure_code` before making a job due again.

```mermaid
flowchart LR
    A["Pending offer"] --> B["Invalid at database expiry"]
    B --> C["Worker resolves expired row and records event"]
    C --> D["Same job becomes due"]
    D --> E["Try next eligible rider"]
    E --> F["New reservation"]
    E --> G["Backoff and retry if no candidate"]
```

Offer expiry and the job's immediate reschedule commit together. The next claim can create a replacement. This avoids holding more than one rider lock and preserves recoverability across a crash between transactions. No-candidate polls use the configured base delay with up to a fourfold backoff and jitter. They produce no durable event per poll. Offer creation, expiration and revocation append outbox records by advancing the locked order's version. The status-history version can consequently skip dispatch or payment versions.

The worker uses its own pool with four default connections and no overflow. Batch size is capped by live worker concurrency, so claimed jobs begin without waiting in a local backlog. The worker has bounded connection, lock and statement waits. The API pool and authentication path are unchanged.

### Acceptance and fulfillment

```mermaid
sequenceDiagram
    participant Rider
    participant API
    participant DB as PostgreSQL
    Rider->>API: POST accept with rider bearer token
    API->>DB: Look up owned offer identity, then lock order
    API->>DB: Lock dispatch job, rider profile and offer
    API->>DB: Check any assignment and recheck rider, capacity and deadline
    API->>DB: Convert reservation to ACTIVE assignment and append event
    API->>DB: Mark job DONE and clear claim
    API->>DB: Commit
    API-->>Rider: 200 with assignment identity
```

Acceptance checks the deadline with `clock_timestamp()` immediately before deciding, after lock waits. The capacity query excludes the accepting offer and includes every other valid reservation plus ACTIVE and PICKED_UP assignments. The actor eligibility read takes a shared account row lock after the dispatch locks, stabilizing role and activity through commit. Fresh riders keep a live reservation when they move outside its original search radius. A live offer revoked for ineligibility releases its hold and makes the same job due again in the transaction returning the conflict. The worker owns cleanup for a timed-out offer.

The assignment, acceptance event, and DONE job commit together. In-flight worker claims fail the state and lease check after acceptance. Retries read the original assignment and current order status under lock without advancing the version. A pickup or delivery request locks order, rider profile and assignment. Both update order and assignment with one database timestamp, a single history row and a versioned outbox event. Pickup retains the slot. Delivery releases it on commit. A scheduled retry claims queued work when due under the existing backoff policy.

```mermaid
stateDiagram-v2
    [*] --> ACTIVE: accept reserved offer while order remains READY
    ACTIVE --> PICKED_UP: assigned rider collects paid order
    PICKED_UP --> DELIVERED: assigned rider completes delivery
    DELIVERED --> [*]
```

### Invariant checks

- A partial unique index permits one stored PENDING offer per order. Separate constraints permit one live assignment per order and one assignment per accepted offer, whose IDs must match the offer's order and rider.
- The order lock serializes reservation creation and acceptance. The rider profile lock serializes capacity-changing actions across orders. Valid reservations plus active assignments must fit the profile capacity.
- Only fresh, active riders within range and READY, paid, unassigned orders qualify for new offers. A pending row past expiry is invisible to GET and consumes no capacity. Acceptance uses the same strict deadline and rechecks eligibility before converting a reservation.
- The fenced transaction commits offer, outbox and queue changes together. A stale claim or a failed write leaves no orphan. Expired claims can be recovered, and an empty candidate set keeps the order queued. The READY API retains its original enqueue-only behavior.

## Current rider location

```mermaid
flowchart LR
    A["Authenticated rider ping"] --> V["Validate ownership and observation"]
    V --> W["Atomic PostgreSQL UPSERT"]
    W --> C["Committed current position"]
    C --> Q["Indexed restaurant-radius candidate search"]
```

The write path performs the normal JWT actor lookup and one location UPSERT with RETURNING inside a single transaction. PostgreSQL serializes conflicting updates to the same primary key. Accepted revisions increment there, and the update branch samples `clock_timestamp()` after any conflict wait and keeps freshness monotonic. Untimestamped pings use write order and retain the timestamped watermark. Ignored observations use a fallback read. The result is reported after commit. [PostgreSQL clock functions](https://www.postgresql.org/docs/16/functions-datetime.html)

`rider_locations` stores one WGS 84 geography point per rider profile as longitude followed by latitude. It has one GiST index and no freshness index, since every accepted ping updates freshness. MVCC retains obsolete tuple versions and spatial updates also touch the GiST index. Sustained traffic warrants monitoring dead tuples, table and index growth, and vacuum cadence. The logical row count grows with riders, not pings.

The internal query uses indexed `ST_DWithin`, exact spheroidal meter distance, UUID tie breaking, and statement-time freshness. Dispatch applies capacity and reservation predicates before LIMIT, then rechecks eligibility under the rider lock. [PostGIS ST_DWithin](https://postgis.net/docs/ST_DWithin.html)

Accepted GPS writes send best-effort revision notices after commit. The persisted latest point is the recovery source. [Measured plans and workload](docs/PERFORMANCE.md)

## Realtime tracking

The gateway reuses a parameterized statement to join the owning customer, order, current assignment, latest authorized rider point and route endpoints. It reads immutable replay rows up to the snapshot's version. Each read uses a short-lived session. An idle connection occupies one local registration and one coalesced wake flag. A stream registering before its initial read immediately reconciles after the first snapshot and periodically from then on. Background reconciliation defaults to four simultaneous reads inside the existing API pool. Its five-second interval varies from 4.75 to 5.5 seconds to dephase streams opened together. A newly assigned rider subscription also triggers a catch-up read.

```mermaid
sequenceDiagram
    participant Writer as Order API or dispatch worker
    participant DB as PostgreSQL
    participant Publisher
    participant Redis
    participant API as Tracking gateway
    participant Customer as Authorized customer
    Writer->>DB: Commit order change and versioned outbox row
    Publisher->>DB: Lock unpublished rows with SKIP LOCKED
    Publisher->>Redis: Publish order ID and version
    Redis-->>Publisher: Acknowledge publication attempt
    Publisher->>DB: Set published_at and commit
    Redis-->>API: Wake order streams on each instance
    API->>DB: Read owned snapshot and bounded event history
    API-->>Customer: Send safe SSE data and durable cursor
```

The publisher holds only outbox row locks during one bounded Redis pipeline round trip. It uses one database connection per publisher, retries with capped backoff, and leaves rows unpublished on failure. A crash between Redis acknowledgement and commit can repeat notices. Acknowledgement with zero subscribers still counts. PostgreSQL retains the events, and replay uses versions regardless of notice order.

```mermaid
sequenceDiagram
    participant Rider
    participant API as Location API
    participant DB as PostgreSQL
    participant Redis
    participant Gateway as Tracking gateways
    participant Customer as Authorized customer
    Rider->>API: POST authenticated location
    API->>DB: Commit accepted point and next revision
    API-->>Rider: Return committed result
    API->>Redis: Publish rider ID and revision in a bounded background task
    Redis-->>Gateway: Wake streams registered for that rider
    Gateway->>DB: Recheck ownership, assignment and latest point
    Gateway-->>Customer: Emit current location or availability via SSE
```

GPS updates persist only the latest point and revision. Redis carries no coordinates. Missed notices recover during periodic reconciliation, including while Redis is down. Customers receive only the current rider during their fulfillment. Slow streams coalesce notices and close if transport writes time out. Heartbeat comments carry no cursor. Access expires with the JWT, and reconciliation closes the connection if account activity, role, or ownership changes.

The baseline ETA uses spherical geodesic lengths, a configurable road multiplier and constant speed, plus pickup handling before collection. It expresses estimate provenance and reports unavailable ETA for a stale rider. A browser frontend can use streaming fetch with a bearer header and reconnect from a durable cursor.

Each API process has a PostgreSQL pool ceiling of 15 and shares one Redis Pub/Sub subscription across its streams. Dispatch workers retain four PostgreSQL connections each by default and the publisher uses one. One API, two workers and one publisher therefore have a combined ceiling of 24 PostgreSQL connections before migration and operator clients.

## Trade-offs and scaling

A database-backed queue lets READY and job creation commit together and reduces operational dependencies. It increases write load and requires leases, retry limits, indexes and monitoring. Use separate API and worker pools with explicit connection budgets, batch job claims and measure queue age, offer latency, retries, candidate selectivity and contention. At 50,000 daily orders the average is roughly 0.58 orders per second. Peak arrivals, five-second location pings and SSE connections are separate load dimensions to measure in the simulator.

Keep decisions auditable through a dispatch timeline and durable order events. For batching, compare additional travel and enforce pickup/delivery precedence and detour bounds. For surge, adapt radius and retry priority while maintaining nearest eligible ordering within the search set. Preserve the same transaction guarantees as dispatch grows.

### Failure modes and growth

| Failure or constraint | Recovery or next measurement |
| --- | --- |
| Worker stops while it owns a claim | PostgreSQL rolls back incomplete work and expired leases can be reclaimed. A fence rejects a stale completion. |
| Redis wakes are lost | SSE reconciles durable versions. The quota outage policy depends on endpoint category. |
| PostgreSQL is unavailable | Readiness fails. Restore connectivity first and use the backup runbook if data is lost. |
| One host reaches a capacity limit | Track queue age, lock waits, PostGIS write cost, API pool use, SSE count, CPU and memory. Budget independent pools before adding replicas. |
| One host becomes a reliability limit | Move PostgreSQL and Redis to separate failure domains and horizontally scale API, worker and publisher while retaining the same locking and replay rules. |

The 50,000/day target is a sizing input. The [public benchmark](docs/PERFORMANCE.md#completed-aws-production-host-evaluator-workload)
measured a short production-host burst with drain. It supplies no peak usage
or geographically independent customer latencies.

## Phase 6 advisory optimization and protection

The route planner enumerates precedence-valid sequences for precisely two accepted orders. It compares against oldest-accepted-first sequential fulfillment, estimates each leg using the existing geodesic/road multiplier and effective speed, and adds handling at every outstanding pickup. The route is derived from assignment membership and current state, never stored as a second fulfillment truth. Offer creation inspects valid provisional commitments under the existing rider lock; acceptance recomputes accepted commitments and records only aggregate decision metadata in its existing order event. No other order rows are locked. The rider route endpoint recomputes on read; a movement, pickup, delivery or assignment conversion consequently changes the remaining plan without enforcing its stop order. Over-capacity-two routes remain sequential, without restricting configured capacity. Tracking checks active count in its snapshot and obtains a bounded three-row projection only for a potential pair; only the tracked order's ETA crosses the customer boundary. Reconciliation emits an unversioned snapshot when just the ETA changes.

Pressure is computed using one statement with PostGIS geography radius predicates, paid READY order anti-existence checks and remaining fresh rider capacity derived from the existing occupancy expression. Migration 0007 supplies a partial restaurant index for waiting demand. Pressure is advisory, reused only during contention retries for the same claim; no persisted cache can influence eligibility. The selected search radius and pressure query duration are stored on the existing offer creation event. Neither pressure nor route planning changes lock hierarchy, queue ordering, payment, expiration or assignment constraints.

Redis token buckets run one atomic Lua script using server time, per-category limits, SHA-256 principal keys and expiry after the configured refill window. Actor limits are enforced after database-backed JWT verification and before business mutation. Login/provisioning fail protectively if the limiter is unavailable, while core authenticated and payment operations fail open with sanitized observability. No SSE frames consume quotas. The Docker entrypoint disables forwarded-header interpretation; a production reverse proxy must be explicitly trusted, strip untrusted inbound forwarding headers and set the real peer address if IP quota separation is desired.

## Phase 7 support architecture

The support router uses the existing verified customer/admin actor dependencies.
A read-only logical snapshot is assembled inside a PostgreSQL REPEATABLE READ
transaction: owner authorization, order state/history, order-scoped dispatch
offers/job, existing tracking snapshot (including batch ETA) and geographic
pressure when READY/unassigned. The transaction ends before any remote request.
The observed timestamp/order version identify the point-in-time evidence; the
answer may become stale as the order changes, so the tracking stream remains
authoritative for ongoing updates.

Five allowlisted no-argument tools expose only bounded safe views of that
snapshot: get_order_details, get_order_timeline (20 allowlisted outbox events and 20 offers),
get_rider_location (assigned/online/last seen, no coordinates), get_delivery_eta
(tracking result and quality), get_delay_reason (classification/evidence). A tool
context is created only after authorization. Model arguments cannot choose users,
order IDs, queries, URLs or mutations. The provider receives server-generated intent
cues and the limited result for each tool it calls. The application retains the raw
question and logs only allowlisted tool names, the outcome mode and error types.
Tools report actual invocations, including
server-requested core facts. The deterministic and model paths share the same
facts. The model may select status, eta or delay only; strict output parsing
rejects any factual prose or extra fields and a deterministic renderer emits all
factual data. Provider usage is optional, bounded, per-actor rate limited and
disabled when the Redis quota debit cannot be verified. Provider calls occur
outside the database transaction.

Operational classification uses payment, fulfillment status, assigned rider
freshness, expired offers and geographic pressure. For READY unassigned, a live
pending offer takes precedence over historical expiry/pressure explanations;
expired offers then take precedence over measured HIGH pressure. Stale or
missing rider GPS is telemetry evidence, not proof of missed delivery. A
configurable default 120-second unassigned READY threshold flags internal
dispatch waiting. The duration is measured from the latest lifecycle timestamp.
Terminal status
takes precedence. Batch routing alone never implies delay.

## Phase 8 simulator and verification

The simulator lives under `app.cli`. Separate async tasks submit paced orders,
send rider GPS updates, poll offers, execute accepted assignments and consume
SSE. Rider tasks maintain their own movement state and fulfill accepted offers
in order, even at capacity two. GPS and offer polls have a bounded share of
the reusable HTTP connection pool so lifecycle writes can proceed under load.
SSE has a separate pool so open subscriptions cannot consume write capacity.

The lifecycle driver uses signed mock payments and the same bearer routes as
the evaluator. PostgreSQL access is optional and scoped to one run on the
local benchmark database. Sampling verifies active state, then a durable audit
checks order histories and associations. Test cleanup deletes only records
belonging to actors the run provisioned. Production code paths and the API
surface do not depend on the simulator.

A separate scenario waits for real database expiry and stale rider detection,
then retries the intake and checks SSE recovery. Keeping it separate prevents
deliberate faults from distorting steady-state measurements. See the
[measurement runbook](docs/PERFORMANCE.md#phase-8-mixed-workloads).

## Phase 9A production topology

The Phase 10 Lightsail procedure generates a smaller configuration in
`~/tomato-runtime` from the pinned Git tree. It preserves Compose project and
volume names, network isolation and migration order. On the 2 GiB target it
budgets eight API connections, two concurrent dispatch jobs and one publisher
connection. PostgreSQL allows 35 connections with 128 MiB shared buffers and
2 MiB work memory per operation. Redis retains its no-eviction policy with a
64 MiB dataset limit. The operator reported a passing six-order exercise on this profile.
[Production measurements](docs/PERFORMANCE.md#phase-10-lightsail-acceptance) document the snapshot and its limits.
The [submission evidence and walkthrough](docs/SUBMISSION.md) identify the
running image, public checks and the completed production-host aggregate.

The following pool sizes describe the original 4 GiB profile.

Caddy and the API share the edge network, and only Caddy maps public TCP
ports. The API, worker, publisher, migrations and data services share the
internal data network. Caddy resets the forwarded peer address. Uvicorn
trusts only that proxy address, so evaluator quota identity uses the client
peer and SSE keeps bearer authentication and Last-Event-ID.

Every backend process starts from the same tested image digest. PostgreSQL
uses separate bootstrap, migration and runtime roles. The API pool is
bounded to 12 connections. The worker and publisher use four and one
respectively. The one-shot migrator must succeed before runtime services
start. Redis persists rate state in its AOF. PostgreSQL remains authoritative
for dispatch, accepted assignments and outbox recovery.

Caddy persists certificate data and detects SSE for immediate flushing.
A release SHA is available on liveness without changing the response body.
See the [deployment guide](docs/DEPLOYMENT.md) for operating procedures.

## Phase 9B frontend

React Router organizes the customer, rider, restaurant, operator and
engineering views. A small typed fetch client centralizes bearer
authentication, API errors and Retry-After handling. TanStack Query keys
private caches by actor ID. Identity changes cancel outstanding reads and
clear their data. Session tokens live in memory.

The tracking page opens a fetch stream with Authorization, parses named
frames, resumes with Last-Event-ID and aborts on navigation. It uses the
backend's order version, rider availability and ETA. Its idle deadline is
longer than the server heartbeat. Terminal snapshots close the stream and
clear the rider marker. Map tiles come from OpenFreeMap; domain markers
and straight-line segments use only authorized backend coordinates.

The web console adds scoped, bounded order lists, customer pickup lookup,
admin overview and dispatch inspection, and a rider-scoped availability
and offer read. Existing write routes still enforce lifecycle transitions,
payment, expiry and capacity. The operator can see authorized rider
positions and restaurant pickup points. Customer destination coordinates
retain the existing ownership boundary.

The release image packages static frontend assets alongside the API. Caddy
keeps one HTTPS origin and forwards to explicit UI entry paths or the
existing API router. There is no catch-all HTML fallback for backend
requests. [Release details](docs/DEPLOYMENT.md#frontend-release)
