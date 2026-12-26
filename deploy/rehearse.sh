#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ $# != 2 ]]; then
    printf 'Usage: %s IMAGE EXPECTED_REVISION\n' "$0" >&2
    exit 2
fi
export BACKEND_IMAGE=$1
revision=$2
scratch=$(mktemp -d)
export TOMATO_ENV_FILE="$scratch/test.env"
# Supply only generated test values. Never copy the deployment environment into the rehearsal.
{
    for name in POSTGRES_BOOTSTRAP_PASSWORD MIGRATION_PASSWORD POSTGRES_PASSWORD \
                REDIS_PASSWORD JWT_SECRET PAYMENT_WEBHOOK_SECRET; do
        printf '%s=%s\n' "$name" "$(openssl rand -hex 32)"
    done
    printf 'EDGE_BIND=127.0.0.1\nHTTP_PORT=18080\nHTTPS_PORT=18443\nPUBLIC_HOST=localhost\n'
    printf 'ACME_EMAIL=release-test@example.invalid\nSUPPORT_PROVIDER=disabled\n'
} > "$TOMATO_ENV_FILE"
export COMPOSE_PROJECT_NAME="tomato-release-rehearsal-$$"
compose=(docker compose --env-file "$TOMATO_ENV_FILE" -f compose.production.yaml
         -f deploy/compose.rehearsal.yaml)
cleanup() {
    "${compose[@]}" down
    rm -f -- "$scratch/root.crt" "$scratch/orders.dump" "$TOMATO_ENV_FILE"
    rmdir -- "$scratch"
}
trap cleanup EXIT

"${compose[@]}" config --quiet
test_digest=$(printf '%064d' 0)
BACKEND_IMAGE="ghcr.io/example/backend@sha256:$test_digest" bash deploy/release.sh --check
if bash deploy/release.sh --check; then
    printf 'Production preflight accepted a mutable image tag.\n' >&2
    exit 1
fi
"${compose[@]}" up -d --wait --wait-timeout 150
for _ in $(seq 1 20); do
    if "${compose[@]}" cp caddy:/data/caddy/pki/authorities/local/root.crt \
        "$scratch/root.crt" 2>/dev/null; then
        break
    fi
    sleep 1
done
[[ -s $scratch/root.crt ]]
url=https://localhost:18443
curl_opts=(--silent --show-error --cacert "$scratch/root.crt" --max-time 6)
curl "${curl_opts[@]}" --fail "$url/health/ready"
printf '\n'
for route in / /customer/00000000-0000-4000-8000-000000000000 /engineering; do
    page=$(curl "${curl_opts[@]}" --fail "$url$route")
    [[ $page == *'Tomato Live | Dispatch Control'* ]]
done
asset=$(printf '%s\n' "$page" | sed -n 's/.*src="\(\/assets\/[^"]*\.js\)".*/\1/p')
[[ -n $asset ]]
curl "${curl_opts[@]}" --fail "$url$asset" -o /dev/null
missing=$(curl "${curl_opts[@]}" -o /dev/null -w '%{http_code}' "$url/api/unknown-route")
[[ $missing == 404 ]]
(
    cd backend
    uv run --locked --env-file "$TOMATO_ENV_FILE" python -m app.cli.release_smoke \
        --url "$url" --ca-file "$scratch/root.crt" --revision "$revision"
)

# Each spoofed header must consume the same socket peer quota. The lifecycle used one token.
# Starting with a possibly refilled bucket, 24 rapid requests must still hit the 20-token quota.
body='{"riders":0,"restaurants":0,"customers":0,"near":{"lat":23.35,"lng":72.87},"rider_capacity":1}'
blocked=false
for i in $(seq 1 24); do
    status=$(curl "${curl_opts[@]}" -o /dev/null -w '%{http_code}' \
        -H 'Content-Type: application/json' -H "X-Forwarded-For: 198.51.100.$i" \
        --data "$body" "$url/api/eval/actors")
    if [[ $status == 429 ]]; then
        blocked=true
        break
    fi
    [[ $status == 200 ]]
done
[[ $blocked == true ]]
printf 'Changing supplied forwarding headers did not bypass the peer quota.\n'

"${compose[@]}" restart redis api worker publisher
for _ in $(seq 1 30); do
    if curl "${curl_opts[@]}" --fail "$url/health/ready" 2>/dev/null; then
        break
    fi
    sleep 1
done
curl "${curl_opts[@]}" --fail "$url/health/ready"
printf '\n'
# Check the database remained authoritative and the publisher caught up after restart.
for _ in $(seq 1 30); do
    persisted=$("${compose[@]}" exec -T postgres psql -X -At -U postgres -d tomato_live \
        -c "SELECT EXISTS (SELECT 1 FROM orders WHERE status='DELIVERED') AND NOT EXISTS (SELECT 1 FROM order_events WHERE published_at IS NULL)")
    [[ $persisted == t ]] && break
    sleep 1
done
[[ $persisted == t ]]
bash deploy/backup.sh dump "$scratch/orders.dump"
bash deploy/backup.sh rehearse "$scratch/orders.dump"
