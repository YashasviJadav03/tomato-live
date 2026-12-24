# Phase 3 location measurements

Measurements were taken locally on Windows using Docker Desktop, PostgreSQL 16/PostGIS 3.5, and a loopback API. HTTP timings include authentication, network, validation and the database commit. Actor provisioning and verification queries are outside the timed request paths. Percentiles use nearest-rank samples. These runs measure local behavior only.

## Reproduce

Run `uv run --locked --env-file ../.env python -m app.cli.location_bench` from `backend/` against the running Compose API with evaluation actors enabled. The utility removes only the synthetic actors it created. It uses seed 3103 and keeps 100 riders in the timed workload. Six extra riders exercise candidate selection with real HTTP pings and a PostGIS pickup point.

For the query plans, use a separate loopback database named `tomato_location_bench`. The utility inserts and analyzes 10,000 synthetic profiles and positions covering the dense center and sparse outskirts, with fresh, stale, active and inactive riders. It rolls back the dataset after the queries.

```powershell
docker compose exec -T postgres createdb -U tomato_live -T template0 tomato_location_bench
cd backend
$env:POSTGRES_DB = 'tomato_location_bench'
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env python -m app.cli.spatial_plan
Remove-Item Env:POSTGRES_DB
```

For WSL2, prefix each `uv run` command with `POSTGRES_DB=tomato_location_bench`. The database only needs to be created once. Benchmarks stay outside CI.

## Spatial plans

| Radius | Returned | Execution | Observed scan |
| --- | ---: | ---: | --- |
| 350 m | 30 | 10.877 ms | Bitmap scan on `ix_rider_locations_position` produced 264 index hits. The heap returned 145 rows and filtered 119 before actor checks. |
| 18 km | 30 | 111.262 ms | Sequential scan of actors yielded 9,090 active accounts, with primary-key location probes. No spatial index scan chosen. |

The first implementation joined profiles before limiting. The broad plan scanned profiles thousands of times and took 6,212 ms in its initial run. PostgreSQL estimated one candidate after the spatial/freshness filters even when the selective heap scan produced 145. The final query applies spatial, actor, freshness, exclusions and optional eligibility filters before sorting and LIMIT. It then joins the bounded result to the profile table for capacity. The profile lookup ran 30 times in both measured plans. The database was free to choose scan types.

## Authenticated HTTP ingestion

| Scenario | Requests / HTTP 200 | Ignored | Requests/s | p50 | p95 | p99 | Unique rows |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 riders, one ping every 5 seconds over 30.046 s | 600 / 600 | 0 | 19.97 | 25.87 ms | 45.63 ms | 66.05 ms | 100 |
| 100 concurrent independent riders | 100 / 100 | 0 | 44.26 | 1,707.13 ms | 2,095.34 ms | 2,154.44 ms | 100 |
| 12 concurrent observations for one rider | 12 / 12 | 11 | 31.78 | 235.14 ms | 348.79 ms | 348.79 ms | 100 |

There were no unexpected failures or server errors. A separate pass that overlapped other local verification had a 5,033.47 ms burst p99. The table reports the final pass without concurrent verification. The final position and revision matched the accepted observations. The smoke selected the fresh riders at 102.51 m and 307.52 m, moved the farther rider to 0 m, and reconnected the stale rider at 10.25 m. Outside-radius, missing and excluded riders stayed out of the result.

## Phase 4A dispatch

### Reproduce with isolated Compose services

Create the local benchmark database once. Run from the repository root with Docker and ignored local JWT and webhook settings already configured.

```powershell
docker compose up --build -d --wait
docker compose exec -T postgres createdb -U tomato_live -T template0 tomato_dispatch_bench
docker compose run --rm --no-deps -e POSTGRES_DB=tomato_dispatch_bench migrate
docker compose run --rm -d --no-deps --name tomato-4a-api -p 127.0.0.1:18004:8000 -e POSTGRES_DB=tomato_dispatch_bench -e ENABLE_EVAL_ACTORS=true api
docker compose run --rm -d --no-deps --name tomato-4a-worker-a -e POSTGRES_DB=tomato_dispatch_bench worker
docker compose run --rm -d --no-deps --name tomato-4a-worker-b -e POSTGRES_DB=tomato_dispatch_bench worker
cd backend
$env:POSTGRES_DB = 'tomato_dispatch_bench'
$env:API_PORT = '18004'
uv run --locked --env-file ../.env python -m app.cli.dispatch_exercise smoke
uv run --locked --env-file ../.env python -m app.cli.dispatch_exercise benchmark
Remove-Item Env:POSTGRES_DB,Env:API_PORT
docker stop tomato-4a-worker-a tomato-4a-worker-b tomato-4a-api
```

