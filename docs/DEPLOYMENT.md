# Production deployment

## Lightsail handoff

Use the existing Ubuntu instance in ap-southeast-2a. The target is
[tomato-live-prod.duckdns.org](https://tomato-live-prod.duckdns.org/).
Confirm TCP 80 and 443 are allowed and keep 5432, 6379 and 8000 closed.
In Lightsail browser SSH as ubuntu run the checksum-pinned bootstrap below.

```bash
cd "$HOME" &&
curl -fsSLo tomato-start.sh https://raw.githubusercontent.com/YashasviJadav03/tomato-live/34a0d2ea9c83a88818c98ac6015fdb15c3d20922/deploy/lightsail.sh &&
echo 'c7cfa851e3072bcc766e25b2a031a2e1a2ef917129da8c404ffb84558bbf19eb  tomato-start.sh' | sha256sum -c - &&
bash tomato-start.sh
```

The script checks the supplied host fingerprint, installs missing dependencies
and creates 2 GiB persistent swap only on an eligible ext4 root with sufficient
space and no configured swap. It exports deployment files from the verified
revision into `~/tomato-runtime`. Use this directory and `sudo -n docker`
for subsequent Compose operations. Keep the original runtime environment
file with the database volumes. Never regenerate passwords for existing data.

At the hidden prompts enter the ACME contact and the exact value of
`COMPETITION_PAYMENT_WEBHOOK_SECRET` from the local ignored environment,
without dotenv delimiters. No provider credential was identified, so
support defaults to deterministic responses. Keep the terminal open until
testing ends. Services run detached with restart policies.

The in-host client verifies TLS through the Docker host gateway. Separately
check all five routes from outside AWS, the revision header and the JS asset.
Only choose FULL after external checks, smoke, six orders and review of
`resource-samples.log`. Leave the prompt open during that review. The tests
persist synthetic actors and orders. Avoid overlapping or repeating runs in
the same area because existing riders can receive the new offers.

## Active installation

The 2 GB Lightsail installation is live. The December 27 external check
confirmed the pinned revision and certificate. Keep the existing deployment
running through January 31, 2027. Check DNS renewal, instance availability,
disk use and backups throughout the evaluation period. A new CI image does
not replace the running digest. The bootstrap above is for initial setup.
Rerunning it stops writers and creates additional synthetic data.

For read-only checks in browser SSH use the deployed configuration.

```bash
cd "$HOME/tomato-runtime"
sudo -n docker compose --env-file .env.production -f compose.production.yaml ps -a
free -m
tail -22 resource-samples.log
```

The 2 GB profile uses 128 MiB PostgreSQL shared buffers, a 35-connection
limit, at most eight API connections, two dispatch jobs and one publisher
connection. The larger defaults below apply to the unmodified Compose file.

## FULL exercise evidence

The operator reported that recovery monitoring reached `DONE`. Preserve
the existing release and saved outputs. Review the aggregate JSON when it
is available. The following notes describe the recovery procedure used
for the interrupted exercise.

Use [the detached recovery helper](../deploy/recover-full.sh) as ubuntu.
Run it by absolute path from the operations checkout. The original release
tree predates this helper. It uses a transient systemd service and a lock.
It checks running clients and saved output, including progress lines before
the final JSON. A complete aggregate with `passed=false` is still a result.
If the original file exists but no complete result or active client remains,
the helper allows one recovery attempt. The original file is preserved.
Inspect `~/tomato-runtime/full-progress.log` for samples and results.
Post-run samples cannot reconstruct lost peaks. A recovery run adds synthetic
data to the same database. Do not rerun the installer to resume the test.

## Release image

The release job runs on main after Backend CI. It builds linux/amd64 from
`backend/uv.lock`, starts the production topology with a local CA, exercises
the image over HTTPS, restarts services and verifies an isolated database
restore before publishing the tested image. Use the exact digest in the
successful job summary, such as `ghcr.io/yashasvijadav03/tomato-live/backend@sha256:<digest>`.
The Git SHA is baked in and returned as `X-Tomato-Revision` on `/health/live`.

GHCR package visibility is separate from the repository. For a private image,
configure Docker on the host with a scoped registry credential granting
package read access. If the package owner sets public visibility, the host
can pull anonymously.
[GitHub Container Registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) ·
[Package access and visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

## First deployment

1. Point the hostname's A record to the VPS. Publish an AAAA record only if
   IPv6 is routed, the proxy ports are bound on IPv6 and the firewall permits it. Expose TCP 80/443 and
   restrict SSH to approved access. Keep the Docker daemon and data ports
   private. DNS and TCP 80/443 allow automatic public certificate issuance
   and renewal. [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)
2. Clone the repository and check out the release SHA on the host. Create
   the ignored production file with owner-only permissions using
   `(umask 077; touch .env.production)` and edit it locally on the host.
   Use single-quoted dotenv values for literals containing a dollar sign
   and confirm the configured evaluator value without echoing it.
3. Run `bash deploy/release.sh --check` from the repository root to validate
   the digest and configuration, then run `bash deploy/release.sh`. It pulls images
   before stopping writers, starts healthy data services, and gates
   application startup on the one-shot Alembic container. Its digest check
   rejects tag-only release references. A schema error leaves writers
   stopped. Inspect the migration logs before resuming.
4. From outside the VPS, verify `/health/live`, `/health/ready`, `/docs` and
   `/openapi.json`, then run the release smoke below. Keep the instance and
   services running through January 31, 2027.

Configure these production variables.

| Variable | Value |
| --- | --- |
| `BACKEND_IMAGE` | GHCR digest of the verified linux/amd64 release |
| `PUBLIC_HOST` / `ACME_EMAIL` | Bare public DNS hostname and certificate contact |
| `POSTGRES_BOOTSTRAP_PASSWORD` | Independent password for PostgreSQL administration |
| `MIGRATION_PASSWORD` | Independent password for `tomato_migrator` |
| `POSTGRES_PASSWORD` | Independent password for the runtime `tomato_app` role |
| `REDIS_PASSWORD` | Independent Redis password |
| `JWT_SECRET` | Independent signing secret of at least 32 characters |
| `PAYMENT_WEBHOOK_SECRET` | Exact evaluator-supplied secret via the deployment environment |
| `CORS_ORIGINS` | Optional explicit JSON origin array, empty for same-origin |

Generate new non-evaluator secrets independently with `openssl rand -hex 32`.
The initialized database roles persist. To rotate a database password, change
it interactively with PostgreSQL's `\password` on the host, update the env file
and recreate the affected services. Editing Compose variables alone does not
change an initialized role.

The evaluation Compose configuration enables actor creation, batching, surge and
distributed rate limiting. The actor hook remains public without a bearer
token. Default actor caps allow 1,000 riders, 100 restaurants and 1,000
customers per request with capacity up to 20. Default quotas allow 20 eval
batches per source per minute, 240 offer polls per rider per minute and 120
GPS writes per rider per minute. Use synthetic customer, rider and restaurant
tokens from the hook. Create any administrator through the documented
provisioning mechanism with a secure one-time password exchange.

The API accepts forwarded peer metadata from Caddy only, at
`10.83.95.2`. Caddy sets the address from the TCP peer and preserves bearer
authentication and Last-Event-ID. Caddy streams SSE immediately, with no
compression, response buffering or body-wide timeout. Its 20-second header
timeout applies before response headers arrive. Heartbeats run every 15
seconds. If hosting adds another proxy, reassess trusted hops, preserve
streaming, and use an idle timeout above heartbeat cadence before going live.
[Caddy reverse proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

## Support provider and public acceptance

Keep `SUPPORT_PROVIDER=disabled` for grounded deterministic fallback. To
enable the already integrated model, set `SUPPORT_PROVIDER=openai_compatible`,
`SUPPORT_BASE_URL`, `SUPPORT_MODEL` and `SUPPORT_API_KEY` directly in the
host environment file and recreate the API. Rotate a failed or exposed key
at the provider before replacing it. When a provider fails, the API retains
its grounded database response and reports deterministic fallback.
The production Compose default model, `openai/gpt-oss-120b`, is a listed
tool-capable option on Groq's developer tier. Confirm access for the key's
project before enabling it.
[Groq models](https://console.groq.com/docs/models) ·
[Groq tool support](https://console.groq.com/docs/tool-use/overview)

Run from an external client using a read into the process environment so
the value stays out of history. Set the public URL and exact release revision
before running the smoke.

```bash
read -rsp 'Evaluator webhook secret: ' PAYMENT_WEBHOOK_SECRET; echo
export PAYMENT_WEBHOOK_SECRET
cd backend
uv run --locked python -m app.cli.release_smoke --allow-remote \
  --url "$TOMATO_PUBLIC_URL" --revision "$TOMATO_RELEASE_SHA"
unset PAYMENT_WEBHOOK_SECRET
```

Add `--require-provider` to require real tool usage on both questions. This
smoke leaves one synthetic delivered order for inspection. It verifies
idempotency, signature rejection, signed payments and replay rejection,
the genuine offer-expiry interval, reassignment, authenticated movement
and ETA, cross-customer denials, Last-Event-ID, capacity release and support
facts. Public bonus demonstrations remain outstanding. Use the existing local bonus fixtures as their
reproduction guide. [Bonus measurements](PERFORMANCE.md#stand-alone-bonus-demonstrations)

## Operating the services

Define this helper in a Bash shell at the repository root:

```bash
prod() { docker compose --env-file .env.production -f compose.production.yaml "$@"; }
prod ps -a
prod logs --tail=100 api worker publisher migrate caddy
docker stats --no-stream
df -h
free -h
```

- **Stop and restart.** Use `prod stop caddy api worker publisher` to take
  traffic offline while keeping database volumes. Use `prod up -d --wait`
  to start again. Restart only an affected service when practical. Expect
  SSE clients to reconnect and replay the last event cursor. Expired leases
  are reclaimable and committed outbox events are published on recovery.
- **Upgrade.** Take a backup, save the prior digest and configuration, then
  run the new checkout and digest through `deploy/release.sh`. Inspect
  migration exit status and readiness. Retest through the public hostname.
- **Rollback.** If the newer schema is backward-compatible, restore the
  prior checkout and image digest, and start the old runtime without an
  automatic downgrade. If it is incompatible, keep writers stopped and
  recover from a verified backup onto replacement storage. Avoid executing
  destructive downgrades against the live database.
- **Watch resources.** Check disk free space and backup sizes daily, and
  inspect memory, container restart counts and warning/error logs.
  Budget 12 API DB connections, 4 dispatch connections and 1 publisher
  connection. PostgreSQL allows 50 total. Compose applies memory
  limits and bounds each service's rotated logs. Redis persists rate
  buckets with an AOF fsynced every second. PostgreSQL holds the durable
  orders, queue and outbox. Redis fan-out can recover from those records.
- **Migration failures.** Use `prod logs migrate` and check the migrator
  credentials and PostgreSQL privileges. The data container stays available.
  Back up before repairing a failed upgrade. Keep database volumes intact.

## Backup and restore

Write a nightly custom-format dump to an owner-only directory outside the
checkout, and before any upgrade. Copy an encrypted copy to separate
authorized storage. Apply a retention policy that covers the evaluation
window and monitor job failures. Database dumps contain actor and order data.

```bash
mkdir -p -m 700 "$HOME/tomato-backups"
archive="$HOME/tomato-backups/tomato-$(date -u +%Y%m%d-%H%M%S).dump"
bash deploy/backup.sh dump "$archive"
bash deploy/backup.sh rehearse "$archive"
```

The rehearsal restores to a freshly named isolated database, verifies
PostGIS, Alembic and orders, and drops only its own temporary database.
It leaves the original database intact. For disaster recovery, initialize a
replacement host or volume with the same roles and fresh matching secrets.
Start PostgreSQL only and confirm the new `tomato_live` database is empty of
application tables. Restore as its bootstrap administrator to preserve
ownership and grants. Run migrations, start the other services, verify
health and keep the prior volume untouched until acceptance is complete.

```bash
# Run on the confirmed replacement database server only.
prod exec -T postgres pg_restore -U postgres --exit-on-error --single-transaction \
  -d tomato_live < "$archive"
```

To reproduce the production-shaped HTTPS and restore exercise on a Linux
Docker host, run `bash deploy/rehearse.sh IMAGE REVISION` with a loaded test
image, Docker Compose v2, curl, openssl and uv. It binds its ports to loopback
and trusts the disposable Caddy CA only for that local check.

## Frontend release

The existing backend release image now includes the Vite build produced
from `frontend/package-lock.json`. Caddy serves one public HTTPS origin.
FastAPI serves compiled assets and explicit UI history routes behind the
proxy. API, Swagger, OpenAPI, health and authenticated SSE keep their
existing paths. The successful workflow's digest still covers the API,
worker, outbox publisher and one-shot migrations.

For a manual reproducible image build from the repository root:

```bash
docker build --target release --build-context web=frontend \
  --build-arg "RELEASE_SHA=$(git rev-parse HEAD)" \
  --platform linux/amd64 -t tomato-live:release backend
```

Use the published digest for deployment via `deploy/release.sh`. After
release, verify `/`, `/customer/<order-id>`, `/engineering`, `/docs`,
a static JS asset and the external evaluator smoke. The existing HTTPS
rehearsal checks static assets and verifies that an unknown API route
still returns HTTP 404. Keep the public map tile provider reachable from
browsers. It receives tile requests, while delivery markers remain
client-side and obtain their data from authenticated application routes.

To demonstrate admin operations, provision an individual admin account
using the approved host process and deliver the password securely.
Synthetic role provisioning never creates an admin. The server-side
synthetic payment procedure in the [README](../README.md#synthetic-demo)
uses loopback development services.
