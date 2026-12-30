<p align="center">
  <img src="ui/public/pheasant.png" alt="" width="280">
</p>

<h1 align="center">pheasant</h1>

<p align="center">
  <em>"Intelligence isn't what you know, it's understanding what you don't know."</em>
</p>

<p align="center">
  <em>A knowledge harness for you and your agents: your sources, indexed into one searchable, cited and interactive knowledge base.</em>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#a-tour">Tour</a> ·
  <a href="#whats-in-the-box">What's in the box</a> ·
  <a href="#deploy">Deploy</a> ·
  <a href="docs/index.md">Docs</a>
</p>

---

## What it is

pheasant is a **knowledge harness**: it connects the things you already have to
the people and agents that need them. Point it at code repositories, folders of
notes and documents, PDFs and Office files, websites, APIs, Google Drive or OneDrive and SharePoint,
and it indexes them into one knowledge
base you can search, ask questions of and map as a graph. Answers cite the
passages they came from. When one is wrong you say so in the chat, and the
correction is kept, dated and used from then on. The same plain words create,
fill, copy and archive knowledge bases.

```
your sources  →  pheasant indexes them  →  ask, correct and share, from anywhere
```

| Ask from | What you get |
|---|---|
| **The web app** at `127.0.0.1:8765` | Ask, correct, browse files and the graph, manage knowledge bases; works on a phone |
| **MCP**, at `/mcp` or over stdio | Claude Code, Cursor, VS Code and any MCP client search your knowledge base as a tool |
| **The HTTP API** and A2A | The same search and answers, for your own applications and agents |
| **Slack and Microsoft Teams** | The same agent in a channel or direct message, with the `workplace` extension |

All of them run the same index and the same ranking.

## Quick start

pheasant runs as **pheasant-kb**: one command, a small set of containers. You
need Docker with Compose and an OpenAI API key.

```bash
git clone https://github.com/esatt10/pheasant-kb && cd pheasant-kb && echo "OPENAI_API_KEY=sk-..." > .env && docker compose up -d
```

Open <http://127.0.0.1:8765>, then paste the API token into **Connect API**:

```bash
docker compose exec api sh -c 'cat /run/pheasant/secrets/api-token'
```

