#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --check ) ]]; then
    printf 'Usage: %s [--check]\n' "$0" >&2
    exit 2
fi
compose=(docker compose --env-file "${TOMATO_ENV_FILE:-.env.production}" -f compose.production.yaml)
image=$("${compose[@]}" config --environment | sed -n 's/^BACKEND_IMAGE=//p')
if [[ ! $image =~ ^ghcr\.io/[a-z0-9_./-]+@sha256:[0-9a-f]{64}$ ]]; then
    printf '%s\n' 'BACKEND_IMAGE must be an immutable GHCR digest.' >&2
    exit 1
fi
"${compose[@]}" config --quiet
if [[ ${1:-} = --check ]]; then
    printf 'Production Compose configuration is valid for %s\n' "$image"
    exit 0
fi

# Pull before touching running services. Keep the previous image digest for rollback.
"${compose[@]}" pull
"${compose[@]}" up -d --wait --wait-timeout 120 postgres redis
# Hold database writers during migrations. This also makes failure visible before restart.
"${compose[@]}" stop caddy api worker publisher
"${compose[@]}" up -d --wait --wait-timeout 120
"${compose[@]}" ps -a
