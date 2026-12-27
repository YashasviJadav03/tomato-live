# Tomato Live submission

[Application](https://tomato-live-prod.duckdns.org/) ·
[Swagger](https://tomato-live-prod.duckdns.org/docs) ·
[OpenAPI](https://tomato-live-prod.duckdns.org/openapi.json) ·
[Readiness](https://tomato-live-prod.duckdns.org/health/ready) ·
[Public repository](https://github.com/YashasviJadav03/tomato-live)

- API base URL: `https://tomato-live-prod.duckdns.org/api`
- Running application revision: [`26cb06a9a5f86a5474b4f59222e13f0621572b82`](https://github.com/YashasviJadav03/tomato-live/commit/26cb06a9a5f86a5474b4f59222e13f0621572b82)
- Running image: `ghcr.io/yashasvijadav03/tomato-live/backend@sha256:e07c14575acb930d22f4750c295eb1497902749f62f25ec98bc7706b78dfa94c`
- [Release CI](https://github.com/YashasviJadav03/tomato-live/actions/runs/51951101328) and [December 27 handoff CI](https://github.com/YashasviJadav03/tomato-live/actions/runs/52143009911) both passed. Handoff CI verified repository revision `3d632df`. The current runtime stays pinned to the application revision above.
- [README and demo](../README.md) · [Architecture](../ARCHITECTURE.md) · [Evaluator contract](SPEC.md#external-api-contract) · [AI usage](AI_USAGE.md) · [Measurements](PERFORMANCE.md#phase-10-lightsail-acceptance) · [20-minute walkthrough](WALKTHROUGH.md)

The public repository has real commit history from December 21 through
December 27, 2026. Submit by **December 27 at 11:59 PM IST** and keep
hosting and DNS available through **January 31, 2027**.

## Evaluator access

Use unauthenticated `POST /api/eval/actors` with the request in the
[contract](SPEC.md#external-api-contract). It returns separate customer,
restaurant and rider tokens and rider capacities. Use each token as
`Authorization: Bearer <token>` for that actor's operations. Order creation
requires `Idempotency-Key`. The evaluator signs the exact timestamp, period
and raw payment body with its configured secret and sends the signature as
`X-Signature: t=<unix seconds>,v1=<hex signature>`.

The [public synthetic demo](https://tomato-live-prod.duckdns.org/demo)
provisions the three non-admin roles. It is suitable for browsing the
workspaces and creating synthetic orders. A paid public workflow needs
the authorized evaluator webhook client. The README payment CLI is for
loopback development only. If an operator walkthrough requires an admin
login, provision an individual account and distribute its access securely.
Keep tokens and secrets out of the submission.

## December 27 release checks

| Check | Verified evidence |
| --- | --- |
| Public TLS and asset delivery | An external client validated TLS 1.3 and a certificate expiring March 27, 2027. The home, engineering, demo, customer deep link, Swagger, OpenAPI, liveness and readiness routes returned 200. Entry JavaScript and CSS returned 200. |
| Browser | Chromium rendered the public control center, engineering, synthetic demo and Swagger operations during an unauthenticated session. |
| Exact API contract | The live OpenAPI exactly matched the release schema across 22 paths and 51 component schemas. All ten required operations, actor fields, offer summaries, order fields, required idempotency header and tracking security were present. The current check used read-only requests. |
| Boundary checks | Six anonymous protected reads returned 401. An unknown API route returned a JSON 404, and an unlisted origin's preflight returned 400 without an allow-origin header. Earlier external connection checks to 5432, 6379 and 8000 timed out. |
| Runtime identity and health | Liveness returned the full pinned revision. Readiness reported PostgreSQL and Redis up. The operator reported all six persistent services running after recovery monitoring. |
| Repository history | Gitleaks 8.30.1 scanned all reachable commit history at the synced handoff revision using redacted output and returned zero findings. A separate exact-value check found no evaluator webhook secret in the reachable blobs at that point. |
| Workload evidence | The operator reported a six-order pass. The recovery monitor subsequently reached `DONE`. The 300-order aggregate is pending, so its outcome, in-window totals and latencies remain unconfirmed. |

## Feature verification matrix

| Feature | Evidence for submission | Remaining evidence |
| --- | --- | --- |
| M1 · JWT, roles and evaluation actors | Public actor schema, six anonymous denials and the prior operator-run release smoke. Dedicated PostgreSQL authorization tests passed in CI. | Give admin access privately only if requested. |
| M2 · Orders and lifecycle | Public order and status contracts include `id`, `status` and `total`. Prior release smoke covered matching retries, unpaid acceptance rejection and fulfillment. | Preserve original smoke evidence alongside the submission. |
| M3 · Rider location and freshness | Public location operation is in OpenAPI. Prior smoke reported live movement and ETA updates. Local PostGIS tests cover freshness and candidate eligibility. | Production sustained GPS rate depends on the pending aggregate. |
| M4 · Durable dispatch, expiry and capacity | Prior release smoke covered the genuine offer deadline, late acceptance, reassignment and capacity release. Local PostgreSQL race tests cover reservations and concurrent acceptance. | Production database invariant counts are unavailable from remote mode. |
| M5 · SSE and ETA | The public tracking route requires bearer auth. The earlier release smoke covered authenticated movement, ETA and `Last-Event-ID` replay. | Production workload SSE percentiles depend on the pending aggregate. |
| M6 · Signed payment and replay protection | The payment route is present. Prior release verification covered forged and replayed webhooks and a valid signed payment. | Evaluator must use its configured signing secret. |
| M7 · Grounded support | Public support operation is present. Grounded deterministic fallback was exercised in the prior release smoke and the dedicated local HTTP evaluation. | Live external provider tool calls remain unverified. |
| G1 · Integration regressions | Hosted tests passed on the pinned release and on the December 27 handoff. Release suite includes concurrent assignment, capacity, authorization and payment regressions. | — |
| G2 · Simulator | The local 300-order run delivered all 300 after drain. The Lightsail operator reported a six-order production pass and end of recovery monitoring. | Actual 300-order production aggregate. |
| Bonus 1 · Route batching | Local real-service demo proved a compatible pair, an incompatible fallback and 65.57% estimated savings for the compatible case. The public route requires rider auth. | Separate public batching scenario. |
| Bonus 2 · Surge dispatch | Local real-service demo verified HIGH pressure, expanded radius, shorter retry and nearest eligible rider selection. The public pressure route requires admin auth. | Separate public surge scenario. |
| Bonus 3 · Distributed quotas | Local tests demonstrated shared Redis quotas, 429 with Retry-After, actor isolation and no rejected write. Hosted HTTPS rehearsal verified forwarding-header spoof resistance. | Separate production quota scenario. |
| Frontend showcase | Public control center, engineering, synthetic demo and Swagger rendered. Local Chromium exercised real checkout, role actions and tracking against the backend. | Authenticated public UI acceptance across each role was not part of the current read-only check. |

## Submission gates

- Submit the public application, Swagger and repository URLs above. Use the
  architecture, AI log and this matrix as the technical evidence packet.
- Attach the actual aggregate when received. Record its reported outcome
  and distinguish arrivals from drain completions. Monitoring completion,
  readiness and low resource usage have separate meanings.
- Disclose deterministic fallback, the lack of a production database
  invariant audit and the scope of public bonus checks. Historical local
  benchmarks belong under local results.
- Keep Lightsail, DNS and backups available through January 31. Leave the
  currently verified image pinned during evaluation.
