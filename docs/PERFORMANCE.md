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
