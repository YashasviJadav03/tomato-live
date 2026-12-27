# Tomato Live technical walkthrough

## A. Thirty-second introduction

Tomato Live takes a paid delivery order from checkout to fulfillment. PostgreSQL
protects order exclusivity and rider capacity, and a separate worker finds the
nearest eligible rider. Customers receive movement and ETA over authenticated
SSE. Support answers from authorized facts. On AWS, all 300 benchmark orders
completed, 246 in the arrival window and 54 during drain.

## B. Sixty-second introduction

The two core invariants are one live assignment per order and no rider over
capacity. Each offer reserves a slot for 30 seconds. Row locks protect reservations
and assignment acceptance, while a unique index backs order exclusivity.
Restaurant READY and job creation commit together. PostGIS narrows searches to
fresh nearby riders. Redis wakes SSE subscribers, while PostgreSQL retains
replayable events. Route batching, surge-aware search and distributed quotas are
implemented. Support executes bounded read-only tools with deterministic fallback.

## C. Two-minute architecture explanation

1. Caddy terminates HTTPS and proxies the React/FastAPI origin. FastAPI validates requests and verifies the actor.
2. PostgreSQL owns orders, payments, GPS points, offers, assignments, queue jobs and events. The worker and publisher run separately from the API.
3. Follow READY into a leased job and then a capacity reservation. Show the database clock and locks during offer acceptance.
4. Follow committed events through the outbox and Redis wakeups to authenticated SSE. PostgreSQL can reconstruct state after a reconnect.

## D. Five-minute live demonstration

