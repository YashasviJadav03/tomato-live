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
