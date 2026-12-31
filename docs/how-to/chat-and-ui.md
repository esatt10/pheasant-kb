# Ask your knowledge base (the web UI)

The Ask page is **Chat** beside **Taxonomy**, whose first level is your
sources; **Node** is a tab in the same panel. Ordinary answers keep the pane
you selected open.
You ask a question in prose; pheasant answers from your own indexed content,
cites the passages it used, and lights up the corresponding nodes on the
knowledge graph.

Each source is a card with its type, state, readability and indexed document
count. Hover a count for its share of the documents shown.

- **Tick** the sources to ask. Nothing ticked means every source is asked.
  **Select all** ticks what the filter shows, and **Clear** asks everything
  again. Ticking never opens a source, and opening one never changes the ticks.
- **Filter** by name, path or archive, or by type; a type also limits answers
  to that kind of source.
- **sync** reads one source again and shows *queued*, *syncing* with its
  progress, *synced* or *sync failed*. It needs `sources.manage`.
- **Open** a card for its folders and files, where **Search this folder** or
  **Search this file** narrows the scope. That source then shows a dash
  instead of a tick, and ticking any source asks whole sources again.

The scope in force is under the composer; press it to return to the sources.

On a phone the messages fill the screen. Floating buttons over them open
Taxonomy (labelled with the scope when there is one), start a new conversation
and open **Answer settings**: scope, length, web research, model, workflow and
asking several knowledge bases. A dot marks a setting that is not the default.
In Taxonomy, **⋯** beside a folder or an open file holds its details and actions.

The api tier serves it at <http://127.0.0.1:8765> once pheasant-kb is
running ([Run pheasant-kb](../pheasant-kb/index.md)). What to do when it will
not come up or looks stale is in [Run the web UI](run-the-ui.md).

---

## The chat layer

Every answer goes through the same four steps:

1. **Retrieve** — the ordinary hybrid self-search (`text` + `graph`, plus
   `vector` when embeddings are on) runs against your index.
2. **Cite** — hits become numbered passages. The citation strip under an
   answer shows them all; the ones the answer actually used are at full
   strength, retrieved-but-unused ones are dimmed.
3. **Surface facts** — one hop out from each cited passage into the
   entity/symbol/document layer of the graph. The answer API returns these
   subject–predicate–object triples. It collects them round-robin across the
   cited sources.
4. **Answer** — a chat model writes the answer using *only* those passages,
   citing `[1]`, `[2]`, … Clicking a citation chip in the prose focuses that
   node on the graph and opens it in the **Node** tab.

> [!NOTE]
> **No LLM ever runs during indexing**
>
> The assistant is a query-time surface only. Indexing stays fully
> deterministic (rule-based parsing, content hashing, stable IDs), so
> re-syncing unchanged content produces byte-identical state whether or
> not a model is connected.

### Without a model

Step 4 is the only step that needs a provider. With none reachable, the
answer is **extractive**: the top passages verbatim, with their citations
and graph facts intact. That is the default, it works air-gapped, and it is
what the offline test suite exercises. Connecting a model upgrades the prose,
not the grounding.

If a *configured* model fails (rate limit, network, bad key), the answer
degrades to the same extractive form and says so explicitly — it will not
claim that no model is connected.

---

### Length, follow-ups, figures and diagrams

