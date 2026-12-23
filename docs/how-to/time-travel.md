# Time travel: ask what the knowledge base held on a past date

Every search, answer, listing and read uses the latest version unless you give a date. With `as_of`, the same call is answered from what was held then. Nothing newer leaks in: not a later edit, not today's web.

`as_of` is a date (`2026-10-01`, meaning the end of that day in UTC) or an ISO 8601 time (`2026-10-01T15:00:00Z`). A future date is refused.

## Ask

| Where | How |
|---|---|
| Chat | Answer settings, **as of**; or start a question with `@asof 2026-10-01`. The answer carries an *As of* chip, and each cited document opens in the version that was cited. |
| Document viewer | The **Version** menu lists every version held. |
| HTTP | `as_of` on `POST /search`, `POST /search/batch`, `POST /assistant/chat` (and its stream), `GET /documents`, `GET /documents/content`, `/documents/raw` and `/documents/page`. `GET /documents/versions` lists one document's versions. |
| MCP | `as_of` on `search_context`, `search_context_batch`, `ask_knowledge_base`, `list_documents` and `read_document`. `list_document_versions` lists the versions. |

A dated response has an `as_of` block: `instant`, `complete_from` (history is whole from here on), `complete`, and `notes`. A hit or citation has `version`: when that version began, whether it is still `current`, and whether the document has been removed since (`removed_since`).

## What is kept

| Persisted | Its past |
|---|---|
| Documents and their passages, from every source: folders, repositories, Drive, SharePoint, web pages, GTM catalogs, captures, Websets, kept live results, uploads and saved reports | A row per past version in `document_versions` and `chunk_versions`, written in the transaction that replaces it. |
| A web page's HTML, as the viewer's **Page** shows it | The media store already keys it by content, so a past version shows its own page while those bytes are held. |
| A document deleted at its origin | Still found on dates when it existed, marked `removed_since`. |
| Artifact records | Their own validity, as before. |
| Published artifacts, watched answers and boards | Their own version tables, unchanged. |

Not versioned: the knowledge graph (left out of a dated search or answer), vectors, settings and live sources. A dated search finds text by its words, and by meaning only where the passage has not changed since.

An unchanged document costs no history. An edit stores the passages it replaced, not the whole document again.

## Who can see the past

The document's present access rule decides, also for its past: someone who lost access today cannot read last month's version, and a workspace never sees another's. The content guard masks past text as it masks present text. Removing a document on purpose (Remove, `@remove`, `archive_documents`, deleting its source) removes its past too, so history is not a way round a removal.

## How long

`storage.history.keep_days` (365 by default; `null` keeps everything) is how long a version is kept after it was replaced. `storage.history.enabled: false` keeps none, and a dated request is refused with `HISTORY_OFF`. The Knowledge bases page shows how much text the past versions hold.

History begins when a region first starts on a release that has it. Before that, `complete` is false and only what has not changed since is found.

## The web as it was

With [Exa](exa.md) connected and among the knowledge base's `providers`, a dated question or search reads the web through [Exa Snapshot](https://exa.ai/blog/exa-snapshot-ga): pages as they were on that date. No other provider can, so a dated question never falls back to one, never reads a page live, and keeps no page. Without Exa the web is left out and the `web` block says so.

A web collection's own past can be filled in as well. In the taxonomy view, **Past pages** on a web source (or **Get an older version** on one page) reads its pages as they were on a date and keeps them as past versions, valid until the first version pheasant read itself. It shows the number of pages and the price before anything is read.

```bash
curl -X POST localhost:8765/sources/docs-site/past-pages \
  -H 'Content-Type: application/json' -d '{"as_of": "2026-06-01", "dry_run": true}'
```

MCP: `add_past_pages`. At most 25 pages a call; `remaining` says how many are left. It needs `sources.manage`, obeys the spend caps and is logged as `page_history`. A page already held for that date is not asked for again, one Exa has no copy of is listed under `missing`, and a private address is never sent.

Limits set by Exa (December 2026): about eight months back on self-serve plans, all of it on Enterprise; the pages searched are the ones in today's index, read as they were; `deep` types and categories are not available on a dated search, so it runs as `auto`. Websets have no snapshot; a linked Webset's documents are versioned here from the day they are linked. Past pages keep Exa's text in your knowledge base: check your Exa agreement allows that before filling in a source.
