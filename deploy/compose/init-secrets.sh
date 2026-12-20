#!/bin/sh
set -eu

SECRETS_DIR="${SECRETS_DIR:-/secrets}"
WORKER_SECRET_DIR="${WORKER_SECRET_DIR:-/worker-secret}"
OWNER="${SECRETS_OWNER:-10001:10001}"

umask 077
mkdir -p "$SECRETS_DIR" "$WORKER_SECRET_DIR"

random_token() {
    if command -v python >/dev/null 2>&1; then
        python -c 'import secrets; print(secrets.token_hex(32))'
    else
        od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
    fi
}

write_secret() {
    printf '%s\n' "$2" > "$1.tmp"
    mv "$1.tmp" "$1"
}

for pair in \
    api-token:PHEASANT_API_TOKEN \
    graph-token:PHEASANT_GRAPH_SERVICE_TOKEN \
    worker-token:PHEASANT_INDEX_WORKER_TOKEN \
    ingestion-token:PHEASANT_INGESTION_SERVICE_TOKEN \
    credential-key:PHEASANT_CREDENTIAL_KEY
do
    file="$SECRETS_DIR/${pair%%:*}"
    name="${pair#*:}"
    eval "given=\${$name:-}"
    if [ -n "$given" ]; then
        write_secret "$file" "$given"
        echo "pheasant-kb: $name taken from the environment."
    elif [ -s "$file" ]; then
        echo "pheasant-kb: $name kept from an earlier boot."
    else
        write_secret "$file" "$(random_token)"
        echo "pheasant-kb: $name generated."
    fi
done

write_secret "$WORKER_SECRET_DIR/worker-token" "$(cat "$SECRETS_DIR/worker-token")"

RENDERER_DIRS=""
if [ -n "${GTM_RENDERER_SECRET_DIR:-}" ]; then
    mkdir -p "$GTM_RENDERER_SECRET_DIR"
    file="$SECRETS_DIR/gtm-renderer-token"
    if [ -n "${PHEASANT_GTM_RENDERER_TOKEN:-}" ]; then
        write_secret "$file" "$PHEASANT_GTM_RENDERER_TOKEN"
        echo "pheasant-kb: PHEASANT_GTM_RENDERER_TOKEN taken from the environment."
    elif [ -s "$file" ]; then
        echo "pheasant-kb: PHEASANT_GTM_RENDERER_TOKEN kept from an earlier boot."
    else
        write_secret "$file" "$(random_token)"
        echo "pheasant-kb: PHEASANT_GTM_RENDERER_TOKEN generated."
    fi
    write_secret "$GTM_RENDERER_SECRET_DIR/token" "$(cat "$file")"
    RENDERER_DIRS="$GTM_RENDERER_SECRET_DIR"
fi

if [ "$(id -u)" = 0 ]; then
    chown -R "$OWNER" "$SECRETS_DIR" "$WORKER_SECRET_DIR" $RENDERER_DIRS
fi
chmod 0700 "$SECRETS_DIR" "$WORKER_SECRET_DIR" $RENDERER_DIRS
chmod 0400 "$SECRETS_DIR"/* "$WORKER_SECRET_DIR"/*
if [ -n "$RENDERER_DIRS" ]; then
    chmod 0400 "$GTM_RENDERER_SECRET_DIR"/*
fi