For WSL2, prefix the two `uv` commands with `POSTGRES_DB=tomato_dispatch_bench API_PORT=18004`. The utility deletes its own actor and order records after each experiment. The regular Compose stack keeps running on port 8000.

### Observed results

Two independent Compose workers shared PostgreSQL 16.9/PostGIS 3.5.2 on Docker Desktop. The actual API created and signed a mock payment for each order. The smoke observed real GET offers responses for three riders and kept their pings fresh through a genuine 30-second expiry.

| Smoke measure | Observed |
| --- | ---: |
| READY to first offer | 144.35 ms |
| Offer lifetime | 30.000 s |
| Expiry to explicit resolution | 65.30 ms |
| Expiry to next rider's offer | 145.70 ms |
| Pending offers after reassignment | 1 |

The separate workload used 100 paid READY orders, 100 fresh riders with capacity two, and both workers. It created **100 offers for 100 distinct orders**, at **29.0 first offers/s**, from earliest READY to last first offer. READY-to-first-offer p50/p95/p99 were **1,149.78 / 2,246.13 / 2,299.27 ms**. There were zero duplicate valid offers, capacity violations, jobs with failure codes, or worker error logs. The end snapshot showed zero due jobs and 100 jobs scheduled for offer deadlines. Across smoke and workload the workers recorded 53 and 49 offer creations respectively. This measures offer allocation only.

### Connection budget

PostgreSQL reported `max_connections=100`. The API keeps the existing SQLAlchemy queue-pool defaults of five pooled connections and up to ten overflow connections per process. Authenticated requests use one short actor lookup session followed by a business session. Each worker has four default connection slots and zero overflow, and the workload observed eight open worker connections. One API with two workers has a 23-connection ceiling before migrations, developer commands, and database reserves.

The Phase 3 100-rider burst issued more simultaneous requests than the API pool has slots. Connection checkout, network scheduling, database service time and writes can all contribute to its tail latency. The Phase 3 run did not instrument checkout wait durations, so it cannot attribute that latency to the pool alone. Phase 4A keeps the API pool unchanged, bounds worker concurrency and candidate retries, and records candidate-search and READY-to-offer durations to support later measurement.

## Phase 4B fulfillment

### Reproduce

