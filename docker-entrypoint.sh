#!/bin/sh
set -eu

CONFIG_PATH="${PHEASANT_CONFIG:-/config/pheasant.yaml}"

WASM_ANSWERS='{"search.wasm_relationship_search": true, "graph.wasm_cross_source_resolution": true}'

ensure_config() {
    [ -f "$CONFIG_PATH" ] && return 0
    mkdir -p "$(dirname "$CONFIG_PATH")" 2>/dev/null || return 1
    echo "pheasant: no config at $CONFIG_PATH — generating one." >&2

    answers_file=""
    if python -c "import wasmtime" >/dev/null 2>&1; then
        answers_file="${TMPDIR:-/tmp}/pheasant-wasm-answers.json"
        if printf '%s' "$WASM_ANSWERS" > "$answers_file" 2>/dev/null; then
            echo "pheasant: wasmtime present — enabling WASM acceleration." >&2
        else
            answers_file=""
        fi
    else
        echo "pheasant: wasmtime not installed — WASM acceleration stays off." >&2
    fi

    if [ -n "$answers_file" ]; then
        if PHEASANT_DEFAULTS="${PHEASANT_DEFAULTS:-standalone}" \
                python -m pheasant setup --accept-defaults --output "$CONFIG_PATH" \
                --answers "$answers_file" >/dev/null; then
            rm -f "$answers_file"
            return 0
        fi
        rm -f "$answers_file"
        return 1
    fi
    PHEASANT_DEFAULTS="${PHEASANT_DEFAULTS:-standalone}" \
        python -m pheasant setup --accept-defaults --output "$CONFIG_PATH" >/dev/null
}

cpu_quota_threads() {
    root="${PHEASANT_CGROUP_ROOT:-/sys/fs/cgroup}"
    quota=""
    period=""
    if [ -r "$root/cpu.max" ]; then
        read -r quota period < "$root/cpu.max" || true
    elif [ -r "$root/cpu/cpu.cfs_quota_us" ] && [ -r "$root/cpu/cpu.cfs_period_us" ]; then
        quota=$(cat "$root/cpu/cpu.cfs_quota_us")
        period=$(cat "$root/cpu/cpu.cfs_period_us")
    fi
    case "$quota" in ""|max|-*) return 1 ;; esac
    [ "${period:-0}" -gt 0 ] 2>/dev/null || return 1
    threads=$(( (quota + period - 1) / period ))
    cores=$(nproc 2>/dev/null || echo "$threads")
    [ "$threads" -gt "$cores" ] && threads=$cores
    [ "$threads" -lt 1 ] && threads=1
    echo "$threads"
}

load_file_secrets() {
    for secret_name in $(env | sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)_FILE=.*$/\1/p'); do
        eval "secret_current=\${$secret_name:-}"
        [ -n "$secret_current" ] && continue
        eval "secret_path=\${${secret_name}_FILE}"
        if [ -r "$secret_path" ]; then
            secret_value=$(cat "$secret_path")
            export "$secret_name=$secret_value"
        else
            echo "pheasant: ${secret_name}_FILE names $secret_path, which is not readable; $secret_name stays unset." >&2
        fi
    done
    unset secret_name secret_current secret_path secret_value
}

load_file_secrets

if blas_threads=$(cpu_quota_threads); then
    : "${OPENBLAS_NUM_THREADS:=$blas_threads}" "${OMP_NUM_THREADS:=$blas_threads}"
    : "${MKL_NUM_THREADS:=$blas_threads}" "${LANCE_CPU_THREADS:=$blas_threads}"
    export OPENBLAS_NUM_THREADS OMP_NUM_THREADS MKL_NUM_THREADS LANCE_CPU_THREADS
fi

ensure_config || true

case "${1:-serve}" in
    serve)
        shift
        if [ ! -f "$CONFIG_PATH" ]; then
            echo "pheasant: no config at $CONFIG_PATH and its directory is not writable." >&2
            echo "pheasant: mount a config there, or set PHEASANT_CONFIG." >&2
            exit 1
        fi
        exec python -m pheasant serve --config "$CONFIG_PATH" "$@"
        ;;
    setup|sync|start|mcp|scan|doctor|validate|config|repair|worker|queue|shard|eval|tune|\
    readiness|export|client-config|compose-env)
        exec python -m pheasant "$@"
        ;;
    *)
        exec "$@"
        ;;
esac
