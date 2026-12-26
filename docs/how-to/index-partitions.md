# Index partitions, write receipts and the ingest monitor

How a region decides which indexer applies which sync, how a write becomes
searchable and how you can tell, and what to do with a page that would not
read.

## Partitions

Every index task belongs to one of **256 partitions**. A task's partition is
a hash of its knowledge base and source (FNV-1a, the function NATS's own
`partition()` transform uses), so one source's tasks land in one partition
and are applied in order. Partitions 0-239 take sources. 240-255 are
reserved for document-scoped work of a very large source. Nothing publishes
such work yet; the range is held so adding it later moves no existing source.

Each partition has its own JetStream consumer (`<durable>-pNNN`, filtered to
`<subject>.p.NNN`). Tasks published before partitioning are still drained,
by the owner of partition 0.

### Who owns a partition

Every indexer heartbeats a row in `indexer_members` every 5 seconds.
Partitions are spread over the live members by rendezvous hashing, so a
member joining or leaving moves only the partitions it gains or loses. A
member:

- takes a partition when it is free, or when its owner's heartbeat is older
  than 30 seconds, and **bumps the partition's epoch** (`partition_epoch`) as
  it does;
- stops claiming from a partition it should no longer own, lets what it is
  running finish, and releases it;
- releases everything when it stops, so a restart does not wait out a lease.

With one indexer (the default, and what pheasant-kb runs) it owns all 256 and
nothing else changes. Adding indexers spreads the partitions, and a second
indexer is a warm standby for the first's share.

### Fencing

A claim records the partition's epoch. The run commits its manifest, its
graph delta and the source's watermark **in one Postgres transaction that
first checks the epoch is still the one it claimed under**. An indexer that
was paused, partitioned from the network or presumed dead and replaced
cannot commit after its successor took over. Killing an indexer mid-commit
therefore leaves either the whole commit or none of it, and the redelivered
task is applied by the new owner (`tests/test_indexer_failover.py`).

### An idle indexer

With nothing to claim, an indexer waits on a subscription to its own subjects,
so a publish wakes it at once. It also looks every two seconds, which is how a
delayed retry or a partition taken from another indexer is found.

### NATS 2.11

On NATS 2.11 or later each partition consumer is a `pinned_client` priority
group: the broker delivers a partition to one client at a time, and a
standby's pulls wait until the pin is released or its holder goes quiet. A
process that stops, or a `pheasant queue drain` that finishes, unpins what it
touched so the next one need not wait. On NATS 2.10 the pin is skipped and the
epoch fence alone keeps two writers apart. The shipped deployments run
`nats:2.11-alpine`; the test suite runs on 2.10 and 2.11.

## Write receipts: Received, then Searchable now

A write that starts a sync returns a **visibility token**,
`{"source_id", "seq", "token": "<source>:<seq>"}`. Such a write is a
submission, an upload, a quick add, a web collection's pages edited, or a
sync asked for. `seq` comes from one Postgres sequence and is taken after the
files land and before the sync is published. The indexer that claims the sync
reads the sequence at claim time. When that pass commits, the source's
`source_watermark` row moves to that number in the same fenced transaction.

The watermark's `seq` must reach the token's sequence before the reader can
confirm publication. A source watermark alone cannot prove the outcome of an
individual file in a batch.

- **Full rebuilds.** The writer marks a full sync before clearing any rows.
  An earlier receipt returns `visible: false` with `reason: source_rebuilding`
  during the rebuild. After an interruption a new incremental sync restarts
  the rebuild unless a queued retry can resume from a durable checkpoint.
  Searches with a pending `visible_after` token return a retryable
  `PUBLICATION_PENDING` error (HTTP 409). Wait for visibility before retrying.
  Ordinary searches can still see partial results during a full rebuild.

- **Vectors on this replica.** A replica holding a resident vector copy is
  told to load the commit's Lance version at once, and the token is not
  `visible` until it has. A search that carries the token (`visible_after`)
  never answers from an older copy.
- **Links catch up separately.** A sync makes its own documents visible
  first, then owes the cross-source link pass as a `reconcile_outbox` row.
  Until that row is done, the answer's `links.catching_up` is true. Cross-source
  links in the chat's inventory listings get a **catching up** pill, and the
  ingest monitor shows a chip.

On a partitioned indexer with multiple lanes, the owner checks for abandoned
link passes every 15 seconds. A pass must be at least a minute old and the
scheduler idle. The writer checks the partition epoch, source lease, manifest
digest and publication sequence. A repair leaves the connector cursor and
write receipt alone. A changed input or an older record without a digest
waits for the next sync. Ordinary linking still runs in the publishing task.