| Time | Show |
| --- | --- |
| 0:00–1:00 | [Public application](https://tomato-live-prod.duckdns.org/) and [Swagger](https://tomato-live-prod.duckdns.org/docs). Open readiness and the order, offer and tracking operations. |
| 1:00–2:00 | [Synthetic demo](https://tomato-live-prod.duckdns.org/demo) and [engineering page](https://tomato-live-prod.duckdns.org/engineering). Explain how synthetic roles are isolated. |
| 2:00–3:30 | In a prepared local session, show [checkout and payment](../README.md#checkout-and-payment-smoke-test), READY and offer acceptance. Public paid orders require the evaluator's signer. |
| 3:30–4:30 | Show bearer SSE and reconnect. Use the [operations](screenshots/operations-live.png) and [tracking](screenshots/tracking-mobile.png) captures if the local session is unavailable. |
| 4:30–5:00 | Open the [benchmark](PERFORMANCE.md#completed-aws-production-host-evaluator-workload) and explain p99, the drain and what the observer measured. |

## E. Request to delivery

Customer checkout binds a key to the original payload and order. A signed webhook
records payment. The restaurant accepts and marks READY, creating the dispatch
job in the READY transaction. A worker reserves capacity with an offer. Acceptance
converts it to an assignment, while expiration schedules a replacement. The owning
assignment rider picks up and delivers. Delivery releases the slot, and SSE
updates the authorized customer along the way.

## F. Critical code paths

| Concern | Code to open |
| --- | --- |
| Identity and ownership | [security.py](../backend/app/auth/security.py) · JWT issuer, audience and algorithm; [dependencies.py](../backend/app/auth/dependencies.py) · `require_resource_access` |
| Checkout and transitions | [service.py](../backend/app/orders/service.py) · `create_order`, `record_status`, `change_status`; [policy.py](../backend/app/orders/policy.py) · `validate_transition` |
| Webhook | [signature.py](../backend/app/payments/signature.py) · `verify_signature`; [service.py](../backend/app/payments/service.py) · `apply_payment` |
| Queue and assignment | [queue.py](../backend/app/dispatch/queue.py) · `claim_jobs`, `finish_claim`; [service.py](../backend/app/dispatch/service.py) · `try_dispatch`; [acceptance.py](../backend/app/dispatch/acceptance.py) · `accept_locked` |
| Invariants | [models.py](../backend/app/dispatch/models.py) · `DeliveryAssignment`, `uq_delivery_assignments_active_order`, `uq_delivery_assignments_offer`, `ck_rider_offers_duration`; [eligibility.py](../backend/app/dispatch/eligibility.py) · `occupied_slots` |
| GPS and tracking | [locations/service.py](../backend/app/locations/service.py) · `ingest_location`, `fresh_at`; [tracking/service.py](../backend/app/tracking/service.py) · `read_update`; [eta.py](../backend/app/tracking/eta.py) · `estimate_eta` |
| Outbox and support | [publisher.py](../backend/app/realtime/publisher.py) · `publish_batch`; [tools.py](../backend/app/support/tools.py) · `load_context`, `ToolContext.invoke`; [classification.py](../backend/app/support/classification.py) · `classify` |

## G. Technical decisions and interview questions

### Architecture and dispatch

1. **Why FastAPI?** Typed validation, dependencies and generated OpenAPI share a single API contract. Async I/O suits PostgreSQL, Redis and tracking streams.
2. **Why PostgreSQL instead of MongoDB?** Order, payment and dispatch state need transactions, row locks and relational constraints. PostgreSQL also supports the queue and geospatial extensions.
3. **Why PostGIS?** It stores geography points and supports indexed meter-based searches. Candidate filtering can happen in PostgreSQL before ranking.
4. **Why Redis?** It carries low-latency wakeups and shared request quotas. PostgreSQL owns durable events and business state.
5. **Why a modular monolith?** Orders, payments and assignments can share transactions while code ownership stays clear. API, worker and publisher run independently.
6. **Why asynchronous dispatch?** READY can return after the job commits. A separate worker can search, retry and recover independently.
7. **Why PostgreSQL-backed jobs instead of Kafka?** READY and job creation can share one commit. A separate broker would add another operating and consistency boundary.
8. **How do you prevent two riders receiving one assignment?** The order lock serializes changes. `uq_delivery_assignments_active_order` allows one ACTIVE or PICKED_UP assignment per order. *What if the application misses the collision?* PostgreSQL rejects the duplicate insert.
9. **How do you prevent rider capacity violations?** Lock the rider profile and count live assignments plus valid pending offers. *When do slots free?* An offer stops consuming capacity at expiry or revocation, and a completed delivery releases its slot on commit.
10. **What if two workers select the same rider?** The second waits for the rider lock, then rechecks using current rows. It retries candidate selection if the rider filled up.
11. **Why does lock order matter?** Worker and acceptance acquire shared rows as order, job, rider, then offer where needed. Fulfillment locks order, rider and assignment. *Why separate claiming from processing?* Claiming releases its short job lock before processing locks the order.
12. **What does SELECT FOR UPDATE do?** It locks the selected rows until transaction end. Writers waiting on those rows then evaluate current state.
13. **What does SKIP LOCKED do?** It skips already locked jobs so separate workers can claim other due jobs.
14. **How do fencing tokens prevent stale workers?** The final update requires the active claim token and unexpired lease. *What if the same worker reacquires the job?* The new claim has a different token, so the original transaction cannot commit its work.
15. **What happens if a worker crashes?** Uncommitted changes roll back, and an unfinished claim becomes recoverable after expiry. A committed offer already has a durable next action.
16. **What if acceptance arrives after 30 seconds?** Database time after lock acquisition rejects it. *What if acceptance already committed?* The retry returns the original assignment identity.
17. **How is the next rider selected?** The worker resolves the expired reservation and makes the same job due. The next claim recomputes eligibility and applies prior-attempt policy.
18. **How do you select the nearest eligible rider?** Filter fresh riders within the policy radius, order by distance, and recheck the selected candidate under lock. Retry selection if contention invalidates the candidate.
19. **What happens when no riders are available?** The same durable job is scheduled later using bounded backoff and jitter.
20. **What happens when riders go offline?** A rider whose last accepted ping is at least 60 seconds old is excluded directly from candidate queries.

### Location, checkout and payments

21. **How do you handle out-of-order GPS pings?** The UPSERT rejects inadmissible or out-of-order device timestamps when supplied. The server receive clock governs freshness, and ignored pings do not renew it.
22. **How do location writes scale?** Maintain one latest-location row per rider with one UPSERT. Monitor write throughput, connection use and GiST churn.
23. **How does the spatial index work?** GiST narrows the search to nearby index candidates before PostgreSQL evaluates the precise geography predicate.
24. **Why ST_DWithin?** It expresses a meter radius using an index-supported predicate. Sort by distance after limiting candidates.
25. **How does idempotent checkout work?** A customer-scoped unique key and request fingerprint commit with the order. *What if checkout fails partway?* Both roll back, so a retry can safely attempt creation.
26. **What if the key is reused with a different payload?** The changed fingerprint produces a conflict. The original order stays associated with the key.
27. **How does the payment signature work?** Verify a timestamp plus a period plus the exact body bytes using HMAC-SHA256 and constant-time comparison. *Can you reserialize JSON first?* The original signed bytes must be preserved.
28. **How do you reject replayed webhooks?** Timestamp freshness limits old requests, and a global unique provider event ID protects concurrent replay. *What if the copies name different orders?* The global event key still allows only one committed insert.
29. **What if payment and cancellation race?** Both lock the order. When a successful payment and cancellation meet, the committed order records refund review. *Does it refund automatically?* The mock workflow records a review flag.
30. **How do you enforce legal state transitions?** Validate ownership, state, role and payment under the order lock. Pickup and delivery additionally lock and update the assigned rider's assignment.

### Tracking, optimization and AI

31. **Why SSE instead of WebSockets?** Tracking is server-to-client. HTTP streaming supports bearer auth with fetch and carries an event ID for recovery.
32. **How do you recover missed events?** Reconnect with the last event ID. PostgreSQL supplies bounded versioned replay, or a fresh snapshot when the gap cannot be replayed.
33. **What happens when Redis goes down?** Tracking reconciles against PostgreSQL. Login and provisioning reject requests when their quota cannot be verified, while selected core operations continue under existing auth and database rules.
34. **What is the transactional outbox?** The business update and its event commit together. A separate publisher retries Redis notification, and version-based reads tolerate duplicate wakeups.
35. **How do you calculate ETA?** Use fresh rider GPS, estimated distance, configured speed and pickup handling. Before pickup include the trip through the restaurant, and after pickup estimate the remaining trip.
36. **How does batching affect ETA?** Add route legs and handling until the tracked order's dropoff. Only that order's ETA crosses its customer boundary.
37. **Why are there six valid two-order routes?** Four unique stops give 24 permutations. Each of the two independent pickup-before-dropoff constraints halves that count.
38. **How does surge-aware dispatch work?** Measure nearby paid READY demand against fresh remaining capacity. Pressure adjusts radius and retry behavior while keeping nearest eligible ordering within the policy.
39. **How does distributed rate limiting work?** Shared Redis token buckets debit per endpoint category and principal. A rejected debit returns HTTP 429 with an integer Retry-After.
40. **Why Redis Lua scripts?** Refilling, checking and consuming run atomically with Redis time. Requests on separate API instances share the same quota state.
41. **How do the support tools avoid hallucinations?** The tools expose bounded database facts and the server renders the factual answer. An optional provider runs with allowlisted tools and a strict output schema.
42. **How is ownership enforced during tool use?** Authorize before building the order-scoped snapshot. Tool arguments cannot select another order or change records.
43. **How are delays classified?** A deterministic policy evaluates payment, status, assignment, freshness, expired offers and pressure. Extended unassigned READY is confirmed using a configured threshold.
44. **What if the LLM fails?** Deterministic rendering uses the same authorized fact tools and reports fallback. Unknown ETA is represented as unavailable.
45. **What was verified with an external model?** An external live model remains unverified. Tests exercise the adapter with controlled responses, and the AWS simulator confirmed 12 deterministic responses with zero mismatches.

### Testing, scale and deployment

46. **How did you test dispatch races?** Run concurrent claims and API actions against real PostgreSQL/PostGIS. Cover capacity, assignment uniqueness, expiry and lease recovery in the [dispatch tests](../backend/tests/integration/test_dispatch.py).
47. **How does the simulator work?** Seeded actors generate orders and GPS, sign payments, act on offers and complete deliveries via HTTP. Observers collect tracking and support evidence and report arrival and drain separately.
48. **What does p99 mean?** It is the 99th percentile of observed samples for a metric. The AWS offer p99 includes rider polling and the in-host HTTPS path.
49. **Why did 54 deliveries finish during drain?** Order arrivals stop at 120 seconds. The simulation continues processing outstanding dispatch, pickups and deliveries.
50. **What do zero observed violations establish?** The observer checks found none during this run. Production database audit fields are null. Real PostgreSQL tests supply separate concurrency evidence.
51. **How would you scale to 50,000 orders per day?** The daily mean is about 0.58 orders/s. Measure bursts, GPS writes, tracking streams and queue age to size pools and workers.
52. **What might break first at ten times the load?** Watch pool saturation, GiST query and write cost, rider lock contention and stream reconciliation. The first bottleneck needs measurement.
53. **How would you scale beyond one VPS?** Separate database and Redis hosting, load-balance API instances and size independent worker/publisher pools. Keep an authoritative database write path for assignment constraints.
54. **What are the current limitations?** A single hosting failure domain, estimated road travel, no production database audit, deterministic production support and separate bonus demonstrations verified locally.
55. **What would you improve with another week?** Add external probes and queue-lag alerts, run an audited longer burst profile under production-like conditions and verify the optional provider with an authorized account.
56. **How was the app deployed?** A pinned image contains backend and built frontend. Compose runs Caddy, API, worker, publisher, PostgreSQL and Redis on Lightsail, with explicit migration and readiness gates.
57. **How are secrets managed?** Production settings live in protected deployment environment files outside Git and image layers. Evaluation actors receive scoped tokens, and the payment key stays with deployment and the authorized signer.
58. **How do you recover a failed deployment?** Review readiness, logs and schema compatibility. Restore the last healthy pinned image if compatible, or rehearse database recovery in a separate database before any live cutover.
59. **How did AI assist?** Codex assisted coding, tests, diagnosis and documentation. The operator exercised production and supplied the benchmark. [Phase-by-phase disclosure](AI_USAGE.md)
60. **Which engineering decision was most difficult?** One to defend is capacity reservation across offer expiry and acceptance. Walk through the rider lock, database clock, assignment transaction and fenced claim in code.

## H. Failure scenarios and recovery

| Failure | Expected recovery |
| --- | --- |
| Worker exits after claiming | Its lease expires. An incomplete write rolls back and another worker reclaims the job. |
| Acceptance crosses the deadline | Database time rejects it. The worker resolves expiry and searches again. |
| Signed payment arrives twice | The global event constraint protects the payment mutation. |
| Redis misses a tracking wakeup | Periodic reconciliation and reconnect recover from PostgreSQL. |
| Model times out | The scoped deterministic tools still produce a grounded answer. |

## I. Production benchmark interpretation

The 2 vCPU Lightsail host ran both the client and the services. In 120 seconds
it created 300 orders and assigned 286. It completed 246 deliveries before the
arrival window closed and 54 in drain. READY to observed offer p99 was 4.86 s.
GPS acceptance averaged 19.78/s inside the window. The supplied aggregate
records zero observer violations and has null database audit fields.
[Full evidence and limitations](PERFORMANCE.md#completed-aws-production-host-evaluator-workload)

## J. Limitations and improvements

A single host, a short same-host burst, estimated travel and deterministic
production support define the current evidence. Longer production-like audited
tests, externally measured latency and a separately verified model integration
would extend it. [Deployment runbook](DEPLOYMENT.md)

## K. Twenty-minute interview plan

| Minutes | Focus |
| --- | --- |
| 0–2 | Introduce the project and benchmark. |
| 2–6 | Describe the component diagram and payment-to-READY boundary. |
| 6–11 | Walk through `claim_jobs`, `try_dispatch`, `accept_locked`, the unique index and a race test. |
| 11–15 | Show the public UI, Swagger and local demo or existing captures. |
| 15–18 | Explain reconnect, ETA and scoped support tools. |
| 18–20 | Interpret p99, drain and observed violations. |