Use the isolated database, API port and two worker commands in the [Phase 4A setup](#reproduce-with-isolated-compose-services). With `POSTGRES_DB=tomato_dispatch_bench` and `API_PORT=18004` set as shown there, run from `backend/`.

```sh
uv run --locked --env-file ../.env python -m app.cli.dispatch_exercise smoke
uv run --locked --env-file ../.env python -m app.cli.dispatch_exercise delivery-smoke
uv run --locked --env-file ../.env python -m app.cli.dispatch_exercise fulfillment-load
```

The first command waits through a genuine timeout, checks reassignment to a different rider, and sends late acceptance from the original rider. The second checks that two assignments fill a capacity-two rider, a third order is retried while the rider is at capacity, and delivery enables its next offer. The last command concurrently prepares 300 paid orders through HTTP and reports locations for 100 riders while both workers run. It polls offers, accepts them and completes pickup and delivery through HTTP. Cleanup removes only the records owned by each exercise.

The workload timer starts with order creation and ends after all HTTP delivery operations and the background observation loops finish. The READY and release latencies compare persisted timestamps. Release latency compares a completed delivery with the rider's next observed offer, when one exists. Acceptance latency measures the successful HTTP request round trip. The sampler repeatedly reads capacity and duplicate/overlapping claims in a single statement snapshot, including a final check. The race suite complements sampling by controlling specific lock interleavings.

### Observed results

December 22, 2026 on Docker Desktop with PostgreSQL 16.9, PostGIS 3.5.2 and two default worker processes.

| Isolated smoke measure | Observed |
| --- | ---: |
| Deadline and late acceptance | 30.000 s, HTTP 409 `OFFER_EXPIRED` |
| Expiry to replacement offer | 186.20 ms |
| Delivery smoke order A, READY to first offer | 227.33 ms |
| Order A, first offer to acceptance | 214.56 ms |
| Order A, acceptance to pickup | 929.43 ms |
| Order A, pickup to delivery | 71.15 ms |
| Order A release to order C offer | 1,722.55 ms |
| Delivered orders, jobs DONE, occupied slots after smoke | 3, 3, 0 |

The 100-rider, 300-order run completed all 300 assignments and deliveries in **48.64 s** with five location refresh rounds. Across 116 database observations it saw zero duplicate assignments, simultaneous claims for one order, or capacity violations. There were zero expired offers, queued orders at completion, HTTP server errors or worker failure logs. The SQL connection sample observed eight worker connections.

| Latency in milliseconds | Samples | p50 | p95 | p99 |
| --- | ---: | ---: | ---: | ---: |
| READY to first offer | 300 | 1,955.19 | 9,178.91 | 10,265.58 |
| Successful acceptance HTTP | 300 | 248.93 | 826.95 | 1,579.63 |
| Delivery to next offer for the same rider | 100 | 106.61 | 2,963.77 | 3,230.12 |

Both workers logged 300 offers and 82 no-candidate outcomes in total. The four slowest first offers took 10.27–10.39 seconds end to end. Their recorded candidate search times were 10.85–68.90 ms and their contention retry counts were 0–3. Existing queue scheduling, polling and capacity turnover therefore matter when reading the burst tail. Production dispatch latency remains to be measured on the evaluation deployment.

A separate diagnostic run sampled PostgreSQL 184 times during the same 100-rider, 300-order scenario. Peaks were 12 API connections, one API lock waiter, four worker lock waiters, 33 due jobs, eight leased jobs and 34 future retries without a pending offer. An `EXPLAIN ANALYZE` of the capacity-aware candidate query used the rider-location GiST index and took 25.64 ms. Individual pool checkout durations were outside this measurement. The samples show queue backlog and lock contention during the burst under the existing 15-connection API ceiling. No retry or pool settings were changed.


## Phase 5 realtime tracking

### Reproduce with a dedicated Redis instance

Run from the repository root. Initialize the ignored local environment and start Compose first. Create the benchmark database once.

```powershell
docker compose exec -T postgres createdb -U tomato_live -T template0 tomato_tracking_bench
docker compose run --rm --no-deps -e POSTGRES_DB=tomato_tracking_bench migrate
$trackingNetwork = docker inspect --format '{{range $name, $network := .NetworkSettings.Networks}}{{$name}}{{end}}' (docker compose ps -q redis)
docker run -d --name tomato-phase5-redis --label tomato.exercise=phase5 --network $trackingNetwork -p 127.0.0.1:16385:6379 redis:7.4-alpine
docker compose run --rm -d --no-deps --name tomato-5-api -p 127.0.0.1:18005:8000 -e POSTGRES_DB=tomato_tracking_bench -e REDIS_HOST=tomato-phase5-redis -e ENABLE_EVAL_ACTORS=true api
docker compose run --rm -d --no-deps --name tomato-5-worker-a -e POSTGRES_DB=tomato_tracking_bench worker
docker compose run --rm -d --no-deps --name tomato-5-worker-b -e POSTGRES_DB=tomato_tracking_bench worker
docker compose run --rm -d --no-deps --name tomato-5-publisher -e POSTGRES_DB=tomato_tracking_bench -e REDIS_HOST=tomato-phase5-redis publisher
cd backend
$env:POSTGRES_DB = 'tomato_tracking_bench'
$env:REDIS_PORT = '16385'
$env:API_PORT = '18005'
uv run --locked --env-file ../.env python -m app.cli.tracking_exercise smoke
uv run --locked --env-file ../.env python -m app.cli.tracking_exercise outage
uv run --locked --env-file ../.env python -m app.cli.tracking_exercise load
uv run --locked --env-file ../.env python -m app.cli.tracking_exercise ingest
Remove-Item Env:POSTGRES_DB,Env:REDIS_PORT,Env:API_PORT
docker stop tomato-5-api tomato-5-worker-a tomato-5-worker-b tomato-5-publisher tomato-phase5-redis
docker rm tomato-phase5-redis
```

For WSL2, use shell variable assignments for the Docker network and prefix the Python commands with `POSTGRES_DB=tomato_tracking_bench REDIS_PORT=16385 API_PORT=18005`. Wait for the isolated API to be ready before starting the exercises. The outage command checks the dedicated Redis container label, stops it, and starts it again in cleanup. Exercise cleanup removes only its own synthetic records.

The workload opens 100 authenticated customer streams after dispatch has assigned the 100 orders. It schedules 600 GPS requests at 50 ms intervals, spreads pickup requests across that window, then delivers the orders. One extra short reconnect validates replay and the latest persisted location before delivery. GPS event latency measures the authoritative PostgreSQL write timestamp to observation of the complete SSE frame on the host. Status timing similarly starts at the persisted event timestamp. Both include database commit and transport time. HTTP ingestion latency measures the client request round trip, including any client connection wait. The `ingest` control sends the same paced GPS requests with no viewer streams or lifecycle requests. PostgreSQL sessions, Redis connections and outbox backlog are sampled during tracking. The workload checks the last location revision for every rider before delivery.


### Ingestion comparison

The matched control used the same paced authenticated GPS client, isolated PostgreSQL database and Docker host for Phase 4B (`925d81f`) and Phase 5. Neither API had customer streams during its control. A Phase 4B API image built from that commit listened on port 18008, and the Phase 5 API listened on 18005. Changing only `API_PORT` let the host exercise use identical requests and local connection limits.

The first matched pair accepted all 600 pings per API. Phase 4B sustained **19.98 requests/s** with **357.52 ms** HTTP p99. Phase 5 sustained **19.72 requests/s** with **2,502.16 ms** HTTP p99. The throughput target held, with a longer tail on that Phase 5 run.

An intermediate repeat ended with an HTTP transport disconnect. The final matched controls both completed all 600 requests over 30.01 seconds:

| API under the paced ingestion control | Requests/s | HTTP p50 | HTTP p95 | HTTP p99 |
| --- | ---: | ---: | ---: | ---: |
| Phase 4B | 19.99 | 30.48 ms | 77.62 ms | 100.99 ms |
| Final Phase 5 | 20.00 | 24.73 ms | 77.78 ms | 108.44 ms |

The final control held throughput and had similar tail latency. The earlier pair and the interrupted repeat show local run-to-run variability. These timings do not establish production latency.

An earlier burst deliberately queued all 100 pickups together. It delivered all 200 status events and 100 terminal snapshots with long waits at the HTTP client. An intermediate staggered run still managed 11.75 GPS requests/s and reached 35.14 s ingestion p99. The final workload spreads pickups across the GPS window. The gateway bounds and dephases background reads inside the existing database pool, reuses its parameterized snapshot statement, and uses a fallback cadence closer to the five-second rider pings. GPS responses acknowledge the committed write before the bounded Redis wake-up task. The host-side client expires idle pooled connections before Uvicorn's keep-alive deadline.

### Final live workload

On December 22, 2026, two dispatch workers, one publisher, and one Compose API handled 100 riders and 100 concurrent authenticated streams. All 600 GPS requests were accepted in 30.00 seconds at 20.00 requests/s. Clients observed all 600 location revisions and 200 status events, including every terminal order. No revision duplicated or regressed, and zero streams disconnected unexpectedly. A separate reconnect replayed pickup and recovered the last GPS revision.

| Latency in milliseconds | Samples | p50 | p95 | p99 |
| --- | ---: | ---: | ---: | ---: |
| GPS HTTP round trip | 600 | 21.22 | 114.39 | 178.90 |
| GPS write timestamp to observed SSE | 600 | 9.05 | 55.68 | 110.18 |
| Durable event timestamp to observed status | 200 | 263.59 | 529.56 | 550.71 |

Sampled peaks were 15 PostgreSQL connections for the API, eight for dispatch, and one for the publisher. Up to 10 API connections were observed in a non-idle PostgreSQL state. Redis had one Pub/Sub subscription and nine total connections including diagnostic clients. The maximum sampled outbox backlog was 15 events. The gateway keeps at most one coalesced wake-up per stream.

The separate Redis restart smoke replayed pickup at version 7 and recovered location revision 4. It observed 535 seconds ETA on assignment, 236 after movement, 116 at pickup, and zero at delivery. The terminal stream closed during the outage. After Redis restarted the gateway resubscribed and the publisher drained the backlog.

## Phase 6 bonuses

### Observed local estimator exercise (not an HTTP or road benchmark)

With origin/pickup at (0,0), A destination (0,0.02), B destination (0,0.021), and defaults, the executed pure-Python planner selected PA, PB, DA, DB. Baseline estimated distance was 8,478.62 m; optimized distance 2,918.87 m; saved 5,559.75 m (65.57%). A ETA 741 s (+120 s), B ETA 766 s (-1,001 s). Changing B's destination to (0,-0.021) produced SEQUENTIAL, 8,478.62 m and zero savings. Distances use geodesic estimates multiplied by 1.25; they are not measured road-network travel.

### Reproduce the unexecuted live verification

Start and rebuild Compose from the root as described in README, use a dedicated migrated test database (never a live production database), and run from backend:

```powershell
$env:TOMATO_RUN_INTEGRATION='1'
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env alembic check
uv run --locked --env-file ../.env pytest -m integration -k 'bonus or atomic_shared_token_bucket' -s
uv run --locked --env-file ../.env pytest -m integration
Remove-Item Env:TOMATO_RUN_INTEGRATION
```

The HTTP test drives real evaluation actors, signed mock payments, dispatch and acceptance, route/SSE privacy and delivery recomputation. The pressure tests exercise reservations, zero supply and expanded radius. The Redis tests use two independent clients and two HTTP API instances with isolated prefixes. These automated regressions passed during Phase 7 using a dedicated local database. Standalone bonus demonstrations remain pending.

Use the existing Phase 4B fulfillment and Phase 5 tracking workload commands with all three flags enabled. Compare first-offer latency against the recorded 10.27 s Phase 4B p99; report actual route classifications and savings from dispatch events, GPS/SSE latency, pressure query_ms, capacity violations, duplicate assignments, unexpected 429s/errors and resource usage. The full combined workload, live query EXPLAIN and cost measurements remain pending. No performance gain or regression result is claimed.

## Phase 7 evaluation (December 23, 2026)

Synthetic fixtures (not actual provider or database requests): 21/21 status
matches, 21/21 delay category matches, 21/21 ETA and grounded-flag matches,
21/21 tool allowlist matches, 21/21 deterministic fallback mode matches.
Observed local render-only latency: mean 0.018 ms, maximum 0.054 ms, one small
run. These figures do not include authentication, database reads, HTTP,
Redis or provider inference and are not production latency estimates.
The fixture cases include adversarial prompts and terminal, unassigned,
stale-rider, demand and ETA conditions. Mocked HTTP provider protocol tests
exercise real orchestration code, invalid/unknown arguments, hallucinated
status and ETA, quota, malformed responses and timeouts. Repeat using
`backend/support_eval.py` and `tests/unit/test_support.py`.

### Real HTTP evaluation

An isolated Compose API, dispatch worker and publisher used the real PostgreSQL
and Redis services with the provider disabled. The 30 cases yielded 22/22
matches for status, delay category, grounded ETA and order ID, exact tool sets,
and fallback mode. Both clarification cases passed, and all six access or
validation denials returned their expected HTTP codes. The exercise observed
zero unauthorized disclosures or unsupported claims in the checked status,
ETA and refund assertions.

HTTP p50/p95/p99 for the 22 factual responses in the final run were **22.49 / 73.83 / 147.66 ms**.
This includes local transport, authentication, quota checks and database reads.
A real offer expired after **30.00 s**. The replacement rider's support ETA
matched tracking at **213 s** on assignment, **144 s** after movement, and
**24 s** after pickup. Delivery then returned zero. Live model measurements
remain pending an authorized provider key.

The ordinary image build hit a registry TLS timeout. The smoke used a cached
Linux runtime layer with the current source and locked pure-Python HTTPX
dependencies. Standard image rebuild verification remains pending. For
reproduction with a registry available, build the image from the repository
root and run the exercise on a fresh isolated database:

```powershell
docker compose up -d --wait postgres redis
docker compose build api
docker compose exec -T postgres createdb -U tomato_live -T template0 tomato_support_bench
docker compose run --rm --no-deps -e POSTGRES_DB=tomato_support_bench migrate
docker compose run --rm -d --no-deps --name tomato-7-api -p 127.0.0.1:18009:8000 -e POSTGRES_DB=tomato_support_bench -e ENABLE_EVAL_ACTORS=true -e SUPPORT_PROVIDER=disabled -e RATE_LIMIT_SUPPORT=100 -e RATE_LIMIT_NAMESPACE=tomato-phase7-exercise api
docker compose run --rm -d --no-deps --name tomato-7-worker -e POSTGRES_DB=tomato_support_bench worker
docker compose run --rm -d --no-deps --name tomato-7-publisher -e POSTGRES_DB=tomato_support_bench publisher
Set-Location backend
$env:POSTGRES_DB = 'tomato_support_bench'
$env:API_PORT = '18009'
uv run --locked --env-file ../.env python -m app.cli.support_exercise
Remove-Item Env:POSTGRES_DB,Env:API_PORT
docker stop tomato-7-api tomato-7-worker tomato-7-publisher
```
