#!/usr/bin/env bash
set -euo pipefail

BACKUPS="${BACKUPS_DIR:-/backups}"
STATE="${STATE_DIR:-/state}"
MEMORY="${MEMORY_DIR:-/memory}"
SECRETS="${SECRETS_DIR:-/secrets}"
WRITERS="${PHEASANT_WRITERS-indexer}"
CONFIG="${CONFIG_FILE:-/config/pheasant.yaml}"

newest_bin="$(ls -d "${PG_LIB_DIR:-/usr/lib/postgresql}"/*/bin 2>/dev/null | sort -V | tail -n 1 || true)"
if [ -n "$newest_bin" ]; then
    PATH="$newest_bin:$PATH"
fi

running() {
    timeout 2 bash -c "exec 3<>/dev/tcp/$1/8765" 2>/dev/null
}

for writer in $WRITERS; do
    if running "$writer"; then
        echo "pheasant-kb: WARNING: $writer is running, so /state may move during the copy." >&2
        echo "pheasant-kb: for an exact backup: docker compose stop $writer, back up, docker compose start $writer." >&2
        echo "pheasant-kb: continuing; run a repair sync after restoring this backup." >&2
    fi
done

name="pheasant-kb-$(date -u +%Y%m%dT%H%M%SZ)"
work="$BACKUPS/.$name.partial"
mkdir -p "$BACKUPS"
rm -rf "$work"
mkdir "$work"
vault=""
trap 'rm -rf "$work" "$vault"' EXIT
started="$(date +%s)"

if [ -n "${PHEASANT_BACKUP_PASSPHRASE:-}" ]; then
    vault="$(mktemp -d)"
    chmod 0700 "$vault"
    (umask 077 && printf '%s' "$PHEASANT_BACKUP_PASSPHRASE" > "$vault/passphrase")
    export GNUPGHOME="$vault"
    echo "pheasant-kb: encrypting this backup (AES-256, PHEASANT_BACKUP_PASSPHRASE)"
fi

seal() {
    if [ -n "$vault" ]; then
        gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$vault/passphrase" \
            --symmetric --cipher-algo AES256 --compress-algo none --output "$work/$1.gpg"
    else
        cat > "$work/$1"
    fi
}

echo "pheasant-kb: dumping the database"
if [ -n "$vault" ]; then
    pg_dump --format=custom --no-owner | seal db.pgdump
else
    pg_dump --format=custom --no-owner --file="$work/db.pgdump"
fi

copied() {
    local dir="$1" code=0
    shift
    tar -cz -C "$dir" --anchored --exclude='./.replaced-*' "$@" . || code=$?
    if [ "$code" = 1 ]; then
        echo "pheasant-kb: $dir changed during the copy; run a repair sync after restoring" >&2
        return 0
    fi
    return "$code"
}

archive() {
    local name="$1" dir="$2"
    shift 2
    if [ -d "$dir" ]; then
        echo "pheasant-kb: archiving $dir"
        copied "$dir" "$@" | seal "$name.tar.gz"
    fi
}
skip=()
for entry in ${PHEASANT_BACKUP_STATE_EXCLUDE:-}; do
    entry="${entry#./}"
    echo "pheasant-kb: leaving out $STATE/${entry%/}"
    skip+=("--exclude=./${entry%/}")
done
archive state "$STATE" ${skip[@]+"${skip[@]}"}
archive memory "$MEMORY"
(umask 077 && archive secrets "$SECRETS")
if [ -f "$CONFIG" ]; then
    (umask 077 && seal config.yaml < "$CONFIG")
fi

counted() {
    psql --tuples-only --no-align --command "SELECT count(*) FROM $1" 2>/dev/null || true
}

{
    echo "created_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "pg_dump=$(pg_dump --version)"
    echo "pheasant_image=${PHEASANT_IMAGE:-unknown}"
    echo "encrypted=$([ -n "$vault" ] && echo yes || echo no)"
    for table in artifacts chunks graph_nodes graph_edges sources; do
        echo "rows_$table=$(counted "$table")"
    done
    echo "seconds=$(($(date +%s) - started))"
} > "$work/backup.txt"
(cd "$work" && sha256sum -- * > .sums && mv .sums SHA256SUMS)

mv "$work" "$BACKUPS/$name"
trap 'rm -rf "$vault"' EXIT

owner="$(stat -c %u:%g "$BACKUPS")"
chown -R "$owner" "$BACKUPS/$name" 2>/dev/null || true

echo "pheasant-kb: backup written: $name (in PHEASANT_BACKUP_PATH, ./backups by default)"
echo "pheasant-kb: restore it with: docker compose run --rm restore $name"
