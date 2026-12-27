# Tomato Live submission

[Application](https://tomato-live-prod.duckdns.org/) |
[Swagger](https://tomato-live-prod.duckdns.org/docs) |
[OpenAPI](https://tomato-live-prod.duckdns.org/openapi.json) |
[Public repository](https://github.com/YashasviJadav03/tomato-live)

The API base is `https://tomato-live-prod.duckdns.org/api`. The live
[release](https://github.com/YashasviJadav03/tomato-live/commit/26cb06a9a5f86a5474b4f59222e13f0621572b82)
is pinned to the published image in [the installer](../deploy/lightsail.sh).
Later operations and documentation commits leave that image running.
[Release CI](https://github.com/YashasviJadav03/tomato-live/actions/runs/51951101328)
and [handoff CI](https://github.com/YashasviJadav03/tomato-live/actions/runs/52141310613)
passed. The repository includes commits on December 21 through 27.

## Evaluator access

Use the unauthenticated `POST /api/eval/actors` request in the
[contract](SPEC.md#external-api-contract) to create synthetic customers,
restaurants and riders. Use each actor's bearer token only for its own
actions. Order creation requires `Idempotency-Key`. The payment webhook uses
the evaluator's signed raw payload. Keep secrets and tokens out of the
submission. Admin access requires separate provisioning. The support
endpoint uses grounded deterministic fallback in this deployment. No live
provider tool calls are claimed.

## December 27 verification

| Check | Evidence |
| --- | --- |
| External HTTPS | DNS matched the Lightsail address. TLS 1.3 validation passed with a Let's Encrypt certificate expiring March 27, 2027. HTTP `/docs` redirected to HTTPS with 308. |
| Browser | Chromium rendered the dashboard and interactive Swagger operations. The entry JS and CSS returned 200. A favicon 404 and missing map texture warning were observed. |
| Health | [Liveness](https://tomato-live-prod.duckdns.org/health/live) returned the full release SHA in `X-Tomato-Revision`. [Readiness](https://tomato-live-prod.duckdns.org/health/ready) reported PostgreSQL and Redis up. Both returned 200. |
| API | The public OpenAPI document matched the locally generated evaluation schema across 22 paths and 51 component schemas. All ten release smoke operations were present. |
| Boundaries | Anonymous identity, order, SSE, rider route and admin pressure reads returned 401. Unknown API route returned JSON 404. Unlisted-origin preflight returned 400 without an allow-origin header. TCP connections to 5432, 6379 and 8000 timed out from the external client. AWS firewall rules were not inspected directly. |
| On-host HTTPS | The operator reported a six-order pass. The bootstrap first requires the release smoke to pass idempotency, signed payment and replay protection, expiry, reassignment, authenticated SSE replay, ETA, delivery, capacity release and support checks. |
| Load | [Small-run measurements](PERFORMANCE.md#phase-10-lightsail-acceptance) are operator supplied. The SSH session closed during FULL. Completion remains unconfirmed. |

## Walkthrough and remaining evidence

1. Show Swagger, readiness and the deployed revision. Explain signed payment and transactional order creation.
2. Trace dispatch locks, expiry and capacity in [architecture](../ARCHITECTURE.md). Show the customer stream, ETA and reconnect behavior.
3. Explain the [bonus demonstrations](PERFORMANCE.md#stand-alone-bonus-demonstrations). The bootstrap checks all three switches. Public batching, surge adaptation and a Redis quota response still need separate behavioral evidence.
4. Distinguish observed production results from local tests. Recover the existing FULL aggregate before considering another run. No database invariant counts are available in remote mode.
5. Confirm any separate login or live-provider requirements with the evaluator. Submit by December 27 at 11:59 PM IST and maintain the public host and DNS through January 31, 2027.
