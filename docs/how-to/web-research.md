# Web research

When the knowledge base cannot answer a question, pheasant can search the web,
read a few public pages and answer with them cited beside your documents. The
pages the answer actually cites, and only those, are kept as a source, so the
next question finds them without searching again.

It is **off by default**. Nothing changes until somebody turns it on and a
search service is connected.

## Connect a search service

Web research searches with [SearXNG](https://docs.searxng.org/), a free,
open-source metasearch service: no account, no key and no per-query price. It
asks public search engines on pheasant's behalf and returns their results as
JSON. On the pheasant-kb stack, add the overlay that runs one beside the api:

```bash
echo "SEARXNG_SECRET=$(openssl rand -hex 32)" >> .env
docker compose -f compose.yaml -f deploy/compose/docker-compose.web-search.yml up -d
```

It runs SearXNG's unmodified upstream image on the stack's own network with no
port published, enables its JSON answers (`deploy/compose/searxng/settings.yml`)
and points the api at it with `PHEASANT_WEB_SEARCH_URL=http://searxng:8080`.
Elsewhere, set `PHEASANT_WEB_SEARCH_URL` (or `assistant.web.search_url`) on the
api tier to any SearXNG instance you run whose `search.formats` includes
`json`. Public instances usually refuse JSON and rate-limit automated
clients, so run your own.

Why not Bing or Google: Microsoft retired the Bing Search APIs on
11 August 2025, and Google's Custom Search JSON API is closed to new customers
(existing ones have until 1 January 2027). Providers sit behind one interface
(`pheasant.web.search.FACTORIES`), so a paid engine can be added later without
changing anything else. SearXNG is licensed GNU AGPL-3.0; pheasant calls it
over HTTP and links none of its code.

The results are only as good as the engines SearXNG reaches: an engine that
rate-limits the region's address is skipped for a while, and SearXNG answers
with the others.

## Turn it on

Choose the region's default, from any of the three surfaces (each is the same
operation, `services.web_research.update`, and needs `settings.manage`: a
Contributor or an Admin):

| Surface | Off | When the sources fall short | Every answer |
|---|---|---|---|
| Chat | `@web off` | `@web on` | (Admin, MCP or HTTP) |
| MCP | `configure_web_research(mode="off")` | `mode="fallback"` | `mode="always"` |
| HTTP | `PUT /research/settings {"mode": "off"}` | `{"mode": "fallback"}` | `{"mode": "always"}` |
| UI | Admin → Web research | | |

`@web on` keeps `always` if it was already set. `@web status`, MCP `configure_web_research()` with no change and
`GET /research/settings` say what is in force and whether a search service is connected.
`keep: false` (Admin → Web research, or the same calls) stops keeping pages
while still searching.

## One question at a time

A question can override the default, whoever asks it (`knowledge.use`):

- **Chat:** lead with `@web` (search the web for this answer) or `@noweb`
  (don't). The composer's **web** menu does the same for every question until
  you change it.
- **MCP:** `ask_knowledge_base(..., web="always")`; `auto` (the default)
  follows the region, and `fallback`, `off`, `true` and `false` also work.
- **HTTP:** the same `web` field on `POST /assistant/chat` and its stream.

## What happens

1. The knowledge base answers first, exactly as it would without web research.
2. If the mode says so (`always`, or `fallback` when that answer cited
   nothing), the question's own words are searched. Nothing else from the
   region is sent.
3. Up to `max_pages` results are read: public addresses only, every redirect
   checked again, robots.txt honoured, HTML only, within size and time limits.
   A page that cannot be read is skipped and named in the steps.
4. The answer is written again from your documents and the pages, the pages
   numbered after your passages, each citing its site and when it was read.
   The web chips in the answer open the page.
5. With `keep` on, the pages the answer cites are added to the `web-research`
   web collection (one source, grown over time) and synced like any other.

A failure anywhere (no search service, a search error, nothing readable, a model error)
leaves the knowledge base's answer as it was, with a step saying why.

Configuration keys are in
[`assistant.web`](../configuration.md#assistantweb--web-research-when-the-sources-fall-short).
