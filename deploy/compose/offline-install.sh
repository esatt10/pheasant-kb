#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
key=""
target=""
start=true
while [ $# -gt 0 ]; do
    case "$1" in
        --key) key="$2"; shift 2 ;;
        --to) target="$2"; shift 2 ;;
        --no-start) start=false; shift ;;
        *) echo "usage: bash install.sh --key SIGNER.pub --to FOLDER [--no-start]" >&2; exit 2 ;;
    esac
done
if [ -z "$key" ] || [ -z "$target" ]; then
    echo "usage: bash install.sh --key SIGNER.pub --to FOLDER [--no-start]" >&2
    echo "SIGNER.pub must reach you separately from this bundle." >&2
    exit 2
fi
key="$(cd "$(dirname "$key")" && pwd)/$(basename "$key")"

cd "$here"
case "$key" in
    "$here"/*) echo "pheasant: the key is inside the bundle, so it proves nothing" >&2; exit 1 ;;
esac
if ! openssl pkeyutl -verify -pubin -inkey "$key" -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig >/dev/null 2>&1; then
    echo "pheasant: this bundle was not signed by the holder of $key; nothing was installed" >&2
    exit 1
fi
if ! sha256sum --check --strict --quiet SHA256SUMS; then
    echo "pheasant: files differ from the signed list; nothing was installed" >&2
    exit 1
fi
extra="$(comm -13 <(sed 's/^[0-9a-f]* [ *]//' SHA256SUMS | sort) \
    <(find . -type f ! -name SHA256SUMS ! -name SHA256SUMS.sig | sed 's|^\./||' | sort))"
if [ -n "$extra" ]; then
    echo "pheasant: files the signer did not list; nothing was installed:" >&2
    echo "$extra" >&2
    exit 1
fi
echo "pheasant: signature and every checksum match ($(cat VERSION))"

docker load --quiet --input images.tar
mkdir -p "$target"
if [ -f "$target/VERSION" ]; then
    kept="$target/.previous-$(tr -cd 'A-Za-z0-9._-' < "$target/VERSION")"
    rm -rf "$kept"
    mkdir -p "$kept"
    for name in compose.yaml deploy images.env VERSION; do
        [ ! -e "$target/$name" ] || cp -a "$target/$name" "$kept/"
    done
    echo "pheasant: kept the files of $(cat "$target/VERSION") in $kept"
fi
rm -rf "$target/deploy"
cp -a stack/. "$target/"
cp images.env VERSION "$target/"
[ -f "$target/.env" ] || : > "$target/.env"
echo "pheasant: installed $(cat VERSION) into $target"

if $start; then
    cd "$target"
    docker compose --env-file .env --env-file images.env \
        -f compose.yaml -f deploy/compose/docker-compose.self-hosted.yml \
        up -d --no-build --pull never
fi
