# Phase status

## Phase 3 complete — December 21, 2026

- `POST /api/riders/{id}/location` accepts authenticated self-updates with optional timestamped observation ordering. PostgreSQL maintains a single current geography, server freshness and monotonically increasing revision.
- Alembic `0004_locations` adds the rider profile FK and one GiST index. Candidate filtering uses active rider role, a strict 60-second statement-time window, `ST_DWithin`, exact distance and UUID tie ordering.
- [Performance notes](PERFORMANCE.md) record the 10,000-row plan experiment, authenticated pings, repeatable commands and observed limitations.

## Observed verification

| Check | Result |
| --- | --- |
| Locked dependencies, compatibility, Ruff lint and format, strict mypy, actionlint | Passed. |
| Local tests | 177 passed, including 128 unit and 49 integration. Pytest statement coverage was 76% for all application code, including the separately run benchmark CLIs, and 92% across location modules. |
| PostgreSQL behavior | Contending first pings produced one row with revisions 1–12. Timestamped contention preserved the newest observation and correct revision count. Candidate reads respected committed visibility and exact freshness boundaries. Forced commit failure left the prior location intact. |
| Alembic | Development DB upgraded from `0003_orders`. Fresh isolated database upgraded, downgraded to Phase 2 with orders and PostGIS retained, re-upgraded, and passed metadata drift checks. |
| HTTP and Docker | Compose config, build, startup, health and Swagger passed. Authenticated pings and actual candidate reads demonstrated ordering, exclusions, movement and reconnection. The Phase 2 signed-payment and READY smoke passed with one pending dispatch job. |

Reviewed the prior order and payment coverage alongside the existing matching/conflicting replay, authorization, duplicate payment, and rollback tests. Those cases were rerun as regressions. New coverage targets location authorization, freshness, races and transactional failure.

See [GitHub Actions](https://github.com/YashasviJadav03/tomato-live/actions) for hosted verification. The local stack remains running.

## Phase 4

Use `find_nearby_riders(session, pickup_location, radius_meters, limit, excluded_rider_ids=())` for current geographic candidates. Use `nearby_rider_query(..., eligibility=...)` to add correlated availability, assignment and pending-reservation predicates before LIMIT. The Phase 2 `dispatch_jobs` table already holds due pending jobs, attempts and lease fields. A separate worker still needs to claim jobs, acquire locks in order, revalidate freshness and capacity, issue offers and recover leases. Realtime publishing and tracking are pending.
