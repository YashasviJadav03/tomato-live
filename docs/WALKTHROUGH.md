# Tomato Live technical walkthrough

Use the [submission links and evidence matrix](SUBMISSION.md). The
operator dashboard requires an authorized admin account. The public
engineering page and Swagger are available without an admin login.

| Minutes | Demo |
| --- | --- |
| 0–3 | Open the public application, Swagger, readiness and liveness. Show the pinned application revision and the separate repository CI revision. |
| 3–7 | Trace authenticated order creation, idempotency, signed payment and the READY transaction. |
| 7–12 | Trace job leasing, offer expiry, atomic acceptance, capacity reservation and worker recovery. |
| 12–16 | Show the tracking, ETA and support flow. Explain Redis fan-out, persisted events and reconnect. |
| 16–20 | Explain the three bonuses, local versus production evidence and the January 31 operating plan. |

## Questions and answers

**1. What prevents a READY order from being lost?**

The state transition, status history, outbox event and durable dispatch
job commit in the same PostgreSQL transaction. The worker independently
claims committed jobs with `FOR UPDATE SKIP LOCKED`.

**2. What stops a worker from applying stale work after its lease changes?**

Each claim carries a lease token. The transaction verifies it against the
locked job before applying work. A different worker can reclaim an expired
lease. A stale worker whose token changed cannot commit the old result.

**3. How is rider capacity enforced under concurrent offers?**

Active assignments and still-valid pending offers both occupy slots.
Dispatch and acceptance use the same lock order and recheck eligibility
after locking. A database constraint protects the single active assignment
per order. The PostgreSQL race tests exercise both cases.

**4. What happens at the 30-second offer deadline?**

The database sets and checks the deadline. An expired offer is excluded
from listing and capacity reservations. Late acceptance returns a conflict,
and the dispatch worker can offer the order to another eligible rider.

**5. How are duplicate orders and payments handled?**

An ownership-scoped idempotency key and request fingerprint make a matching
order retry return its original response. Payment verifies the exact
timestamp and raw request body, then records the provider event and applies
the payment state transactionally. Replayed events do not repeat the side
effect.

**6. What makes location pings useful for dispatch and tracking?**

The application stores the latest point with a server timestamp and
monotonic revision. PostGIS indexes the radius search, and dispatch excludes
stale riders. Tracking reports server-estimated ETA and clears stale
location. The UI labels synthetic demo pings and route distances accurately.

**7. How does a stream recover if a subscriber disconnects or Redis fails?**

A bearer-authenticated client reconnects with `Last-Event-ID`. The API
uses persisted outbox events and a PostgreSQL snapshot to recover current
state. Redis notifications speed up delivery. Periodic reconciliation
keeps the stream useful during Redis outages.

**8. How do the three bonus decisions work?**

Batching evaluates pickup precedence, savings and maximum delay for an
eligible pair. Surge uses geographic demand and available slots to adjust
radius and retry while keeping nearest eligible rider selection. Atomic
Redis buckets share quotas by authenticated actor or trusted peer and
return `Retry-After` when depleted.

**9. What can support tell a customer on the running deployment?**

Only authorized, read-only order tools supply grounded facts, including
status, ETA and delay evidence. The current deployment uses deterministic
fallback. Live provider tool execution is still an explicit verification
gap.

**10. Did the production 300-order run pass?**

The latest operator message confirms the monitor ended and records a host
snapshot. The simulator aggregate is pending. The reported six-order
production pass and the measured local 300-order run are separate
evidence. Arrival-window metrics exclude deliveries completed during drain.

**11. How do you verify the deployed application and keep it available?**

Read `X-Tomato-Revision` and readiness over public HTTPS. Keep Caddy and
the API, worker, publisher, PostgreSQL and Redis running with persistent
volumes, restart policies and log rotation. Review DNS, certificate
renewal, disk, backup retention and funding through January 31. The hosted
restore rehearsal used an isolated database.

See [architecture](../ARCHITECTURE.md) for diagrams and transaction details,
and [performance](PERFORMANCE.md#phase-10-lightsail-acceptance) for measured
results and caveats.
