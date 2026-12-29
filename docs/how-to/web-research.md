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
and points both the API and the GTM indexer at it with `PHEASANT_WEB_SEARCH_URL=http://searxng:8080`.
Elsewhere, set `PHEASANT_WEB_SEARCH_URL` (or `assistant.web.search_url`) on the
API and indexer to any SearXNG instance you run whose `search.formats` includes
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
| UI | Admin → Answers and models → Web search | | |

`@web on` keeps `always` if it was already set. `@web status`, MCP `configure_web_research()` with no change and
`GET /research/settings` say what is in force and whether a search service is connected.
`keep: false` (Admin → Answers and models → Web search, or the same calls) stops keeping pages
while still searching.

## One question at a time

A question can override the default, whoever asks it (`knowledge.use`):

- **Chat:** lead with `@web` (search the web for this answer) or `@noweb`
  (don't). **Web search** in the settings under the question does the same for the rest of
  the session.
- **MCP:** `ask_knowledge_base(..., web="always")`; `auto` (the default)
  follows the region, and `fallback`, `off`, `true` and `false` also work.
- **HTTP:** the same `web` field on `POST /assistant/chat` and its stream.

## Agentic: the web inside the answer

With `mode: agentic` the web is not a second pass. Every search the answer's
loop makes, a follow-up round's included, also asks the web, beside the
knowledge base and any live sources, and the answer is written once from all
of it:

- **Parallel and passage level.** Pages are read at once (four at a time, two
  per host) and each is cut to the passage that answers the question, so a long
  page costs its relevant part, not its whole text.
- **Bounded per answer.** `effort` (`low`, `medium`, `high`) caps searches and
  pages; one question sets it with `options.web_effort`. `options.web_recency`
  (`day`, `week`, `month`, `year`) and `options.web_domains` (a list of sites)
  narrow the search.
- **One check on everything that leaves.** Every outside call, web search or
  live source, passes one egress check (`security/egress.py`): secrets,
  identifiers and custom patterns are never sent, contact and personal details
  never go to a public search, and a public search gets only words from the
  question, the conversation and what outside results already said, so a term
  only your documents hold is held back (counted in the plan, never stored).
  `options.outbound: "off"` keeps one question private: nothing leaves the
  region.
- **One slow service cannot hold the region.** Each outside destination has a
  circuit breaker and a concurrency cap, and each answer a call and time budget
  (`pheasant/outbound.py`). A destination that keeps failing cools off and is
  skipped, said in the answer, rather than waited on by every question.
- **What it did, in one place.** The answer carries `research_plan`: each step
  with its time, passages, model calls and tokens, the searches made, pages read
  and refused, live source calls, what was held back, and the answer's cost
  where the caller may see it. The chat shows it as one **Research** line that
  opens.

Kept pages work as in the other modes: only the pages the answer cites, and
each records who kept it and from which answer (see
[team ready](team-ready.md#who-added-it-and-who-looks-after-it)).

## What happens

1. The knowledge base answers first, exactly as it would without web research.
2. In `fallback` mode the web supplements answers with no cited evidence,
   unresolved gaps or a failed final check. Explicit requests for fresh facts
   can also trigger a search. A file or folder scope still takes precedence
   over a region default. Use `@noweb` to stay local or `@web` to request
   supplemental evidence. The provider receives screened search terms by
   POST. Compound questions can use separate searches for individual parts.
   Results are interleaved, tracking duplicates are removed and additional
   publishers are given room alongside the top results.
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

## Research and company discovery

For a multi-step investigation choose agentic web research. The search loop
can retrieve public evidence for a missing fact before writing the answer.
Limit it with `options.web_domains`, `options.web_recency` and
`options.web_effort`. A local SearXNG instance still sends queries to public
engines. Avoid sensitive terms and use `options.outbound: "off"` to disable
external retrieval for a question.

GTM uses the same endpoint and the selected knowledge base's research
settings. Enable discovery on the company target to let the indexer look for
sources that fill missing fields. Keeping discovery disabled on a target
continues to restrict research to its configured sources. A search result
alone does not verify a company or establish a field value.

## Exa as a second provider

Set `providers` per knowledge base (`[searxng, exa]`, `[exa, searxng]`, ...) to add Exa, a managed search service whose key an Admin connects once per workspace. Exa passages are cited without a page fetch, caps and a fallback keep spend bounded, and every query and its cost is logged. See [Exa](exa.md).
