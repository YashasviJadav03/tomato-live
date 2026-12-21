# Tomato Live architecture

## System boundaries

The FastAPI process implements health, identity, authentication, and optional evaluation actor generation. Its lifespan owns async connection resources and the password verifier. The diagrams label proposed flows and components explicitly.

```mermaid
flowchart LR
    Client["Clients and evaluator"] --> API["FastAPI / health, auth, and evaluation"]
    API -- "Identity and profile reads and writes" --> DB[("PostgreSQL 16 / PostGIS")]
    API --> Cache[("Redis")]
    Migration["Alembic one-shot migration"] --> DB
    API -. "planned order writes, jobs, outbox" .-> DB
    Worker["Planned dispatch and outbox worker"] -. "claim, offer, retry, publish" .-> DB
    Worker -. "planned Pub/Sub fan-out" .-> Cache
    API -. "planned authenticated SSE and support" .-> Client
```

The modular monolith keeps HTTP adaptation, domain rules and database transactions within one backend. Identity and evaluation are implemented modules. Orders and payments, rider location and dispatch, tracking, and support are planned modules. Routes validate and authorize. Application services own domain rules and transaction boundaries. The worker shares settings and transaction logic and runs as a separate process with its own lifecycle. HTTP handlers record READY and enqueue work within the same transaction.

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

## Planned data model

| Records | Relationships and constraints |
| --- | --- |
| Order ownership | Orders reference customer and restaurant actors. Rider assignments reference rider actors. |
| Orders, status history, idempotency | History belongs to order. Uniquely scope idempotency keys to caller and operation. Store request fingerprint and response identity. |
| Payment and provider events | Record exact amount and separate payment state. Uniquely identify provider events. |
| Rider latest location | One WGS 84 geography point and accepted server timestamp per rider. |
| Dispatch jobs, offers, assignments | Jobs and offers belong to an order. Each offer references a rider. Partial unique constraints protect one active assignment and one pending offer per order. |
| Outbox and tracking history | Durable event rows share the transaction with the domain change. Event identifiers support replay and deduplication. |

## Planned order lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED: payment succeeded and restaurant accepts
    ACCEPTED --> READY: restaurant marks ready and enqueues dispatch
    READY --> PICKED_UP: assigned rider picks up
    PICKED_UP --> DELIVERED: assigned rider delivers
    PLACED --> CANCELLED: proposed early cancellation
    ACCEPTED --> CANCELLED: proposed subject to policy
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Payment has separate state. Cancellation permissions, refund behavior and any post-READY cancellation remain open. Every accepted transition should record an audited event.

## Planned dispatch transaction and recovery

1. Write READY, audit and queue records atomically. A worker claims due jobs in a short transaction using `FOR UPDATE SKIP LOCKED`, ordered by priority, due time and stable ID. Commit a lease and generation token before selecting candidates.
2. Query PostGIS for the nearest fresh candidates and use deterministic tie-breaking. Inside the write transaction lock order, job, rider rows by stable ID, then dependent offers and assignments. Recheck lease generation and expiry, order status, rider freshness and available capacity under lock. Queue claims hold job locks only and release them before acquiring order locks.
3. Reserve one capacity slot per pending offer. Count active assignments plus pending reservations under the rider lock across all capacity-changing paths. Allow one pending offer per order. Offer acceptance converts a live reservation into an assignment in one transaction. A partial unique index provides the final guard against two active assignments.
4. Compare database wall-clock time after locks are acquired. PostgreSQL transaction-start time would preserve a stale view of expiry while waiting on a lock. After 30 seconds, expire the offer and release its reservation atomically, then schedule a different eligible rider when available. Prefer refreshing candidates before retrying after the candidate set is exhausted.
5. If a worker crashes after claiming a job, reclaim it after the lease expires. A generation check prevents an old worker from committing after reclamation. Couple offer creation and job rescheduling to one commit. Use bounded backoff, due-time indexes and age-based prioritization. Any wakeup signal is an optimization over periodic due-job polling.

Deduplicate order creation with a unique key scoped by customer and operation. Compare a fingerprint of the validated request, return the stored result for a matching replay, and reject key reuse with different input. Perform the idempotency and order writes in one transaction so a rolled back creation leaves the key retryable.

## Planned payments, location and tracking

- Verify the webhook against the original bytes and exact timestamp text with HMAC-SHA256 and constant-time comparison. Validate freshness before mutation. Store the provider event ID and check order and exact amount in the same transaction as the payment state change. Transition the paid state independently of fulfillment.
- Store latest locations as `geography(Point,4326)` with a GiST index. Filter with `ST_DWithin` in meters and a server-time freshness predicate, then rank eligible candidates by distance. Keep latest-only upserts lightweight. Server time defines the 60-second offline threshold and ordering for accepted pings.
- Authorize a bearer-token SSE client for each order. Subscribe and recover via event IDs or a database snapshot, deduplicating overlap. Heartbeats keep the stream observable. Durable status and assignment changes flow through the outbox. Redis Pub/Sub distributes live updates across processes and is ephemeral. On reconnect, reload the active assignment, latest location and durable changes from PostgreSQL.
- Start with a bounded distance/speed ETA estimate computed from the latest valid point and fulfillment phase. Expose unavailable estimates explicitly and only add a routing provider when measured error warrants it.
- Redis is planned for fan-out and distributed rate limiting. Keep business correctness in PostgreSQL. Carry the rate limiter's outage policy and evaluator burst budgets into the bonus design.
- Give AI support read-only, bounded tools that verify ownership at the application boundary and return structured facts. Treat user text and tool data as untrusted content. Use deterministic status and delay responses when the provider is unavailable and omit unavailable ETA facts. Log tool names and outcomes with sensitive fields redacted.

## Trade-offs and scaling

A database-backed queue lets READY and job creation commit together and reduces operational dependencies. It increases write load and requires leases, retry limits, indexes and monitoring. Use separate API and worker pools with explicit connection budgets, batch job claims and measure queue age, offer latency, retries, candidate selectivity and contention. At 50,000 daily orders the average is roughly 0.58 orders per second. Peak arrivals, five-second location pings and SSE connections are separate load dimensions to measure in the simulator.

Keep decisions auditable through a dispatch timeline and durable order events. For batching, compare additional travel and enforce pickup/delivery precedence and detour bounds. For surge, adapt radius and retry priority while maintaining nearest eligible ordering within the search set. Preserve the same transaction guarantees as dispatch grows.
