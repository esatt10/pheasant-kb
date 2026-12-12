# Web research

When the knowledge base cannot answer a question, pheasant can search the web,
read a few public pages and answer with them cited beside your documents. The
pages the answer actually cites, and only those, are kept as a source, so the
next question finds them without searching again.

It is **off by default**. Nothing changes until somebody turns it on and a
search key is connected.

## Turn it on

Web research needs a [Brave Search](https://brave.com/search/api/) key: set
`BRAVE_SEARCH_API_KEY` on the api tier, or connect a `brave_search` account
under Admin → Connections. Then choose the region's default, from any of the
three surfaces (each is the same operation, `services.web_research.update`,
and needs `settings.manage`: a Contributor or an Admin):

| Surface | Off | When the sources fall short | Every answer |
|---|---|---|---|
| Chat | `@web off` | `@web on` | (Admin, MCP or HTTP) |
| MCP | `configure_web_research(mode="off")` | `mode="fallback"` | `mode="always"` |
| HTTP | `PUT /research/settings {"mode": "off"}` | `{"mode": "fallback"}` | `{"mode": "always"}` |
| UI | Admin → Web research | | |

`@web on` keeps `always` if it was already set. `@web status`, MCP `configure_web_research()` with no change and
`GET /research/settings` say what is in force and whether a key is connected.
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

A failure anywhere (no key, a search error, nothing readable, a model error)
leaves the knowledge base's answer as it was, with a step saying why.

Configuration keys are in
[`assistant.web`](../configuration.md#assistantweb--web-research-when-the-sources-fall-short).