- **Length.** The picker under the chat box is *Auto* by default — each
  question decides ("in detail" writes a long, sectioned answer; "briefly" a
  short one) — or pin *Short*, *Medium* or *Detailed*. *Detailed* is
  [deep research](conversations-and-visuals.md#deep-research): it searches
  every aspect of the question before writing, takes minutes, and has a
  per-answer spend limit; `@detailed` or `@deep` asks for it in one message.
- **Follow-ups.** Each question is sent with the recent answered turns, so
  "and what about the vault?" is understood. The composer says how many turns
  are in play; **New topic** starts fresh without clearing the thread.
- **Figures.** When a cited document shows an image the region indexed, the
  answer can show it inline, and "show me the … diagram" answers with the
  images themselves.
- **Diagrams.** **Draw a diagram** under an answer draws its cited passages;
  ◇ beside a source draws that one passage. Every box and arrow cites a
  passage — dashed ones do not — and a diagram that would be mostly guesswork
  is declined with the reason.
- **Expand and rearrange.** **Expand** on a visual opens it at the full size of
  the window; drag its nodes and the arrows follow, **Reset layout** restores the
  drawn layout, and **Collapse** or Esc goes back with your layout kept. See
  [expand a visual, and move things around](conversations-and-visuals.md#expand-a-visual-and-move-things-around).

### Keep, save and leave out

Under the composer:

- The settings chip (on a phone, the round button at the top right of Ask and
  Agent) opens the answer settings: length, model, reasoning, web, live
  sources and saved reports. A change lasts for this session. See
  [Agent sessions](agent-sessions.md#settings-for-one-session).
- **Saved reports** (on) lets what people have saved -- composed files,
  reports, threads -- be evidence too. Leave them out for an answer from the
  sources alone.
- **Save thread** keeps the conversation since the last **New topic** as one
  artifact: every question, answer, source and trace, with its evidence
  numbered once across the whole thread.

Under an answer, **Save as report** (or **Save files** for a `@compose`
answer) keeps it; a diagram's **Save** keeps it as drawn, redraws included.
Kept answers open in the **Artifacts** tab, survive a reload, and are filed by
day, person and conversation. See [Keep what pheasant generates](artifacts.md).

**Open as draft** under a long answer, or `@draft` in the Ask box, opens a
document beside the chat that shows what backs each sentence. See
[Write grounded drafts](grounded-drafts.md).

### Dictation

With an OpenAI key on the server (or pasted for the session), or a
`gpt-live-transcribe` deployment on Azure AI Foundry, a microphone sits beside
**Send**. Press it, allow the microphone, and speak: the words
stream into the question box **wherever the cursor is**, so you can dictate
into the middle of something you typed, and move the cursor while you talk.
The button is filled and pulsing while it listens, with the time left beside
it; press it again to stop, and the last words still land. One dictation lasts
at most a minute — the button turns itself off at the limit — and the next one
can start straight away. Sending the question ends a dictation. With OpenAI,
speech goes from the browser to the transcriber (`gpt-live-transcribe`), not
through pheasant. With Foundry it goes through the region, which relays it to
the transcriber, because Foundry's socket takes a credential only as a header.
See [`assistant.voice`](../configuration.md#assistantvoice--dictation-in-the-composer).

Visuals render in pheasant's MCP App view, hosted in a sandboxed frame — the
same view an MCP host such as Claude renders for the `ask_knowledge_base`,
`create_visual` and `get_image` tools. See
[answer length, conversations, visuals and figures](conversations-and-visuals.md).

## Connecting a model

Three providers are supported: **Anthropic**, **OpenAI**, and **Google
Gemini**. There are two ways to supply a key.

### Server environment (operator)

Set the provider's key on the container and leave `assistant.provider` at
`auto`; pheasant picks the first provider whose variable is populated, in the
order Anthropic → OpenAI → Gemini.

```yaml
assistant:
  provider: auto            # or: anthropic | openai | gemini | none
  # model: claude-sonnet-5-6  # provider default when unset
```

```bash
docker run -e ANTHROPIC_API_KEY=sk-ant-… ghcr.io/esatt10/pheasant
```

The key is read from the environment at request time. It is never copied into
config, state, or logs.

### Session key (user, in the browser)

Open the answer settings under the composer, click **Connect a model**, pick a provider, and paste a key. What happens to it:

- it is sent once and held in the **server process's memory only**, behind an
  opaque session token — never written to `pheasant.yaml`, never to `/state`,
  never logged;
- the browser stores only the token, and only in `sessionStorage`, so it dies
  with the tab;
- the entry expires on a TTL (`assistant.session_key_ttl_minutes`, default
  720), is dropped when you click **Disconnect**, and is gone entirely on a
  container restart — the process holds no persistence hook for it at all;
- API responses return provider/model/expiry metadata and never the key.

Set `assistant.allow_session_keys: false` to disable this route and require
the environment variable instead.

---

## Reading the graph

The graph panel is deliberately quiet by default. `chunk`, `entity` and
`external_reference` nodes are **hidden by default** — one per passage, one
per unresolved import/link — they add volume, not structure. The legend at
the bottom is also the filter: click any type to show or hide it.

(`concept` nodes used to be hidden here too, and were ~87% of a real graph.
Concept extraction was retired on 2026-08-03 — see `docs/graph_model.md` — so
the graph is now roughly a seventh of its former size and what remains is
structure worth drawing.)

- **Colour** encodes node type; **shape** is a small vocabulary (rounded
  rectangles are containers, rectangles are documents, circles are ideas,
  diamonds are code symbols) so the canvas reads as structure rather than
  decoration.
- **Size** grows with connectivity, so hubs stand out without a second legend.
- **Layout** is switchable from the canvas controls: Automatic, Force,
  Concentric, Hierarchy or Columns. **Concentric is the default** and stays
  the overview; the choice lasts for the browser session. (A `Kamada-Kawai`
  option — ELK's stress majorization — used to be here; it broke the canvas
  in practice and was removed along with the `cytoscape-elk` dependency,
  which also shrank the UI bundle by about 1.5 MB.) Columns is described
  below.
- **Clicking empty canvas deselects** without resetting your depth, centre or
  answer filter. A selected node also shows **all** of its links, even ones
  whose far end sits outside the current depth horizon — the horizon is a
  drawing budget, not a claim about what a node connects to.
- Asking a question **outlines the cited nodes** and fades the rest to
  context strength.
- Ticking a source in Taxonomy (or Ctrl/⌘-clicking its card) scopes both
  retrieval and the graph to it. Ticking more adds them: questions are then
  answered from every ticked source (`source_names`), and the composer says
  "scoped to N sources". The graph follows the first ticked source.

### The Columns layout

**Columns** puts every node in a column by the role its type plays and reads
left to right, so you know what a node *is* before you follow an edge:

| Column | Node types |
|---|---|
| Sources & bundles | `knowledge_base`, `source_type`, `source`, `repository`, `okf_bundle` |
| Groups & types | `directory`, `okf_type`, `branch`, `commit` |
| Documents | `file`, `markdown_note`, `document`, `memory_record`, `image`, `audio` |
| Parts, listings & references | `heading`, `chunk`, `symbol`, `external_reference`, OKF `index.md`/`log.md` listings, and any type not listed here |
| Tags & entities | `tag`, `entity`, `concept`, `topic` |

Within a column, nodes are ordered so each sits near what it connects to.
Concepts gather beside their type, and a document sits near what it is
derived from. A tall column wraps into sub-columns. The order is computed,
not simulated, so the same graph always draws the same picture. Edges that
only say where something sits (`contains`, `indexes`, `has_chunk`,
`has_heading`) are drawn thin and grey. Edges that carry meaning are drawn
bold, and the **Relationships** key in the top-right corner names their
colours. In this layout `derived_from` is red and `links_to` is blue, so
provenance and links stand out from the `references` edge that usually runs
beside them. A link between two nodes of one column arcs out to the side,
wider for a longer hop.

It works on any source. With an [OKF bundle](okf-bundles.md) it shows the
bundle the way the format is written: bundle, concept types, concepts,
listings and tags.

![Google's acme_retail OKF bundle in the Columns layout](../assets/ui/graph-columns-okf.png)

On an ordinary Markdown folder (here `docs/how-to/` itself) it is the source,
then its pages, with the links between pages arcing beside them. Unhide
`entity` or `external_reference` in the legend to fill the right-hand
columns.

![This repository's how-to pages in the Columns layout](../assets/ui/graph-columns-docs.png)

Columns suits a horizon, a filtered view or a single bundle. A whole large
graph makes very tall columns, which is why it is a choice and not the
default. Narrow it first with the depth control or by hiding types in the
legend.

---

## Connecting a coding agent (MCP)

**Connect agent** in the top bar shows this region's MCP transports, a
ready-to-paste `.mcp.json`, and the full tool list an attached agent gets. The
same knowledge base backs both surfaces — the chat panel and an MCP client are
two front doors onto one index.

```bash
pheasant client-config claude-code -c pheasant.yaml -o .mcp.json
```

---

## Related settings

| Setting | Default | What it does |
|---|---|---|
| `assistant.enabled` | `true` | Turn the chat surface off entirely (`/assistant/chat` returns 403). |
| `assistant.provider` | `auto` | `auto`, `anthropic`, `openai`, `gemini`, or `none`. |
| `assistant.model` | provider default | The single chat and agent workflow model; setup marks the tested provider default as Recommended and also accepts a custom model ID. With `provider: auto`, leave this null. |
| `assistant.base_url` | provider default | Point at a gateway or self-hosted OpenAI-spec endpoint. |
| `assistant.api_key_env` | provider default | Read the key from a differently-named variable. |
| `assistant.allow_session_keys` | `true` | Allow browser-supplied keys. |
| `assistant.session_key_ttl_minutes` | `720` | How long a session key survives. |
| `assistant.max_context_chunks` | `8` | Passages retrieved and offered to the model. |
| `assistant.max_facts` | `12` | Graph facts surfaced per answer. |
| `assistant.workflow` | `auto` | Which agent workflow answers questions. See below. |
| `assistant.workflow_options` | `{}` | Per-workflow tuning. |
| `assistant.voice.max_seconds` | `60` | The cap on one dictation; `assistant.voice` has the rest. |

Full reference: [Configuration](../configuration.md).

---

## Choosing how questions get answered

**Workflow** in the chat pane header picks the agent that answers. With the
`[agent]` extra installed and a model connected, the default is a LangGraph
agent that plans sub-queries, searches every mode, walks the graph for related
material, grades its own evidence and loops when it is thin, then verifies its
citations — and shows you the trace of what it did under the answer. A
selection made here applies to your next question only; make it permanent with
`assistant.workflow`.

While a question is in flight the pane shows each workflow step as it
finishes. When a short or medium answer is written and checked in one call, its
draft streams in under a "Draft answer · checking citations" label and is
replaced by the verified answer. The trace under a finished answer breaks a
search step into its per-mode timings (for example `vector embeddings · 2
queries` and `hybrid · query 1`). If the region caps concurrent answers
(`assistant.latency.max_concurrent_answers`) and is full, the question waits up
to `admission_wait_seconds` (15 s) for a slot, and only then is refused with
`429` and `ASSISTANT_BUSY`; retry shortly.

See [Customize the answering workflow](agent-workflows.md) for the tuning
options and for writing your own.

---

## Managing sources and semantic search from the UI

The UI is not a read-only viewport onto a YAML file — everything the config
schema and the HTTP API can express is reachable from it.

- **Sources → + Add source** takes a path, URL, glob or connector name and
  infers the rest (`POST /sources/quick-add`, the same inference MCP
  `add_source` uses).
- **Sources → Advanced…** exposes the full source schema: include/exclude
  globs, folder depth, chunking, repository branch policy, sync triggers,
  URLs, and connector settings. The type picker is populated from
  `GET /sources/types`, so installed connector plugins (Google Drive, or
  your own) appear alongside the built-in
  types. Service-backed types skip the directory browser — there is no folder
  to pick — and take their credentials as an `api_key_env` naming an
  environment variable, never the secret itself.
- **Export a source** downloads every document it holds as one file to keep:
  **ZIP** (each file at its path, originals kept while they are still the
  ones indexed, plus `manifest.jsonl`), **JSONL** (one line per document:
  metadata, text, outline) or **Parquet** (the same rows as one table), with
  every chunk's line span and heading path optionally included. It sits in
  two places, one panel: the taxonomy view's header, **Export source** at a
  source's root and **Export folder** inside a folder (that folder alone),
  beside **Search this source**; and **export** on the
  source's row on the Sources page, which opens the panel as a row under it
  the way **outline** does (on a phone, a card under the source's card). It
  downloads as one file holding the source's (or folder's) tree; only a
  selection past 2 GiB continues in a second. It runs as a background job: close
  the panel and carry on, Activity shows its progress, and the file
  downloads when it is ready. Asking again returns the same job, or the same
  finished file when nothing changed. Uploads work the same way: the files
  send in the background (Activity shows how far), the server lands and
  indexes them as a job, and dropping the same files again stores nothing twice. Readers can export too; the server keeps out what the caller's ACL
  does not admit (`GET /sources/{name}/export`, MCP `export_source`; see
  [Roles](roles.md)).
- **Settings → Semantic search** configures `search.embeddings` and
  `search.vector_store`, shows what fraction of the index actually has
  vectors, and can embed already-indexed content without re-reading a single
  source file. See [Vector self-search](vector-search.md).

Every one of those is the same HTTP endpoint a script would call, so a
low-code user and a developer are operating one system rather than two.

## Moving around a long page

Any page, chat or panel at least two screens tall shows a round **On this page**
button in its lower right corner. It lists the page's sections, or in a chat
the questions you asked, and takes you to the one you pick. Once you are half a
screen down, **Back to top** appears above it. Both work with the keyboard;
Escape closes the list.

If pheasant is restarting, a question says so in words and offers **Try again**.