Drop files onto the UI, or add a repository or web page under **Sources**.
On Windows, the same line in PowerShell is in the
[guide](docs/pheasant-kb/index.md#the-one-line).

### What you just started

| Service | Job |
|---|---|
| `api` | The UI, HTTP API and MCP endpoint on `:8765` |
| `indexer` | The one writer: syncs sources, commits chunks, graph and vectors |
| `worker` ×4 | Parses and chunks files for the indexer |
| `graph` | Answers graph queries for the api |
| `logger` | Records interactions for evaluation and record formation |
| `postgres`, `nats` | State and full-text index; the durable work queues |

Each one scales on its own, from `.env`: more workers for faster ingest, more
indexer memory for a larger corpus, more api memory to hold more vectors.
[Scale up or down](docs/pheasant-kb/scale.md) maps each part to its signal and
its knob.

→ [Run pheasant-kb](docs/pheasant-kb/index.md) ·
[Configure it](docs/pheasant-kb/configure.md) ·
[Scale it](docs/pheasant-kb/scale.md) ·
[Operate it](docs/pheasant-kb/operate.md)

pheasant-kb is the local shape of the fleet a production region runs on
Azure Container Apps: the same image, tiers, PostgreSQL and NATS. See
[Deployment](docs/deployment.md).

## A tour

### Point it at your sources

<p align="center">
  <img src="docs/assets/ui/sources.png" alt="The Sources page shows each source's type, path and health, with a Sync button and an overflow menu" width="900">
</p>

A source is a path, a URL, a glob or a ZIP; pheasant infers the rest. Sync is
**incremental by default**—re-syncing a corpus nothing has touched does no
work, because unchanged content is skipped by checksum before it is even read.

### Tell it what to do

<p align="center">
  <img src="docs/assets/ui/agent.png" alt="The Agent page, first in the sidebar in its own section, showing a card that says exactly what creating a knowledge base will do, with Create and Cancel" width="900">
</p>

**Agent** works across every knowledge base you can open. Ask it a question, or
say *create a knowledge base called Q3 launch and copy the handbook into it*,
*that's wrong, it is 500*, or *every weekday at 8, tell me what changed in the
refund docs*. A change shows a card with exactly what will happen, and nothing
happens until you confirm. **Ask** takes the same words and stays inside the
knowledge base that is open.

→ [Talk to the agent](docs/how-to/talk-to-the-agent.md) ·
[Corrections](docs/how-to/corrections.md) ·
[Scheduled tasks](docs/how-to/scheduled-tasks.md)

### Navigate and track work

Agent comes first. Ask, Sources, Graph, Artifacts and Activity follow in the
same order on desktop, tablet and phone, and the rest is under More. Use **Ctrl+K** or **⌘K** to open the command bar, search indexed
content, and jump to a page or action.

<p align="center">
  <img src="docs/assets/ui/command-bar.png" alt="The command bar lists navigation and actions over the Ask page" width="900">
</p>

**Activity** follows syncs, uploads, exports and extension runs from request to
outcome. Open **Pipelines & history** to review a source's sync history.

<p align="center">
  <img src="docs/assets/ui/activity.png" alt="Activity shows a source sync waiting to run and one that finished, and offers filters for running work and issues" width="900">
</p>

### Ask it things

<p align="center">
  <img src="docs/assets/ui/notebook.png" alt="The Ask page: a question answered with passages, each numbered and linked back to the file it came from" width="900">
</p>

Every answer cites where each passage came from. With no model connected,
pheasant answers extractively from the index; connect an API key and the same
retrieval gets synthesized into prose instead. The answer's trace shows what
each search stage did and how long it took, and while a short answer is being
checked its draft streams in, marked as a draft until the citations verify.
With an OpenAI key, the answering loop asks OpenAI's Decisions API whether the
evidence is enough before writing anything, and whether the finished answer is
supported by what it cites—so a thin search costs a quick judgement rather than
a discarded answer (`assistant.decisions`, beta; `mode: off` restores the
model-written grade).

Behind it are three retrieval arms—full-text, vector and graph—merged by
reciprocal rank fusion, so a query matches on wording, on meaning and on how
documents relate to each other.

### Browse it like a file collection

<p align="center">
  <img src="docs/assets/ui/taxonomy.png" alt="The Ask page shows a cited answer and the open Kestrel runbook in the Taxonomy tab" width="900">
</p>

**Taxonomy** (or `@taxonomy` in the chat) opens a source as folders and
files in its own column, read from what was indexed, so it looks the same on a
replica with no source mount. Open a file and it renders as itself: Markdown,
code, tables, notebooks, and PDFs, images and recordings in the browser's own
viewer, including documents that arrived inside a ZIP. Selecting a citation
re-aims the viewer at the cited passage. **Search this folder** scopes every
question to where you are, and **Omit from answers** leaves a document out of
them.

<p align="center">
  <img src="docs/assets/ui/taxonomy-tiles.png" alt="The same session with Taxonomy moved into its own tile above Artifacts" width="900">
</p>

Every section of the Ask page is a tile. Drag one by its grip (or use the
arrow keys on it) to any column, fold it to its header, or double-click a grip
to put everything back. A moved tile is never reloaded, so an answer that is
still streaming keeps streaming.

### Keep what it writes

A `@compose` answer's files, an answer worth keeping as a report, a diagram you
redrew, or a whole conversation can be saved as an **artifact** -- by choice,
or automatically for every composed answer. Artifacts are knowledge, not
attachments: they land in an `artifacts` source filed by day, person and
conversation, are searchable (or left out, with **use artifacts**), link in
the graph to the documents they cite, carry the trace of how they were made
(intent, judgements, steps), and are removed or archived like any document.
A saved thread numbers its evidence once across every turn, so `[3]` names one
source wherever it appears. See [Keep what pheasant generates](docs/how-to/artifacts.md).

### Draw it, then rearrange it

<p align="center">
  <img src="docs/assets/ui/mcp-app-inline.png" alt="A concept map of linked release documents appears in the answer with its citations and an Expand button" width="900">
</p>

Ask for a picture—"draw the release process", "a timeline of the incidents",
"a UML class diagram of the roles"—and the answer comes with a visual in one of
eighteen shapes. Every box and arrow cites the passages that support it;
dashed ones do not, and a diagram that would be mostly guesswork is declined
with the reason.

**Expand** opens the visual at the full size of the window, where you can
drag its nodes into a layout that reads the way you want. Every arrow follows
the node it touches, **Reset layout** puts the drawn layout back exactly, and
**Collapse** (or Esc) returns to the chat with your layout kept.

<p align="center">
  <img src="docs/assets/ui/mcp-app-dragged.png" alt="The same concept map expanded after dragging a node, with the attached arrows and the Reset layout and Collapse controls visible" width="900">
</p>

<p align="center">
  <img src="docs/assets/ui/mcp-app-uml-dragged.png" alt="A UML class diagram, expanded and rearranged: three classes moved apart, with the composition, association and dependency arrows and their multiplicities following each class" width="440">
  <img src="docs/assets/ui/mcp-app-collapsed.png" alt="The concept map returns to the answer with the rearranged layout" width="440">
</p>

It is the same view an MCP host such as Claude renders for
`ask_knowledge_base`, `create_visual` and `get_image`, so a diagram looks and
behaves the same for an agent's user as it does here. The Expand button appears
only in hosts that can give the view the whole window (the MCP Apps
`ui/request-display-mode` request); elsewhere the view is exactly as before.
Twelve shapes can be rearranged; sequence, timeline, 2×2, chart, table and
groups expand but stay put, because moving a node off its lifeline, axis or
cell would make the picture say something the passages did not.

→ [Answers, conversations and visuals](docs/how-to/conversations-and-visuals.md)

### Hand it to your coding agent

```bash
claude mcp add --transport http pheasant http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $(docker compose exec -T api sh -c 'cat /run/pheasant/secrets/api-token')"
```

Any other MCP client takes the same URL and bearer header. Your agent then gets tools to search, to
ask a grounded question, to walk the graph, to compose an artifact, to correct
an answer and to leave what it learned for the next agent. The UI's **Connect agent** button
shows the same snippet and the full tool list.

→ [Attach a coding agent](docs/how-to/attach-to-coding-agent.md) ·
[Use it from a terminal](docs/how-to/terminal.md) ·
[MCP tools and resources](docs/mcp_tools.md) ·
[Let agents share what they learn](docs/how-to/agents-share-knowledge.md)

### See how it fits together

<p align="center">
  <img src="docs/assets/ui/graph.png" alt="The Graph page: a knowledge base at the centre with its sources and documents around it, and graph totals and the most-connected hubs beside it" width="900">
</p>

Files, directories, symbols, headings, entities and artifact records become
nodes; the edges between them are what the graph arm searches and what "explain
this" traverses. The panel beside it ranks the hubs a traversal will pass through.

See [the graph model](docs/graph_model.md) for the full grammar.

### Let it learn from you and your agents

- **Corrections** replace a wrong answer from then on. The old one stays in the
  ledger, so a question about an earlier date still gets what was true then.
- **Findings** are what an agent learned while working. A person confirms one
  before it is shared.
- **Artifact records** are short scoped facts, written with `record_artifact`.
  Each is a Markdown file indexed like everything else, so recall is just
  search, and a newer record supersedes the old one.

Pheasant can also propose records from how it is used. A proposal is reviewed
in **Artifacts → Proposed records**, over the API or by an agent, and is not
searchable until someone accepts it.

→ [Corrections](docs/how-to/corrections.md) ·
[Findings](docs/how-to/agents-share-knowledge.md) ·
[Artifact records](docs/artifact-records.md)

### Know whether it is actually working

<p align="center">
  <img src="docs/assets/ui/evaluation.png" alt="The Effectiveness page: a grid of metric tiles each showing its denominator, with one opened to its formula and stated limitation" width="900">
</p>

"Did the sync succeed" and "is this knowledge base any good" are different
questions. The **Quality** page answers the second, and deliberately publishes
no single accuracy score: every tile carries the denominator it was computed
over, a measurement that could not be made shows as a gap rather than a zero,
and hard checks like ACL leakage are evaluated *before* anything is averaged, so
a good score cannot offset a broken invariant.

→ [Knowledge effectiveness](docs/knowledge-effectiveness.md)

### Fix retrieval when it isn't

<p align="center">
  <img src="docs/assets/ui/tuning-diagnosis.png" alt="The stage histogram: retrieval misses attributed to the step that lost them, each labelled tunable or not reachable" width="900">
</p>

Retrieval is a pipeline, and after the merge every failure looks the same—an
absent result. The **Tuning** page attributes each miss to the **first** stage that lost it
and says whether a parameter can even reach that stage, then searches the
stages it blamed and gates the winner against a held-out set. When the problem
is upstream (documents simply not in the corpus) it proposes nothing and says
so.

```bash
pheasant tune diagnose        # which step is losing documents. Changes nothing.
pheasant tune run             # search the blamed stages, gate a winner
pheasant tune show            # what the region ranks with, and where that came from
pheasant tune apply <id>      # make a bundle the fleet's overlay
pheasant tune rollback        # back to the base, or --to an earlier bundle
```

→ [Retrieval performance tuning](docs/retrieval-tuning.md)

<details>
<summary><b>About these screenshots, and the corpus behind the numbers</b></summary>

<br>

Every screenshot is generated by
[`scripts/screenshot_ui.py`](scripts/screenshot_ui.py) against a real region it
seeds and indexes—nothing is mocked for the camera. The proposed records are
genuinely mined from searches the script performs, and the effectiveness and
tuning numbers come from real batches, which is why some tiles honestly read
"not enough evidence" and some runs decide to change nothing.

The corpus is **[SciFact](https://github.com/allenai/scifact)**, one of the BEIR
tasks: 395 scientific abstracts (a quarter written as real PDFs, so the
extraction path is exercised too), 60 claims and 66 **expert relevance
judgements**. That last number is the point—a demo corpus whose known-positives
were invented by its own seeding script measures the seeding script. It also
makes the numbers comparable to something outside this repository, and lets the
ablation report an unflattering finding: hybrid scores *below* the text arm
here, because the graph arm adds little on scientific prose.

The corpus is fetched at screenshot time and never vendored; the test suite
never touches it and makes no network calls beyond its own Postgres and NATS.

</details>

### Prove it can be measured

Before an experiment treats a region's answers as evidence, somebody has to
establish that they *are* evidence: that every submitted write reconciles, that
every result traces to an exact source location, that no forbidden content
crosses an isolation boundary, and that a failure which moved a denominator is
visible rather than absent.

```bash
pheasant readiness contract   # what this build supports — and what it does not
pheasant readiness check      # probe the region; exit 0 only on GO
```

A check is executable rather than a checklist: it submits documents to a
scratch source it owns, retries them under one idempotency key, seals a
snapshot, ingests to make it drift, and asserts the pinned search *refuses*.
Two capabilities are declared unsupported with their reasons, because a region
that says what it cannot do is usable and one that overclaims wastes an
experiment. A gate set with skipped gates reports `INCOMPLETE`, never `PASS`.

→ [Stress-test readiness](docs/stress-test-readiness.md)

## What's in the box

| | |
|---|---|
| **Ingest** | Git repositories, folders, single files, web pages and APIs. Every text format a codebase carries is read by default — source in ~40 languages, config, IaC, build files, Dockerfiles, notebooks, CSVs and logs — and 23 languages become graph structure: symbols, calls, and imports resolved to the files they name. Web pages can be added from YAML, the UI or an agent over MCP, and each page is re-checked on its own schedule: hourly while it changes, backing off to every few days while it does not. Seven document formats (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.doc`, `.rtf`, `.epub`) extract real text; images are captioned and audio transcribed into the same searchable space, offline by default. |
| **Connectors** | Google Drive and OneDrive/SharePoint (sites, libraries, lists with attachments, pages) ship first-party; third-party plugins resolve by source type, optionally inside a WASM sandbox. |
| **Retrieval** | Full-text (BM25), vector (LanceDB) and graph arms fused by reciprocal rank fusion, with source, section, node-type and principal filters available identically on MCP and HTTP. |
| **Answers** | Grounded, cited answers through MCP, HTTP or the UI—extractive with no model connected, synthesized with one. Optional per-request deadlines, staged hybrid retrieval and an answer-concurrency cap (`429 ASSISTANT_BUSY`) keep latency bounded under load. With an OpenAI key, evidence sufficiency, the next search and answer acceptance are typed judgements through the Decisions API (beta): the lab's median answer went from 8.7 s to 5.7 s at the same fact coverage. Agents doing their own retrieval can ask the same judgements with `assess_evidence`. |
| **Agent and corrections** | One agent for questions and changes, in one knowledge base or all of them; corrections kept in a dated ledger that "as of" questions respect; "not answered" can be undone; usage per source over time. |
| **Knowledge bases** | Many on one installation, private or shared; built out of others in the Knowledge Builder; sent as a signed pack; or served to another company without copying it. |
| **Agents working together** | Briefs before a task, findings a person confirms, shared jobs, scheduled tasks, and prepared work, inside spending limits that fail closed. |
| **Captures** (extension) | Pages and highlights from the browser, your trail, AI conversations and your agents' searches, private to you. |
| **Trust** | A content guard that masks secrets before indexing, access that follows Drive and SharePoint sharing, verified answers, an audit trail and company workspaces. |
| **Artifacts** | Composed files, reports, diagrams and whole threads kept by choice (or auto-saved), filed by day, person and conversation, traced, searchable, linked to their evidence, archived by retention, exported to Parquet. |
| **Records** | Durable, scoped artifact records as searchable Markdown, with supersession, time travel (`as_of`), per-scope isolation and reviewable proposals. |
| **Measurement** | Effectiveness evaluation and per-stage retrieval tuning, both off by default and read-only when on. |
| **Readiness** | A machine-readable capability contract and executable go/no-go gates for using this region as an experiment's substrate: ingestion receipts, sealed snapshots, per-result lineage, isolation proofs and structured refusal codes. |
| **Operations** | Idempotent, incremental sync on a per-source schedule (15 minutes to weekly, set on the Syncs page); PostgreSQL 17 with pg_textsearch BM25; one-command backup and restore; Parquet exports; Prometheus metrics and OpenTelemetry traces. |
| **Scale** | Split api, graph, indexer, worker and logger tiers over a NATS JetStream queue and gRPC preparation workers; each tier scales on its own signal, and `pheasant shard plan` splits a corpus across regions when one indexer is the ceiling. |
| **Hosting** | Access granted inside the region (Entra, multi-tenant), a model catalog, per-caller usage and cost, a monthly spend limit and kill switch, knowledge-base size limits and a fleet directory of slots. |

pheasant-kb's configuration is pheasant's default: a key you do not set takes
pheasant-kb's value.

## Deploy

[`compose.yaml`](compose.yaml) is pheasant-kb, and the documentation uses it
as the reference:

- [Run pheasant-kb](docs/pheasant-kb/index.md): the one line, what each
  service does, where data lives
- [Configure pheasant-kb](docs/pheasant-kb/configure.md): models, sources,
  host folders, features to turn off
- [Scale up or down](docs/pheasant-kb/scale.md): memory, CPU, storage, the
  vector store, workers, the indexer
- [Operate it](docs/pheasant-kb/operate.md): upgrades, backups, token
  rotation, troubleshooting

Other ways to run it:

| | |
|---|---|
| Reach it over HTTPS from a phone | [Public address](docs/how-to/public-address.md) |
| Your own model servers, nothing leaving the network | [Self-hosted profile](docs/pheasant-kb/self-hosted.md) |
| No internet at all | [Offline install](docs/pheasant-kb/offline-install.md) |
| Captures, Slack and Teams, prepared work, GTM research | [Build the image with extensions](docs/pheasant-kb/index.md#add-extensions) |
| Production on Azure, several companies, sharding | [Deployment](docs/deployment.md) |

Every command, route and
MCP tool is in the [interface matrix](docs/reference/interfaces.md); every
setting in the [configuration reference](docs/configuration.md).

## Develop

The suite runs against a real PostgreSQL (with pg_textsearch) and a NATS
JetStream broker:

```bash
docker run -d --name pheasant-test-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_USER=pheasant -e POSTGRES_PASSWORD=test \
  ghcr.io/esatt10/pheasant-postgres:17.11-pgts1.5.1-r1
docker run -d --name pheasant-test-nats -p 127.0.0.1:14222:4222 nats:2.10-alpine -js

pip install -e ".[dev,mcp]"
export PHEASANT_TEST_POSTGRES_DSN=postgresql://pheasant:test@127.0.0.1:55432/pheasant
pytest -q
ruff check src tests && ruff format --check src tests
```

Read [`CLAUDE.md`](CLAUDE.md) before changing the codebase. It carries the
architecture, the invariants and the canonical validation commands.

## License

From 1.0.0, pheasant-kb is dual-licensed: the [GNU AGPL v3.0](LICENSE)
(`AGPL-3.0-only`), or a [commercial license](COMMERCIAL-LICENSE.md) for use
without the AGPL's obligations. Versions up to 0.17.5 remain available under
Apache 2.0.
