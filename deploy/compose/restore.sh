#!/usr/bin/env bash
set -euo pipefail

BACKUPS="${BACKUPS_DIR:-/backups}"
STATE="${STATE_DIR:-/state}"
MEMORY="${MEMORY_DIR:-/memory}"
SECRETS="${SECRETS_DIR:-/secrets}"
WORKER_SECRET="${WORKER_SECRET_DIR:-/worker-secret}"
OWNER="${PHEASANT_OWNER:-10001:10001}"
SERVICES="${PHEASANT_SERVICES-api graph indexer logger}"

name=""
force=false
for arg in "$@"; do
    case "$arg" in
        --force) force=true ;;
        -*) echo "pheasant-kb: unknown option $arg" >&2; exit 2 ;;
        *) name="$arg" ;;
    esac
done
if [ -z "$name" ]; then
    echo "usage: docker compose run --rm restore <backup-name> [--force]" >&2
    echo "backups available:" >&2
    ls -1 "$BACKUPS" 2>/dev/null | grep -v '^\.' | grep -v '^pre-restore-' >&2 || echo "  (none)" >&2
    exit 2
fi
source_dir="$BACKUPS/$(basename "$name")"
sealed=""
[ -f "$source_dir/db.pgdump.gpg" ] && sealed=".gpg"
if [ ! -f "$source_dir/SHA256SUMS" ] || [ ! -f "$source_dir/db.pgdump$sealed" ]; then
    echo "pheasant-kb: $source_dir is not a pheasant-kb backup (no SHA256SUMS or db.pgdump)" >&2
    exit 1
fi

newest_bin="$(ls -d "${PG_LIB_DIR:-/usr/lib/postgresql}"/*/bin 2>/dev/null | sort -V | tail -n 1 || true)"
if [ -n "$newest_bin" ]; then
    PATH="$newest_bin:$PATH"
fi

vault="$(mktemp -d)"
chmod 0700 "$vault"
toc="$vault/toc"
trap 'rm -rf "$vault"' EXIT
started="$(date +%s)"
if [ -n "$sealed" ]; then
    if [ -z "${PHEASANT_BACKUP_PASSPHRASE:-}" ]; then
        echo "pheasant-kb: $name is encrypted; set PHEASANT_BACKUP_PASSPHRASE to the one it was made with" >&2
        exit 1
    fi
    (umask 077 && printf '%s' "$PHEASANT_BACKUP_PASSPHRASE" > "$vault/passphrase")
    export GNUPGHOME="$vault"
fi

opened() {
    if [ -n "$sealed" ]; then
        gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$vault/passphrase" \
            --decrypt "$source_dir/$1.gpg"
    else
        cat "$source_dir/$1"
    fi
}

echo "pheasant-kb: verifying $name"
(cd "$source_dir" && sha256sum --check --quiet SHA256SUMS)
dump="$source_dir/db.pgdump"
if [ -n "$sealed" ]; then
    dump="$vault/db.pgdump"
    if ! (umask 077 && opened db.pgdump > "$dump"); then
        echo "pheasant-kb: refusing: the passphrase does not open $name; nothing was changed" >&2
        exit 1
    fi
fi

running=""
for service in $SERVICES; do
    if timeout 2 bash -c "exec 3<>/dev/tcp/$service/8765" 2>/dev/null; then
        running="$running $service"
    fi
done
if [ -n "$running" ]; then
    echo "pheasant-kb: refusing: still running:$running" >&2
    echo "pheasant-kb: stop them first: docker compose stop api graph indexer logger worker" >&2
    exit 1
fi

has_entries() {
    [ -d "$1" ] && [ -n "$(find "$1" -mindepth 1 -maxdepth 1 ! -name '.replaced-*' -print -quit)" ]
}
tables="$(psql --tuples-only --no-align --command \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")"
populated=""
[ "${tables:-0}" -gt 0 ] && populated="$populated database"
has_entries "$STATE" && populated="$populated /state"
has_entries "$MEMORY" && populated="$populated /memory"
if [ -n "$populated" ] && [ "$force" != true ]; then
    echo "pheasant-kb: refusing: this stack already holds data in:$populated" >&2
    echo "pheasant-kb: rerun with --force to replace it; the current data is kept aside, not deleted." >&2
    exit 1
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
if [ -n "$populated" ]; then
    keep="$BACKUPS/pre-restore-$stamp"
    mkdir -p "$keep"
    if [ "${tables:-0}" -gt 0 ]; then
        echo "pheasant-kb: keeping the current database in backups/pre-restore-$stamp"
        pg_dump --format=custom --no-owner --file="$keep/db.pgdump"
    fi
    if [ -d "$SECRETS" ] && [ -n "$(ls -A "$SECRETS")" ]; then
        (umask 077 && tar -czf "$keep/secrets.tar.gz" -C "$SECRETS" .)
    fi
fi

