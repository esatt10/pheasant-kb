# What Pheasant has been tested on

This page lists what CI, the shipped stack or a recorded drill has run.
Anything not listed is untested, which is not the same as broken.

Check your own servers:

```bash
python -m pheasant.deployment.compatibility --config pheasant.yaml
```

It prints one line per finding and exits 1 when something Pheasant needs is
missing. `warn` means it is outside this table or slower than it could be.

## Database

| | Tested | Where |
|---|---|---|
| PostgreSQL | 17.11 | every CI job, the shipped stack |
| pg_textsearch | 1.5.1, preloaded | the same |
| `storage.lexical_index: tsvector` (needs no extension) | 17.11 | CI's search tests |
| Driver | pg8000, the pinned version | every CI job |
| A runtime login that cannot change tables | 17.11 | `tests/test_database_roles.py` |

PostgreSQL 16 and older fail the check. 18 has not been run.

### Connection poolers

Measured with PgBouncer 1.24.0 in front of PostgreSQL 17.11, six threads
switching between three companies for ten seconds, one request in ten cancelled
by its deadline (`scripts/qualify_pooler.py`).

| Path | Result |
|---|---|
| Direct | Supported. 2,663 reads, no failure. |
| PgBouncer, `pool_mode=session` | Passed the drill: 2,248 reads, no failure. Needs `ignore_startup_parameters = jit`, and a pool at least as large as every process's `storage.pool_size` together. |
| PgBouncer, `pool_mode=transaction` | **Not supported.** 405 of 1,131 reads ran under a time limit left by another request, and session settings reached other clients. No read returned another company's rows. |

Pheasant keeps session state on a connection: statement time limits, prepared
statements and advisory locks. The check above detects a transaction pooler and
fails.

## Broker

| | Tested | Where |
|---|---|---|
| NATS 2.11 with JetStream | the shipped stack | the broker also pins one consumer per partition |
| NATS 2.10 with JetStream | every CI job | the fence in Postgres alone keeps one writer per partition |

## Model providers

| Address | Tested |
|---|---|
| OpenAI | in use |
| Azure AI Foundry | in use |
| Any OpenAI-compatible server on your network | the wire, against a stand-in server; no particular server or model is certified |

## Hosts

| | Tested |
|---|---|
| Docker Compose on Linux amd64 | CI, Docker Desktop on Windows |
| Azure Container Apps | in use |
| arm64 | the database image is published for it; the application image is not |
| Kubernetes | not offered |
