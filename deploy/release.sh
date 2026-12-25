#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
compose=(docker compose --env-file .env.production -f compose.production.yaml)
image=$("${compose[@]}" config --images api)
if [[ ! $image =~ ^ghcr\.io/[a-z0-9_./-]+@sha256:[0-9a-f]{64}$ ]]; then
    printf '%s\n' 'BACKEND_IMAGE must be an immutable GHCR digest.' >&2
    exit 1
fi

# Pull before touching running services. Keep the previous image digest for rollback.
"${compose[@]}" pull
"${compose[@]}" up -d --wait --wait-timeout 120 postgres redis
# Hold database writers during migrations. This also makes failure visible before restart.
"${compose[@]}" stop caddy api worker publisher
"${compose[@]}" up -d --wait --wait-timeout 120
"${compose[@]}" ps -a
