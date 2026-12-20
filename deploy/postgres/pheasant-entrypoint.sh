#!/usr/bin/env bash
set -euo pipefail

previous="${PHEASANT_PREVIOUS_PGDATA:-/var/lib/pheasant-previous-postgres}"
current="${PGDATA:-/var/lib/postgresql/data}"

if [ "${1:-postgres}" = postgres ] \
    && [ ! -s "$current/PG_VERSION" ] \
    && { [ -s "$previous/PG_VERSION" ] || [ -s "$previous/data/PG_VERSION" ]; } \
    && [ "${PHEASANT_POSTGRES_ALLOW_FRESH:-}" != 1 ]; then
    cat >&2 <<EOF
pheasant-postgres: refusing to initialize an empty database.

The previous database volume (mounted at $previous) holds a PostgreSQL
cluster, and this image's data directory ($current) is empty. Starting
would give the stack an empty database while the old one sits unused.

Move the data with a backup and restore (nothing is deleted):
  1. with the stack still on its previous image: docker compose run --rm backup
  2. upgrade, then:  PHEASANT_POSTGRES_ALLOW_FRESH=1 docker compose up -d postgres
  3.                 docker compose run --rm restore <backup-name>
  4.                 docker compose up -d
See deploy/postgres/README.md#upgrading-an-existing-stack.
EOF
    exit 64
fi

exec docker-entrypoint.sh "$@"
