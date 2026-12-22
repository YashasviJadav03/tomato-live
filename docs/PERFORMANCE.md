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
