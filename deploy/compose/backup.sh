#!/usr/bin/env bash
set -euo pipefail

BACKUPS="${BACKUPS_DIR:-/backups}"
STATE="${STATE_DIR:-/state}"
MEMORY="${MEMORY_DIR:-/memory}"
SECRETS="${SECRETS_DIR:-/secrets}"
WRITERS="${PHEASANT_WRITERS-indexer}"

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
trap 'rm -rf "$work"' EXIT

echo "pheasant-kb: dumping the database"
pg_dump --format=custom --no-owner --file="$work/db.pgdump"

archive() {
    local name="$1" dir="$2"
    shift 2
    if [ -d "$dir" ]; then
        echo "pheasant-kb: archiving $dir"
        tar -czf "$work/$name.tar.gz" -C "$dir" --anchored --exclude='./.replaced-*' "$@" .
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

{
    echo "created_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "pg_dump=$(pg_dump --version)"
} > "$work/backup.txt"
(cd "$work" && sha256sum -- *.pgdump *.tar.gz backup.txt > SHA256SUMS)

mv "$work" "$BACKUPS/$name"
trap - EXIT

owner="$(stat -c %u:%g "$BACKUPS")"
chown -R "$owner" "$BACKUPS/$name" 2>/dev/null || true

echo "pheasant-kb: backup written: $name (in PHEASANT_BACKUP_PATH, ./backups by default)"
echo "pheasant-kb: restore it with: docker compose run --rm restore $name"