Ask with `GET /visibility/wait?token=…` or MCP `wait_for_visible` (at most
55 s a call; call again while `timed_out`). For a source sync, `state` is
`received` or `searchable`.

Fleet report saves and removals have an operation-specific receipt. Each
completed source in a batch is acknowledged separately. A later source
failure leaves earlier confirmations intact. A save checks the exact page
digest and indexed chunks before reporting `searchable`. A removal reports
`removed` with `visible: false` once suppression and the reader check pass.
An operation can also be `failed` or `superseded`. A higher source watermark
alone cannot establish the outcome of that operation.

In the web UI every write shows a receipt in the corner: **Received** as soon
as the token comes back, and **Searchable now** only once the region answers
`visible` for that exact token. A job's state never moves the receipt,
because on a fleet a job reads `succeeded` as soon as a task is published.
`tests/test_receipt_browser.py` feeds the UI false answers in a real browser
to hold that.

## Words, meaning and links

A source loads in three stages, reported as `coverage` on each `GET /activity`
item and `GET /ingest/monitor` source:

| Stage | Ready when |
|---|---|
| `words` | its text is committed; a search by words finds it |
| `meaning` | every passage has its embedding (`off` with embeddings off) |
| `links` | its links to other sources are drawn |

Embeddings are owed as a `reconcile_outbox` row and written after the text,
one workspace at a time, so they survive a restart and never hold a sync open.
A missing key or a spend limit pauses `meaning` only. An indexer scaled to
zero continues them when it next wakes.

`waiting_for` names the `reason` (another load, a retry, the spend limit, three
identical failures) and the `source` it waits behind. Search and answers carry
`loading` while a source they searched is unfinished, and
`until=words|meaning|links` on either wait stops at one stage.

A source that fails three times the same way pauses until it is synced by hand
or its settings change. Small first loads run before large ones; a load that
has waited two minutes is no longer overtaken.

## Vector group commit

Background embedding batches commit to LanceDB in groups: up to 2,048 rows,
or after the oldest row has waited 250 ms. Each group is one table version,
not one version per batch. Where an ANN index is configured
(`search.vector_store.ann_index`), writes wait while more than 50,000 rows are
not covered by the index, so a burst cannot leave search on an exact scan
indefinitely. Without an ANN index there is no backpressure.

## The ingest monitor

**Activity → Ingest** (`GET /ingest/monitor`, MCP `get_ingest_monitor`) shows
one row per source:

| Column | What it says |
|---|---|
| Source | The source and its type. |
| Lane | Its partition (`p017`) and the indexer that owns it. |
| Now | What its sync is doing, from Activity. |
| Searchable as of | When its watermark last moved, plus the **links catching up** chip while its cross-source links are owed. |
| Unreadable | What could not be read, with the reason and the fixes that apply. |

The summary line says how many indexers own how many of the 256 partitions
and how many stand by, or "One writer, unpartitioned" when the queue is off.

### Fixing an unreadable item

Each unreadable item offers only the fixes that can help it:

| Fix | Offered for | What it does |
|---|---|---|
| **Retry now** | every item | Marks it due and starts a sync (`recheck_documents`, `when: "now"`). |
| **Retry tonight** | a web page the server refused as busy (429, 503, timeout) | Marks it due at 02:00 UTC; the scheduled sync reads it then, and nothing starts now (`when: "tonight"`). A folder or upload is refused: retry it now. |
| **Use rendered fetch** | a web page that came back as a script shell, when a page renderer is installed | Sets the source's `sync.fetch` to `rendered` and retries now. |
| **Upload as files** | every item | Opens the drop zone, so you can add the file you have instead. |

`recheck_documents` / `POST /sync/pipelines/{name}/documents/recheck` take
`paths` (paths or URLs as the monitor lists them) and `when`.

### Rendered fetch

`sources[].sync.fetch: rendered` (default `direct`) re-reads a page whose
server sent a script shell (an HTML page whose text only exists once its
scripts run) through an extension's page renderer. The GTM extension
provides one when `PHEASANT_GTM_RENDERER_URL` and its token are set: a
separate container runs the page's scripts. The renderer is used only for a
page on the same host as the URL asked for, only for a public address, and
only where robots.txt allows. With no renderer installed, `rendered` behaves
as `direct`.

## Entities

Mentions of one thing under several names (`Microsoft`, `Microsoft Corp.`,
`MSFT`) are joined to one `canonical_entity` node by `refers_to` edges; see
[the graph model](../graph_model.md). Neither ranks nor is searched. An entity
chip in the node inspector opens its card (`GET /entities`, MCP `get_entity`):
its names, the sources that mention it and the documents you may read. An
entity mentioned only in documents you cannot read answers 404
`UNKNOWN_ENTITY`, the same answer as one that does not exist.
