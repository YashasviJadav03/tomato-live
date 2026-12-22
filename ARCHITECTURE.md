# Tomato Live architecture

## System boundaries

The FastAPI process serves health, identity, evaluation actors, orders, payment webhooks, rider locations, offer acceptance, and fulfillment. Its lifespan owns async connection resources and the password verifier.

```mermaid
flowchart LR
    Client["Clients and evaluator"] --> API["FastAPI"]
    API -- "Identity and profile reads and writes" --> DB[("PostgreSQL 16 / PostGIS")]
    API --> Cache[("Redis")]
    Migration["Alembic one-shot migration"] --> DB
    API -- "Orders, rider locations, acceptance, fulfillment, outbox" --> DB
    Worker["Dispatch worker"] -- "claim, offer, retry" --> DB
    Worker -. "planned Pub/Sub fan-out" .-> Cache
    API -. "planned authenticated SSE and support" .-> Client
```

The modular monolith keeps HTTP adaptation, domain rules and database transactions within one backend. Rider location, indexed candidate selection, concurrent offers, acceptance and fulfillment are operational locally. Tracking and support are planned. Routes validate and authorize. Application services own domain rules and transaction boundaries. The worker shares settings and transaction logic and runs as a separate process with its own lifecycle. HTTP handlers record READY and enqueue work within the same transaction.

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

## Delivery data model

| Records | Relationships and constraints |
| --- | --- |
| Rider offer | Each offer references one order and one rider profile. One stored PENDING offer per order holds a slot until its deadline. |
| Delivery assignment | Composite offer identity ties the assignment to the accepted offer, order, and rider. Partial uniqueness allows one active assignment per order. The order/rider index supports assignment-backed reads and history. |
| Dispatch job | One durable row per order. Acceptance commits it as DONE and clears its worker claim. |
| Tracking history | Future SSE uses the existing versioned outbox and current assignment and location rows for recovery. |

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

See [the measured plans and workload](docs/PERFORMANCE.md). Future Redis publishing can consume accepted committed results for realtime tracking. The location request currently writes only PostgreSQL and does not generate durable outbox records for pings.

## Planned tracking

The next phase can join `DeliveryAssignment.order_id` and `rider_id` in ACTIVE or PICKED_UP state with `RiderLocation.position`, `last_seen_at`, and `revision`. `OrderEvent` provides `order_id`, `version`, `occurred_at`, `event_type`, and `payload`. The `dispatch.offer_accepted` payload identifies the offer, assignment and rider and includes `assignment_state`. The `order.status_changed` event adds assignment ID, state and rider ID for pickup and delivery alongside `status` and `previous_status`. Persisted events contain no location coordinates or bearer tokens. Snapshots can join the pickup and delivery locations under tracking authorization.

- Authorize a bearer-token SSE client for each order. Subscribe and recover via event IDs or a database snapshot, deduplicating overlap. Heartbeats keep the stream observable. Durable status and assignment changes flow through the outbox. Redis Pub/Sub distributes live updates across processes and is ephemeral. On reconnect, reload the active assignment, latest location and durable changes from PostgreSQL.
- Start with a bounded distance/speed ETA estimate computed from the latest valid point and fulfillment phase. Expose unavailable estimates explicitly and only add a routing provider when measured error warrants it.
- Redis is planned for fan-out and distributed rate limiting. Keep business correctness in PostgreSQL. Carry the rate limiter's outage policy and evaluator burst budgets into the bonus design.
- Give AI support read-only, bounded tools that verify ownership at the application boundary and return structured facts. Treat user text and tool data as untrusted content. Use deterministic status and delay responses when the provider is unavailable and omit unavailable ETA facts. Log tool names and outcomes with sensitive fields redacted.

## Trade-offs and scaling

A database-backed queue lets READY and job creation commit together and reduces operational dependencies. It increases write load and requires leases, retry limits, indexes and monitoring. Use separate API and worker pools with explicit connection budgets, batch job claims and measure queue age, offer latency, retries, candidate selectivity and contention. At 50,000 daily orders the average is roughly 0.58 orders per second. Peak arrivals, five-second location pings and SSE connections are separate load dimensions to measure in the simulator.

Keep decisions auditable through a dispatch timeline and durable order events. For batching, compare additional travel and enforce pickup/delivery precedence and detour bounds. For surge, adapt radius and retry priority while maintaining nearest eligible ordering within the search set. Preserve the same transaction guarantees as dispatch grows.
