# AI assistance log

## December 21, 2026 — Phase 0

The project owner supplied the task brief, evaluator contract, implementation boundaries, stack and development schedule. OpenAI Codex inspected the workspace, wrote the backend and infrastructure foundation, generated the dependency lockfile, authored tests and project documentation, executed local verification and made the local Git commits. It consulted official uv, PostGIS and GitHub action references while configuring the tooling. [uv Docker guide](https://docs.astral.sh/uv/guides/integration/docker/) · [PostGIS image source](https://github.com/postgis/docker-postgis/tree/master/16-3.5) · [Checkout releases](https://github.com/actions/checkout/releases) · [setup-uv](https://github.com/astral-sh/setup-uv)

[Phase status](STATUS.md) records the observed verification results. No human code review, human-run verification, benchmark or deployment was recorded for this phase. In a follow-up, Codex started the local Compose stack, verified both health endpoints and Swagger, and created the public GitHub repository as requested.

## December 21, 2026 — Phase 1

The project owner supplied the Phase 1 brief and authorized pushing each verified phase. OpenAI Codex implemented the identity migration and models, authentication and authorization, evaluation actor generation, local provisioning commands, tests, documentation, and CI changes. Codex performed the local migration, security regression, restart and full-batch HTTP checks recorded in [phase status](STATUS.md). No human review, human-run verification, or external API deployment was recorded.

## December 21, 2026 — Phase 2

The project owner supplied the Phase 2 brief and authorized publishing each verified phase. OpenAI Codex implemented order persistence and lifecycle policy, idempotency, webhook verification, durable enqueueing and events, the migration, the developer smoke test, and PostgreSQL race tests. Codex executed the verification reported in [phase status](STATUS.md). No human review, human-run verification, refund execution, or external API deployment was recorded.

## December 21, 2026 — Phase 3

Codex implemented and verified the location migration, ingest and candidate queries, tests, synthetic workload and measurements, CI changes, and documentation. The project owner supplied the phase requirements. No human-run measurements, live customer locations, or external deployment were recorded.

## December 22, 2026 — Phase 4A

Codex implemented the offer and assignment persistence, fenced PostgreSQL worker, capacity and expiry policies, rider offer API, concurrency tests, local smoke and benchmark, CI changes, and documentation. The owner supplied the phase requirements. No human-run benchmark, public acceptance implementation, or external deployment was recorded.

## December 22, 2026 — Phase 4B

The project owner supplied the Phase 4B requirements. Codex implemented offer acceptance and assignment-backed fulfillment, added database race and rollback tests, wrote the isolated delivery exercises, executed verification, and updated project documentation. The [phase status](STATUS.md) records the observed results. No human review, human-run benchmark, or external deployment was recorded.

## December 22, 2026 — Phase 5

The project owner supplied the Phase 5 brief. Codex implemented authenticated SSE, snapshot and replay recovery, the ETA estimator, Redis notifications and the outbox publisher. Codex added network and database tests, ran the isolated tracking and Redis outage exercises, and updated the project documentation. [Phase status](STATUS.md)

## December 23, 2026 - Phase 6 (implementation and local checks)

The owner supplied the three-bonus implementation brief. Codex implemented the route planner, advisory commitment projections, private rider route endpoint, batch ETA reconciliation, geographic pressure and adaptive dispatch, Redis token-bucket policies, typed settings, partial index migration, and associated tests/documentation. Docker engine access was denied and loopback PostgreSQL and Redis could not be reached in the executor; live checks and benchmarks were not observed. No deployment or human-run verification was recorded.

## December 23, 2026 - Phase 7

The owner supplied the M7 support phase brief. Codex implemented an authorized
read-only support snapshot and tools, operational evidence classification,
shared tracking ETA, strict provider intent and genuine function call protocol,
deterministic fallback, support quota, admin route, tests and documentation.
Codex consulted official Groq documentation for the tool-capable model example,
ran local lint/type/unit and synthetic checks and queried hosted Phase 6 CI.
No actual provider key was used; provider protocol tests are mocked.
No human-run verification, live provider evaluation or external deployment
was recorded.

Codex followed up with a repeatable real-HTTP evaluation, verified the local
PostgreSQL and Redis services, exercised the genuine offer deadline, and hardened
the provider boundary so free-form questions stay in the application. Model tool
protocol and error paths were tested with mocks. The local Docker exercise used
a cached runtime base after the registry build hit a TLS timeout.

## December 25, 2026 — Phase 8

The project owner supplied the Phase 8 brief. Codex implemented both paced
workloads, an optional scoped database audit, the real timeout exercise and
regressions for scheduler and bonus behavior. Codex ran and analyzed the
local HTTP workloads, tested a client connection-pool adjustment, and recorded
the observed results and limitations. The benchmark used accelerated synthetic
movement and the application's deterministic support fallback. No human-run
verification, real model invocation or public deployment was recorded. See the
[measurement report](PERFORMANCE.md#phase-8-mixed-workloads).

## December 25, 2026 — Phase 9A

The project owner supplied deployment and verification requirements. Codex
prepared the production Compose topology, release workflow, evaluator smoke,
backup and restore tooling, and operating guide. Codex consulted official
DigitalOcean, Caddy and GitHub documentation for pricing, HTTPS, streaming
and registry behavior. Public deployment and provider calls require access
and secrets through the owner's authorized environment.

## December 26, 2026 — Phase 9B

The owner supplied the frontend, live operations and engineering showcase
requirements. Codex implemented the frontend and minimal role-scoped read
models, wired the release build, ran browser checks against the local
backend, and updated setup and deployment documentation. Screenshots are
from the running application. The engineering showcase uses measured
Phase 8 results labeled as local. No public deployment or live provider
run was recorded.

## Phase 10 Lightsail handoff — December 27, 2026

Codex reviewed the pinned release and prepared the browser SSH script,
resource settings and operating notes. It verified anonymous GHCR manifest
access, shell and embedded Python syntax, generated Compose configuration,
Ruff, formatting, mypy and 196 non-integration tests. The executor lacked
the specified SSH identity and saved host entry. External HTTPS probes
failed to connect. Codex did not execute the server installation, evaluator
smoke, workloads, public bonus demonstrations or live model calls.


## Phase 10 public verification and recovery

The operator ran the Lightsail bootstrap and reported the passing small
workload and resource snapshot. Codex checked external TLS, the live API
schema against the local release, unauthenticated reads, CORS, readiness,
frontend assets, browser rendering and GitHub Actions. It did not send
orders or run a second simulator. After the operator reported losing SSH,
Codex identified a progress-line parsing issue in its initial recovery
instructions and supplied a corrected systemd helper. Bash syntax and
aggregate parsing were tested locally.

## Phase 10 completion and Phase 11 submission preparation — December 27, 2026

The operator initiated the production exercise and supplied the final
simulator aggregate and resource snapshot. Codex validated the arithmetic,
published the supplied aggregate and documented its scope. Codex also
synced GitHub, checked public HTTPS, health, OpenAPI, assets, desktop and
mobile Chromium rendering, and reviewed source, CI and history. It drafted
the submission matrix, landing-page updates, diagrams and walkthrough.

Codex did not rerun the simulator, restart or change the deployment, run
an external model, or submit the form. The production workload verified
deterministic support. Production database measurements were unavailable.
