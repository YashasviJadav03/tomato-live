#!/usr/bin/env bash
# Ubuntu Lightsail only. Run with bash as ubuntu, never with tracing.
set +x
set -euo pipefail
umask 077
cd "$HOME/tomato-runtime"
unit=tomato-full-watch
if [[ ${1:-} != --watch ]]; then
    [[ $(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}') == SHA256:cOfygO0VJUM2Hh3ya7/iuNBzFHdy6tGnr5ZZR04zwLk ]] || { echo 'Host mismatch'; exit 1; }
    touch full-progress.log
    if ! sudo -n systemctl is-active --quiet "$unit"; then
        sudo -n systemd-run --collect --unit="$unit" --uid=ubuntu --setenv=HOME="$HOME" \
          --working-directory="$PWD" /bin/bash "$(realpath "$0")" --watch
    fi
    tail -n 3 -f full-progress.log &
    viewer=$!
    trap 'kill "$viewer" 2>/dev/null || true' EXIT
    while sudo -n systemctl is-active --quiet "$unit"; do sleep 3; done
    sleep 2
    echo 'Monitoring ended. Results and samples are in ~/tomato-runtime/full-progress.log'
    exit
fi
exec 9>full.lock
flock -n 9 || exit 0
exec >>full-progress.log 2>&1
trap 'echo "Stopped at line $LINENO. No automatic repeat."' ERR
img=ghcr.io/yashasvijadav03/tomato-live/backend@sha256:e07c14575acb930d22f4750c295eb1497902749f62f25ec98bc7706b78dfa94c
host=tomato-live-prod.duckdns.org
d(){ sudo -n docker "$@"; }
p(){ d compose --env-file .env.production -f compose.production.yaml "$@"; }
summary(){
    date -u
    free -m
    local ids
    ids=$(p ps -q)
    [[ -n $ids ]] || return 1
    d stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' $ids
    d inspect -f '{{.Name}} {{.State.Status}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}' $ids
    p exec -T postgres psql -U postgres -Atc "select 'connections=' || count(*) from pg_stat_activity where backend_type='client backend';"
}
result(){
    # The normal stdout stream includes progress lines before the final object.
    python3 - <<'PY'
import json, pathlib, sys
root = pathlib.Path(".")
found = False
for path in [root/"evaluator.json",root/"full-captured.json",*root.glob("evaluator.partial.*")]:
    if not path.is_file():
        continue
    data = path.read_text(errors="replace")
    if "{" not in data:
        continue
    try:
        x = json.loads(data[data.index("{"):])
    except ValueError:
        continue
    if isinstance(x,dict) and isinstance(x.get("passed"),bool) and x.get("configured_orders")==300 and x.get("riders")==100:
        print("Completed aggregate from",path)
        print(json.dumps(x,indent=2))
        found = True
sys.exit(0 if found else 1)
PY
}
active(){
    local ids i args
    ids=$(d ps -q --no-trunc)
    for i in $ids; do
        args=$(d inspect -f '{{json .Args}}' "$i") || return 1
        if [[ $args == *app.cli.simulator* ]]; then echo "$i"; return 0; fi
    done
    return 0
}
date -u
if [[ -f resource-samples.log ]]; then echo 'Last original samples'; tail -22 resource-samples.log; fi
running=$(active)
if [[ -n $running ]]; then
    echo 'Watching existing simulator. No new client.'
    if [[ -s full-captured.json ]]; then cp full-captured.json "evaluator.partial.$(date +%s)"; fi
    d logs -f "$running" >full-captured.json 2>/dev/null & reader=$!
    while [[ $(active) == "$running" ]]; do summary || true; sleep 8; done
    wait "$reader" || true
    sleep 2
else
    echo 'No running simulator found.'
fi
if result; then summary; echo DONE; exit 0; fi
if [[ -e full-retry.started ]]; then echo 'Recovery already attempted. No further retry.'; summary; exit 0; fi
[[ -f evaluator.json ]] || { echo 'Missing original FULL file. Cannot establish interruption.'; exit 1; }
[[ $(d inspect -f '{{.Config.Image}}' "$(p ps -q api)") == "$img" ]]
curl -fsS --resolve "$host:443:127.0.0.1" "https://$host/health/ready" >/dev/null
grep -q "^PAYMENT_WEBHOOK_SECRET='.\+'" .env.production
summary
[[ -z $(active) ]] || { echo 'Another client started. Stopping.'; exit 0; }
if result; then exit 0; fi
cp evaluator.json "evaluator.partial.$(date +%s)"
touch full-retry.started
echo 'Interrupted output. Starting one detached FULL recovery.'
(while true; do sleep 10; summary || true; done) & monitor=$!
trap 'kill "$monitor" 2>/dev/null || true' EXIT
rc=0
sed -n "s/^PAYMENT_WEBHOOK_SECRET='\(.*\)'$/\1/p" .env.production |
    d run --name tomato-full-recovery --rm -i --pull=never --memory=192m --add-host "$host:host-gateway" "$img" \
    sh -ec 'IFS= read -r PAYMENT_WEBHOOK_SECRET; export PAYMENT_WEBHOOK_SECRET; exec python -m app.cli.simulator --allow-remote --url "$1" --mode evaluator' sh "https://$host" >evaluator.json 2>full-error.log || rc=$?
echo "Simulator exit $rc"
result || echo 'No complete aggregate. No further retry.'
summary
echo DONE
