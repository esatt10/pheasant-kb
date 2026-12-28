# Knowledge gaps

The knowledge gaps queue collects the questions people keep asking that the
knowledge base does not answer, groups them, counts how often they come up,
and says what most likely went wrong. It is the same queue on all three
surfaces: the web UI's **Knowledge gaps** page (More → Workspace), the HTTP
routes under `/gaps`, and the MCP tools `list_gaps`, `describe_gap`,
`update_gap`, `recheck_gap` and `mark_unanswered`. One implementation
(`services/gaps.py`) serves all three.

## Turning it on

It reads the interaction ledger, so both must be on:

```yaml
observability:
  interactions:
    enabled: true
memory:
  gaps:
    enabled: true
```

pheasant-kb (the default table) turns both on. The standalone table leaves
them off, and the queue then says so (`enabled: false` with the reason)
rather than looking empty. Nothing in it calls a model.

| Setting | Default | What it does |
|---|---|---|
| `memory.gaps.window_days` | 14 | How far back demand is counted. |
| `memory.gaps.similarity` | 0.5 | Word overlap (Jaccard) at which two questions are one gap. |
| `memory.gaps.scan_interval_seconds` | 300 | How often the scheduler's beat reads new ledger rows. |
| `memory.gaps.max_rows_per_pass` | 2000 | Ledger rows read per pass; the rest wait for the next. |
| `memory.gaps.max_causes_per_pass` | 50 | Gaps whose cause is worked out per pass. |
| `memory.gaps.recheck_cap` | 50 | Open gaps a sync re-asks at most. |
| `memory.gaps.close_coverage` | 0.6 | Share of a question's words a document must cover to close its gap. |

## What makes a gap

Three signals, each a fact rather than a score:

- **Found nothing**: a search or a question that returned no results.
- **Answer cited nothing**: an answer whose route was a search and that cited
  no passage. Inventory answers (questions about the knowledge base itself)
  are not counted.
- **Marked not answered**: a person pressed **Mark unanswered** under an answer,
  or an agent called `mark_unanswered`. This one joins its gap at once rather
  than waiting for the next scan.

A gap is rows in `knowledge_gaps`, never an indexed record, so a gap is never
returned by a search.

## Why it was not answered

Each gap gets one likely cause, checked in this order:

| Cause | What it means | What fixes it |
|---|---|---|
| `not_visible` | A document covers it, but the people asking could not read it. Shown only to an operator admin; anyone else sees `missing`, so a gap never reveals that a document exists. | Change who may read it. |
| `unreadable` | The covering file is in a source but could not be read. | Fix or replace the file. |
| `vocabulary` | A document answers it in other words; formation has proposed an alias. | Accept the alias. |
| `weak_answer` | Search found a document, but the answer drawn from it did not answer. | Improve the document. |
| `missing` | Nothing covers it. | Add a source, or write a record. |

## Working a gap

`update_gap` (or the page's buttons) records who did what on the gap's
history: `assign`, `add_source` (through the same operation as the Add box),
`write_record` (an `org` record tagged `knowledge-gap`), `accept_alias`,
`fix_applied`, `reject` (with a reason) and `reopen`. These need
`artifacts.manage`; reading the queue and marking an answer need only
`knowledge.use`.

**No action closes a gap.** A gap closes only when asking its question again
finds a document that the original asks did not reach: a document the weak
answers already cited does not count. After every sync that changed
something, the open gaps are asked again (up to `recheck_cap`)
(`sync/post_sync.py`, a general after-sync hook that other features can join;
`artifacts.gap_recheck.after_changes` takes the same decision from a list of
finished syncs read from `sync_events`, for a cursor that runs where answers
are made), and **Ask again** (`recheck_gap`) does it on demand. A closed gap reopens when
the question is asked and fails again; a gap marked won't fix reopens when
twice as many people ask it as when it was rejected.

## Undo a mark

Under **Knowledge gaps**, *Marked unanswered* lists every mark. **Undo** takes one back. See
[Corrections](corrections.md#mark-an-answer-unanswered).
