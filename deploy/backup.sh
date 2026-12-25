#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 2 || ( $1 != dump && $1 != rehearse ) ]]; then
    printf 'Usage: %s {dump|rehearse} /absolute/path/to/archive.dump\n' "$0" >&2
    exit 2
fi
archive=$2
[[ $archive = /* ]] || { printf 'Use an absolute archive path.\n' >&2; exit 2; }
cd "$(dirname "${BASH_SOURCE[0]}")/.."
compose=(docker compose --env-file "${TOMATO_ENV_FILE:-.env.production}" -f compose.production.yaml)
pg() {
    "${compose[@]}" exec -T postgres "$@"
}

if [[ $1 = dump ]]; then
    pending=$(mktemp "$archive.partial.XXXXXX")
    trap 'rm -f -- "$pending"' EXIT
    pg pg_dump -U postgres --format=custom tomato_live > "$pending"
    pg pg_restore --list < "$pending" > /dev/null
    # Atomically publish the completed archive and fail if that name is already in use.
    ln -- "$pending" "$archive"
    printf 'Backup verified as a readable archive.\n'
else
    pg pg_restore --list < "$archive" > /dev/null
    isolated="tomato_restore_$(date -u +%Y%m%d%H%M%S)_$$"
    pg createdb -U postgres --template=template0 "$isolated"
    trap 'pg dropdb -U postgres "$isolated"' EXIT
    pg pg_restore -U postgres --exit-on-error --single-transaction --no-owner --no-privileges \
        --dbname="$isolated" < "$archive"
    pg psql -X -v ON_ERROR_STOP=1 -U postgres -d "$isolated" \
        -c 'SELECT postgis_lib_version(), version_num FROM alembic_version' \
        -c 'SELECT count(*) AS restored_orders FROM orders'
    printf 'Restore rehearsal completed in an isolated database.\n'
fi
