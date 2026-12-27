#!/usr/bin/env bash
# Run as ubuntu in Lightsail browser SSH. Never pass secrets as arguments.
set +x
set -euo pipefail
umask 077
sha=26cb06a9a5f86a5474b4f59222e13f0621572b82
image=ghcr.io/yashasvijadav03/tomato-live/backend@sha256:e07c14575acb930d22f4750c295eb1497902749f62f25ec98bc7706b78dfa94c
domain=tomato-live-prod.duckdns.org
repo=https://github.com/YashasviJadav03/tomato-live.git
die() { echo "$1" >&2; exit 1; }
[[ $(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}') == SHA256:cOfygO0VJUM2Hh3ya7/iuNBzFHdy6tGnr5ZZR04zwLk ]] || die 'Host fingerprint mismatch. Stop.'
[[ $(id -un) == ubuntu && $(uname -m) == x86_64 ]] || die 'Unexpected user or architecture'
cd "$HOME"
free -h
df -h /
sudo -n ss -lnt
docker_cmd() { sudo -n docker "$@"; }
if ! command -v git || ! command -v docker || ! docker_cmd compose version || ! command -v curl; then
    sudo -n apt-get update
    sudo -n apt-get install -y git curl ca-certificates
    if ! command -v docker; then sudo -n apt-get install -y docker.io; fi
    docker_cmd compose version || sudo -n apt-get install -y docker-compose-v2
fi
sudo -n systemctl enable --now docker
docker_cmd version --format '{{.Server.Version}}'
docker_cmd compose version
if [[ $(awk '/SwapTotal/{print $2}' /proc/meminfo) == 0 ]] &&
   [[ $(findmnt -no FSTYPE /) == ext4 && ! -e /tomato.swap ]] &&
   [[ $(df -Pm / | awk 'END{print $4}') -gt 8192 ]] &&
   ! grep -Eq '^[^#[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+swap[[:space:]]' /etc/fstab; then
    sudo -n install -m 600 /dev/null /tomato.swap
    sudo -n dd if=/dev/zero of=/tomato.swap bs=1M count=2048 status=none
    sudo -n mkswap /tomato.swap
    sudo -n swapon /tomato.swap
    echo '/tomato.swap none swap sw,nofail 0 0' | sudo -n tee -a /etc/fstab >/dev/null
fi
free -h
getent ahostsv4 "$domain" | awk '{print $1}' | sort -u | grep -Fx '3.104.249.122' || die 'Check DuckDNS A record'
[[ -d tomato-live/.git ]] || git clone "$repo" tomato-live
cd tomato-live
[[ $(git remote get-url origin) == "$repo" ]] || die 'Unexpected Git remote'
git cat-file -e "$sha^{commit}" || git fetch origin main
if [[ $(git rev-parse HEAD) != "$sha" ]]; then
    git diff --quiet HEAD || die 'Preserve existing checkout changes'
    git checkout --detach "$sha"
fi
git rev-parse HEAD
mkdir -p -m 700 "$HOME/tomato-runtime"
git archive "$sha" deploy compose.production.yaml | tar -x -C "$HOME/tomato-runtime"
cd "$HOME/tomato-runtime"
chmod 644 deploy/init-roles.sql deploy/Caddyfile deploy/tomato-proxy.caddy
# Keep the original Compose project name, networks and volume identities.
sed -i -e 's/shared_buffers=256MB, -c, max_connections=50/shared_buffers=128MB, -c, max_connections=35, -c, work_mem=2MB/' \
    -e 's/1536m/640m/' -e 's/384m/160m/' -e 's/192mb/64mb/' \
    -e 's/512m/384m/' -e 's/192m/128m/' \
    -e '/^  worker:$/,/^  publisher:$/s/256m/192m/' \
    -e '/^  worker:$/,/^  publisher:$/s/environment: \*runtime-env/environment:\n      <<: *runtime-env\n      DISPATCH_WORKER_CONCURRENCY: "2"/' \
    -e 's/POSTGRES_POOL_SIZE: "8"/POSTGRES_POOL_SIZE: "6"/; s/POSTGRES_MAX_OVERFLOW: "4"/POSTGRES_MAX_OVERFLOW: "2"/' compose.production.yaml
if [[ ! -e .env.production ]]; then
    volumes=$(docker_cmd volume ls -q)
    if grep -Eq '^tomato-live-production_(postgres|redis)-data$' <<<"$volumes"; then
        die 'Existing data found. Restore matching protected environment before deployment.'
    fi
    python3 - "$domain" "$image" <<'PY'
import getpass, os, re, secrets, sys, warnings
warnings.simplefilter("error", getpass.GetPassWarning)
email = getpass.getpass("ACME contact email (hidden): ").strip()
if not re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
    sys.exit("Check ACME contact")
value = getpass.getpass("Exact COMPETITION_PAYMENT_WEBHOOK_SECRET value (hidden, no dotenv quotes): ")
if not value or any(c in value for c in "'\\\r\n\0"):
    sys.exit("Unsupported dotenv literal. Stop for manual protected configuration.")
env = dict(PUBLIC_HOST=sys.argv[1], BACKEND_IMAGE=sys.argv[2], ACME_EMAIL=email,
           PAYMENT_WEBHOOK_SECRET=value, SUPPORT_PROVIDER="disabled")
for name in ("POSTGRES_BOOTSTRAP_PASSWORD", "MIGRATION_PASSWORD", "POSTGRES_PASSWORD",
             "REDIS_PASSWORD", "JWT_SECRET"):
    env[name] = secrets.token_hex(32)
with open(".env.production", "x") as out:
    for key, item in env.items():
        print(f"{key}='{item}'", file=out)
PY
fi
[[ -f .env.production && ! -L .env.production && -O .env.production ]] || die 'Check environment ownership'
chmod 600 .env.production
grep -Fxq "BACKEND_IMAGE='$image'" .env.production || die 'Unexpected release image'
prod() { docker_cmd compose --env-file .env.production -f compose.production.yaml "$@"; }
sudo -n bash deploy/release.sh --check
sudo -n bash deploy/release.sh
[[ $(docker_cmd inspect -f '{{.State.ExitCode}}' "$(prod ps -aq migrate)") == 0 ]]
prod exec -T postgres psql -U postgres -d tomato_live -Atc 'select version_num from alembic_version; select postgis_version();'
prod exec -T redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping'
prod exec -T api python -c 'import os; assert all(os.environ[k]=="true" for k in ("ENABLE_EVAL_ACTORS","ENABLE_ROUTE_BATCHING","ENABLE_SURGE_DISPATCH","ENABLE_RATE_LIMITING"))'
url=https://$domain
probe() { curl -fsS --max-time 10 --resolve "$domain:443:127.0.0.1" "$url$1"; }
for i in {1..36}; do
    if probe /health/ready >/dev/null 2>&1; then break; fi
    sleep 5
done
for path in / /docs /openapi.json /health/live /health/ready; do
    probe "$path" >/dev/null
    echo "HTTPS via local Caddy OK $path"
done
asset=$(probe / | grep -oE '/assets/[A-Za-z0-9_.-]+\.js' | head -1)
probe "$asset" >/dev/null
echo "Asset OK $asset"
monitor() {
    while :; do
        date -u
        free -m
        docker_cmd stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' $(prod ps -q)
        prod ps -aq | xargs -r sudo -n docker inspect -f '{{.Name}} {{.State.Status}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}'
        prod exec -T postgres psql -U postgres -Atc "select 'connections=' || count(*) from pg_stat_activity where backend_type='client backend';"
        sleep 8
    done
}
monitor </dev/null >resource-samples.log 2>&1 &
monitor_pid=$!
trap 'kill "$monitor_pid" 2>/dev/null || true; tail -22 resource-samples.log' EXIT
# Separate client with only the signing secret, TLS verified against Caddy.
client() {
    sed -n "s/^PAYMENT_WEBHOOK_SECRET='\(.*\)'$/\1/p" .env.production |
        docker_cmd run --rm -i --memory=192m --add-host "$domain:host-gateway" "$image" \
        sh -ec 'IFS= read -r PAYMENT_WEBHOOK_SECRET; export PAYMENT_WEBHOOK_SECRET; exec python -m "$@"' \
        sh "app.cli.$1" --allow-remote --url "$url" "${@:2}"
}
client release_smoke --revision "$sha"
client simulator --orders 6 --riders 4 --customers 6 --restaurants 1 --duration 15 --tracks 2 --support 2 --concurrency 4 | tee small.json
echo 'Review resource-samples.log and independent public checks before the full run.'
tail -22 resource-samples.log
read -rp 'Type FULL for 300 orders with 100 riders, or Enter to finish: ' choice </dev/tty
if [[ $choice == FULL ]]; then
    ! grep -Eq 'oom=true|restarts=[1-9]' resource-samples.log || die 'Investigate container failures first'
    client simulator --mode evaluator | tee evaluator.json
fi
prod ps -a
free -h