echo "pheasant-kb: restoring the database"
pg_restore --list "$dump" > "$toc"
grep -vE '(EXTENSION (- )?timescaledb(_toolkit)?( |$))|( (_timescaledb_[a-z_]+|timescaledb_[a-z_]+|toolkit_experimental) )' \
    "$toc" > "$toc.keep" || true
skipped="$(( $(grep -c . "$toc") - $(grep -c . "$toc.keep") ))"
if [ "$skipped" -gt 0 ]; then
    echo "pheasant-kb: leaving out $skipped TimescaleDB extension entries (not pheasant data)"
fi
# A partition's own key cannot be dropped apart from its parent, which is what
# pg_restore --clean does, so the tables go first. One transaction, committed
# only when pg_restore wrote its whole script: anything less leaves the
# database as it was.
clear_tables="DO \$\$ DECLARE held record; BEGIN
FOR held IN SELECT format('%I.%I', n.nspname, c.relname) AS name, c.relkind AS kind FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE c.relkind IN ('r','p','v','m') AND NOT c.relispartition
    AND n.nspname NOT IN ('pg_catalog','information_schema','pg_toast')
    AND n.nspname NOT LIKE 'pg_temp%' AND n.nspname NOT LIKE '%timescaledb%'
    AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
      AND d.objid = c.oid AND d.deptype = 'e')
  ORDER BY c.relkind IN ('v','m') DESC
LOOP
  EXECUTE format('DROP %s IF EXISTS %s CASCADE',
    CASE held.kind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW' ELSE 'TABLE' END,
    held.name);
END LOOP; END \$\$;"
{
    echo "BEGIN; SET LOCAL client_min_messages = warning;"
    printf '%s\n' "$clear_tables"
    pg_restore --clean --if-exists --no-owner --use-list="$toc.keep" --file=- "$dump" &&
        echo "COMMIT;"
} | psql --quiet --no-psqlrc --set=ON_ERROR_STOP=1 --output=/dev/null \
    --dbname="${PGDATABASE:-pheasant}"
psql --quiet --command "ANALYZE" >/dev/null

if [ -n "$populated" ]; then
    for dir in "$STATE" "$MEMORY"; do
        if has_entries "$dir"; then
            aside="$dir/.replaced-$stamp"
            echo "pheasant-kb: moving the current contents of $dir to $aside"
            mkdir "$aside"
            find "$dir" -mindepth 1 -maxdepth 1 ! -name '.replaced-*' -exec mv -t "$aside" -- {} +
        fi
    done
fi

unpack() {
    if [ -f "$source_dir/$1.tar.gz$sealed" ]; then
        echo "pheasant-kb: restoring $2"
        mkdir -p "$2"
        opened "$1.tar.gz" | tar -xz -C "$2"
    fi
}
unpack state "$STATE"
unpack memory "$MEMORY"
if [ -f "$source_dir/secrets.tar.gz$sealed" ]; then
    (umask 077 && unpack secrets "$SECRETS")
    if [ -f "$SECRETS/worker-token" ]; then
        mkdir -p "$WORKER_SECRET"
        cp "$SECRETS/worker-token" "$WORKER_SECRET/worker-token"
    fi
fi

if [ "$(id -u)" = 0 ]; then
    chown -R "$OWNER" "$STATE" "$MEMORY"
    for dir in "$SECRETS" "$WORKER_SECRET"; do
        [ -d "$dir" ] && chown -R "$OWNER" "$dir"
    done
fi
for dir in "$SECRETS" "$WORKER_SECRET"; do
    if [ -d "$dir" ] && [ -n "$(ls -A "$dir")" ]; then
        chmod 0700 "$dir"
        chmod 0400 "$dir"/*
    fi
done
if [ -n "${keep:-}" ]; then
    owner="$(stat -c %u:%g "$BACKUPS")"
    chown -R "$owner" "$keep" 2>/dev/null || true
fi

differs=""
for table in artifacts chunks graph_nodes graph_edges sources; do
    expected="$(sed -n "s/^rows_$table=//p" "$source_dir/backup.txt" 2>/dev/null || true)"
    [ -n "$expected" ] || continue
    found="$(psql --tuples-only --no-align --command "SELECT count(*) FROM $table" 2>/dev/null || true)"
    echo "pheasant-kb: $table: $found of $expected rows"
    [ "$found" = "$expected" ] || differs="$differs $table"
done
if [ -n "$differs" ]; then
    echo "pheasant-kb: WARNING: these tables do not hold what the backup counted:$differs" >&2
fi
image="$(sed -n 's/^pheasant_image=//p' "$source_dir/backup.txt" 2>/dev/null || true)"
[ -n "$image" ] && echo "pheasant-kb: made with $image"
if [ -f "$source_dir/config.yaml$sealed" ]; then
    echo "pheasant-kb: the configuration it ran with is config.yaml$sealed in the backup folder"
fi
echo "pheasant-kb: restored in $(($(date +%s) - started)) seconds"
echo "pheasant-kb: restored $name. Start the stack: docker compose up -d"
echo "pheasant-kb: a token set in .env replaces the restored one on start."
