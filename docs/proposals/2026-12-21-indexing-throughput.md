# Indexing throughput on the hosted region

**Recommendation:** ship the fixes below, measure for a day, then give the
Postgres container 2 CPU / 4 GiB with `shared_buffers` at 1 GiB. Do not add lanes, workers or
indexer CPU first: the indexer has 3 CPU and uses about 7% of it, so it is
waiting for Postgres and NATS.

Each number is marked **P** (measured on production, 2026-12-21), **L**
(measured locally) or **E** (estimate). Local: 12 sources, 3,000 files, about
16,000 graph nodes, PostgreSQL 17 with row security on and the default 128 MB
`shared_buffers`. The machine was shared with other work, so local times are
noisy. Statement and row counts are the evidence, not the milliseconds.

## Where the time goes

| Resource | Production | What was using it |
|---|---|---|
| NATS, 0.25 CPU | 101% **P** | An idle indexer asking "is there work?" in a loop |
| Postgres, 1 CPU / 2 GB on NFS | 102% CPU, 99% memory **P** | Polls that cost statements per source; whole-corpus reads after a writer restart |
| Indexer, 3 CPU | ~7% **P** | Waiting for the two above |

**NATS.** A claim answers at once from the stream's counts, and the lane
scheduler retried an empty claim with no pause. The local compose stack, built
before this change, had served 13.3 million broker requests in 5.5 hours, about
670 a second, with nothing queued (**L**). The number of partition consumers
was not the cost.

**Postgres, from the API.** `/sources`, `/overview`, `/ingest/monitor`,
`/sync/pipelines` and `/documents/tree` scored each source with its own
statements. `/sources` and `/overview` also read every source's whole
checkpoint, which is megabytes for a large web collection. An open Activity
stream ran its queries twice a second per tab and opened a new broker
connection each time.

**Postgres, from the indexer.** A warm one-document sync is cheap in graph
work. Three reads grew with the corpus: every sync listed all of a source's
node ids twice, every sync with vectors listed all its chunk ids, and the first
change after a writer restart re-read every resolved link.

`/auth/me`, `/models`, `/region/status`, `/connections`, `/watches` and `/gaps`
need 1 to 8 statements each (**L**). Their long p95 on production is time
spent queueing behind the work above, so they had nothing of their own to fix.
The same holds for `/graph/slice`: 4 to 7 statements, bounded by the walk's limit.

## What was fixed

| Measure (all **L**) | Before | After |
|---|---|---|
| Broker messages from an idle indexer, 3 s | 469 | at most 6, held by a test |
| `/sources`, statements (12 sources) | 65 | 9 |
| `/overview` | 70 | 12 |
| `/ingest/monitor` | 117 to 155 | 26 to 31 |
| `/documents/tree`, rows returned | 3,036 | about 40 |
| `/sync/pipelines`, warm | 271 | 60 |
| No-change sync, rows returned | 2,722 | 28 |
| One-document sync, warm writer, rows | 2,820 | 126 |
| One-document sync, fresh writer, rows | 51,084 | 30,546 |

- The indexer wakes on a publish and otherwise looks every two seconds, which
  catches delayed retries. Ownership, epochs, lanes and failover are unchanged.
- A source is fully checked against the node index once per writer process.
  After that two counts are compared, and a difference runs the full check.
- `/graph/diagnostics` runs once at a time per view. When it takes over a
  second, the last answer serves for up to 20 times its cost, at most five
  minutes, labelled with its own generation.
- The Activity stream never connects to the broker, and polls every two seconds
  when nothing is active.

## What remains

- The first change after a writer restart still reads the reference catalog:
  23,856 edges and 5,328 nodes locally. Any failed sync restarts the
  writer. Keeping the catalog in a table would remove this.
- A sync has a floor of about 35 statements, and each committed document costs
  12 to 27 more. On a saturated server every one of them queues.
- `/sync/pipelines` still runs four statements per source.
- "Checkpointing" on production includes embedding: the phase is only
  closed by the next progress report. Its 87 s p95 is not all Postgres.
- Row security triggers look up the default workspace for each inserted row.

## Options for the hosted region

None of these has been tried. All effects are **E**.

| Option | Expected effect | Cost and risk |
|---|---|---|
| **A. Postgres 2 CPU / 4 GiB, `shared_buffers` 1 GiB, `effective_cache_size` 3 GiB** | Removes the CPU ceiling; keeps the search and graph pages in memory, so NFS is read less | One container setting and one restart. Roughly double that container's cost |
| B. Postgres on a VM with a managed disk | Best cold reads; ends NFS latency | A machine to patch and back up, and a data move |
| C. Azure Database for PostgreSQL | Managed backups and disks | It must offer `pg_textsearch`, which I did not verify. Without it, search falls back to `tsvector`: 330.7 ms against 4.7 ms at 102k chunks (CLAUDE.md) |
| D. NATS 0.5 CPU | Headroom only | Cheap, but the loop that filled it is gone; decide after measuring |
| E. More lanes or indexer CPU | None while Postgres is full; more lanes add load | Avoid for now |

A container's own local disk is not an option: it does not survive a
restart.

**Choose A**, after a day on the fixed release. Raising memory without
`shared_buffers` helps less, because Postgres keeps its 128 MB default.

Check afterwards: NATS CPU under 10%, Postgres CPU under 60% while idle, sync
enriching p95 under 20 s, `/sources` p95 under 1 s. If Postgres CPU falls but
enriching stays slow, the disk is the limit, and option B is next.
