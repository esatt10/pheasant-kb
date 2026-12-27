# Install, upgrade and roll back without internet

A bundle is one folder: the three images, the Compose files, a list of
checksums and a signature. `install.sh` checks all of it with `openssl` and
`sha256sum` before it changes anything.

It installs the [self-hosted profile](self-hosted.md), so the two model servers
are still yours to provide on the stack's network.

## Make a bundle

On a machine that can reach the images:

```bash
python scripts/offline_bundle.py keygen signer.pem signer.pub     # once
docker pull ghcr.io/esatt10/pheasant:VERSION
python scripts/offline_bundle.py build ./pheasant-VERSION \
  --image ghcr.io/esatt10/pheasant:VERSION \
  --postgres-image ghcr.io/esatt10/pheasant-postgres:TAG \
  --version VERSION --key signer.pem
```

Keep `signer.pem` off the target host. Send `signer.pub` separately from the
bundle: a key that travels with the files proves nothing, and `install.sh`
refuses one it finds inside.

Published images carry a build record, a list of contents and a GitHub
attestation. Check them before packing:

```bash
gh attestation verify oci://ghcr.io/esatt10/pheasant:VERSION --repo esatt10/pheasant-kb
```

## Install

```bash
bash install.sh --key /path/to/signer.pub --to /srv/pheasant
```

A changed, missing or added file stops it, and nothing is installed.

## Upgrade

Back up first ([Operate](operate.md)), then run the newer bundle's `install.sh`
with the same `--to`. Your `.env`, `backups` and volumes stay. The replaced
files are kept in `.previous-VERSION`.

## Roll back

Run the earlier bundle's `install.sh` again. The earlier release runs on the
upgraded database. To undo the data too, restore the backup.

## What was tested

`scripts/offline_drill.py` does all of the above with every container on a
network that has no route out. The last run is
[`benchmarks/scale/offline-drill.json`](../../benchmarks/scale/offline-drill.json).
It ran on one machine, with a stand-in model server. A second machine, a real
local model and a release other than the ones named in that file are untested.
