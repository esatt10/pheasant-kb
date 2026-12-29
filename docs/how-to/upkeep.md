# Upkeep

Pheasant tidies up after itself, repairs what it can, and says when it needs a
person. One caretaker runs per installation, on the process that runs the
schedule, in the order measure, decide, do, prove, record. It gives way to
syncs and questions.

Look at it in **Admin → System → Health** (the badge in the top bar opens it),
`GET /region/status`, MCP `get_region_status`, or `pheasant doctor`.

## What leaves, and how

| What | When | How |
|---|---|---|
| Older graph history copies | past the newest, 3 daily and 2 weekly | by itself |
| Unfinished temporary files | a day after the work stopped | by itself |
| Sync events | after 14 days, once counted per day in `sync_event_days` | by itself |
| Finished link repairs | after 7 days | by itself |
| Copies of removed repositories | unused at two checks a day apart | held 14 days |
| Images and pages no document uses | the same | held 14 days |
| Notes that consolidation archived | the same | held 14 days |
| Pack files nothing refers to | the same | held 14 days |

A held item is moved aside inside its own folder (`.pheasant-held/`), so
restoring it is a rename. If something refers to it again it goes back by
itself. If a file was written since it was first seen, it is not held.

**Only a person removes** documents, sources, knowledge bases, notes, agent
memory, saved work and drafts. **Nothing removes** audit entries, usage records
or answer feedback, not even a full disk. Every table and folder names its
owner and rule in `pheasant.upkeep.registry`; a test fails when one is missing.

An installation that already holds documents starts with a preview week: nothing
is removed or held by itself for `upkeep.preview_days` (7). A person can preview
a tidy and start it at any time.

## When the machine runs short

Disk levels, each lifting 5 points lower than it starts:

| Level | What happens |
|---|---|
| 80%, or under 14 days left at the current pace | tidies now |
| 90% | large loads, exports and history copies wait |
| 95%, or under 5 GB free | new content is refused with `507 DISK_FULL`; asking and deleting still work |

When memory is short Pheasant eases off in steps: fewer sources at a time,
smaller batches, vectors read from disk, and a fresh indexer process between
sources. A slow health check counts as memory pressure.

`pheasant compose-env` writes memory limits that add up to at most 90% of
Docker's memory, and says when the machine is too small. It reads the size from
Docker; `--memory-gb` sets it by hand. The split is a starting point, so watch
Health under your own load after you change it. `pheasant doctor --host` also
checks Docker's disk file and leftover images. It prints commands and changes
nothing.

## Repairs

- A request marked as claimed with nothing running for 10 minutes is asked
  again, or closed when a newer sync covered it.
- A service that fails three of its own health checks in a row ends its process
  so Docker starts it again, at most three times an hour
  (`upkeep.restart_when_stuck`, on in pheasant-kb). A database that is down does
  not count.
- Syncs wait while the database does not answer, and resume with fewer sources.
  Recovery is recorded once reads and a test write have worked for 5 minutes.
- Once a day, passages, search rows, vectors and links are compared per source.
  Only a source that differs is synced again, with `repair`.

After three tries in a day a repair becomes one item under **Needs attention**.

## Preview, apply, restore

`POST /region/upkeep/run` returns a preview and changes nothing. Send its `id`
back as `preview_id` with `apply: true` to run exactly that list; if the list
changed, you get a new preview instead. Agents can preview, list and restore
with MCP `region_upkeep`. Only a person can apply a run or remove a held item
early.

## Settings

The `upkeep` section of the config. `upkeep.enabled: false` stops measuring,
holding, clearing and repairing; the time limits that existed before Upkeep
still run. `storage.max_state_size_gb` still caps the graph history in bytes
when it is set above 0.

An extension declares its own tables, rules and tasks with
`Extension(upkeep=ExtensionUpkeep(...))`. A rule that fails is skipped and
reported.
