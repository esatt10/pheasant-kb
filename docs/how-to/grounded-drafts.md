# Write grounded drafts

A **draft** is a document pheasant writes with you from your knowledge base. It
starts from what the reader should be able to do, shows an outline before it
writes, and marks every sentence with what stands behind it. Six files come out
of one record: Markdown, PDF, Word, HTML, PowerPoint and JSON.

It works the same from the web UI, the HTTP API and MCP.

## Start one

| Where | How |
|---|---|
| Ask box, or any chat surface | `@draft a decision memo on moving the nightly restart, for the platform leads`. `@write` is the same key. |
| Ask box, after an answer | `@draft` alone opens the last answer as a draft. With nothing asked yet it lists your recent drafts. |
| Web UI | **Open as draft** under a long answer. **Open draft** on a draft in Artifacts. |
| GTM company page | **Write as draft**: an account briefing from that company's own research and nothing else. |
| HTTP | `POST /drafts` with `request`, `outline`, `text` or `answer_id`. |
| MCP | `create_draft`, or `ask_knowledge_base` with a question that starts with `@draft`. |

A draft keeps to the sources, folder and exclusions you had chosen when you
started it.

## Shape it

pheasant reads the request and picks one of eight intents. Each has its own
sections and its own "ready when" tests, in `src/pheasant/drafts/forms.json`.

| The reader should | You get |
|---|---|
| Choose between options | Decision memo |
| Agree to something | Proposal |
| Get up to speed | Briefing |
| Do a task | How-to or runbook |
| Understand how or why | Explainer |
| Look something up | Reference |
| Weigh the evidence | Research report |
| See what was decided and why | Decision record |

It asks at most three questions, only about what the request leaves open: what
the reader should do with it, who they are, and how far it should reach. Every
question takes your own words, and **You choose** is always an answer. What you
skip is kept as an assumption, marked as one, and can be changed under
**Reshape**.

The outline shows each section's job and how many passages it has. Rename, move,
add or remove sections, then press **Write draft**. Nothing is written before.

## Choose how much pheasant may add

One more setting comes with every new draft: where your sources are silent, how
much may be added?

| Level | What may be added | At most |
|---|---|---|
| Strict | Nothing. A section with no support says what is missing. | 0% of sentences |
| Minimal (the default) | A definition, a link between two points, a familiar example. Never a recommendation, decision or step. | 10% |
| Moderate | Likely risks, options and implications that follow from a stated fact. | 35% |
| Creative | New angles, scenarios and bolder options, inside the outline you approved. | 60% |

An added sentence is marked **Added, not cited** in the pane, in all six files
and in slide notes. It may not hold a quote, a source, a person, a date or a
measurement that no passage holds, and one that contradicts a passage is
rewritten once and then left out. Search and Ask never use one as evidence.

Going stricter first lists what would be removed. Going freer proposes additions
for thin sections only. Sentences you edited are never changed.

## Read what backs a sentence

| Underline | Means |
|---|---|
| Solid | Backed by the passage it cites |
| Dashed | Partly backed |
| Wavy | Cited, but the passage does not say it |
| Double | The source changed since the check |
| Dotted | Added and not cited, or not checked yet |
| None | Your own view, with no citation |

Choose a sentence to see its passage with the matched words marked, and to open
the document there. From the same place you can trim it to its source, find
support, keep it as yours, edit it or remove it. **Undo** takes back any of
these. Editing a sentence checks only that sentence.

A draft stays open across a page refresh, on a phone too, and **Open draft** in
Artifacts brings it back. If it was changed somewhere else while you had it open,
your edit is still saved as long as nobody touched the same section or sentence.
If somebody did, nothing is saved and pheasant asks before replacing their text.

The numbers in the pane are the draft's own source numbers, which stay put while
you edit. Exported files number the sources they cite from 1, in reading order.

When a cited document changes in a sync, only the sentences that cite it are
checked again, and Activity says so.

## Save and export

**Save version** keeps all six files from one revision with the artifact. Only
the artifact's `README.md` is indexed: it holds the sentences that are backed or
your own, and leaves out added and unbacked ones, so a search finds a draft once
and never cites something pheasant made up. Until you save, a draft is not
searchable.

**Export** builds any of the six, or a zip of them, from the record and without a
model. A passage the person exporting may not read is withheld in every format.
Each file names its draft and revision.

PDF export needs the Pango library, which the Docker image installs. Without it,
that one format reports why and the other five still build.

## From an agent

```
create_draft(request="a runbook for the nightly restart, for the on-call rota")
  → questions, assumptions, outline; ask the person, then
create_draft(draft_id=…, answers={"scope": "The restart only", "latitude": "minimal"})
write_draft_section(draft_id=…, wait=true)
check_draft(draft_id=…)           → needs_work, missed rules, conflicts
fix_sentence(draft_id=…, action="trim", sentence_id=…)
export_draft(draft_id=…, format="pdf")
```

`check_draft` returns only what needs work, so an agent can fix and check until
nothing is left. A sentence an agent writes without a citation is marked as
added and has to fit the draft's level; `written_by="person"` is for the person's
own words.

## The record

`GET /drafts/schema` is the JSON Schema of an exported `draft.json`
(`pheasant.draft/1`). The other five files can be rebuilt from it with no model
call.
