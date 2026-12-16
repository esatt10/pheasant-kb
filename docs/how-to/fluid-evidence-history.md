# Private evidence history pilot

The private composition pilot can retain indexed passages for historical read,
extractive replay, and comparison. This is opt-in and independent of the
existing current-cut receipt. No source is contacted during a history read.

Set `PHEASANT_FLUID_HISTORY_SOURCES` on the serving process to a comma-separated
list of exact registered source IDs whose indexed passages may be retained.
Pooled sources use their qualified IDs (for example `team-kb~docs`). An empty
list, `*`, an unknown or disabled source, or unavailable policy denies
retention. Every source in a result must be explicitly listed. The effective
knowledge-base content guard must be enabled and available; documents marked as
masked, or passages that the current guard would mask, hold, or block, are not
retained. Current knowledge-base access, document ACLs, and path permissions
are checked again at every read. Removing a source from the allowlist denies
future reads and retention immediately.

A retained snapshot holds at most 1 MiB of indexed passage text per run and
expires after at most 24 hours. A task snapshot expires no later than its task;
ending a task or changing its generation deletes that generation's snapshots
and receipts. Expired snapshots are inaccessible immediately and are purged on
history activity, startup cleanup, and the existing scheduler upkeep beat.
Run the region scheduler for automatic cleanup while idle: when no scheduler is
running, physical deletion waits for the next cleanup invocation. Metadata-only
current-cut receipts follow their existing lifecycle.

Earlier receipts, oversized results, and runs without explicit source-policy
permission have no retained history. Replay reconstructs retained excerpts; it
does not recreate a historical index, run a model, fetch the source, or make
outbound calls. A changed current document version can be compared only while
its same document and paths remain currently authorized. This is a private,
subject-bound pilot, not a compliance archive.

An independent, default-off `PHEASANT_FLUID_VECTOR=1` pilot adds an exact
vector arm to composition search only when the configured embedder is the
built-in offline stub and the vector store is local. It selects authorized
chunk IDs and document digests before scoring, caps the scan at 10,000 chunks,
and uses the region's existing reciprocal-rank fusion controls. If those
conditions are not met, it reports lexical-only coverage and the reason; it
never calls an external embedding provider or remote vector store. Results
and receipts record which arm retrieved each passage. Graph search is not part
of this pilot, so coverage remains reduced.
