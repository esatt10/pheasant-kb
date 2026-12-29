# Live sources: search another system at question time

A **live source** is another system that pheasant asks when a question is
asked, instead of copying its content first: an MCP server (Linear, Jira, a
CRM, another team's knowledge base) or a plain HTTP search endpoint. Its
results are fused with the indexed ones by the same reciprocal rank fusion,
cited like any passage (`origin: "live"`), and every call is traced.

Live sources work identically from the web UI, from MCP and over HTTP, because
there is one implementation (`services/live_sources.py`) behind all three.

## Register one

Every surface needs a name and an endpoint. Registration lists the server's
tools first, so a source that cannot be searched is refused rather than left to
fail on every question.

- **UI:** Sources page → **Live sources** → Add.
- **MCP:** `live_sources(action="add", name="linear", endpoint="https://mcp.linear.app/mcp", connection="linear")`.
- **HTTP:** `POST /live-sources` with `{"name": "linear", "endpoint": "...", "connection": "linear"}`.

`connection` names a connected account (`list_connections`), read once per
region: every caller's question is asked with that one credential. `options`
(`live` over HTTP) takes:

| Option | Default | Meaning |
|---|---|---|
| `mode` | `keep_cited` | `live`: asked at question time, nothing kept. `keep_cited`: as `live`, and a cited result can be kept. `sync_selected`: as `keep_cited`, and kept items are re-read on every sync of the source. |
| `adapter` | `auto` | `mcp`, `api_search` (an HTTP GET whose URL holds `{query}`), `a2a` ([another agent](agents-a2a.md#ask-another-agent)), or `auto` (`api_search` when the endpoint holds `{query}`, `a2a` when it names an agent card). |
| `search_tool` / `fetch_tool` | picked | The tool that searches / reads one item whole. Unset, the read tool named like search (`search`, `query`, `find` …) / fetch (`fetch`, `get`, `read` …) is chosen. |
| `tools` | all reads | An allow-list. A **write tool is never called**, whatever this says: a tool whose name holds a write verb (`create`, `delete`, `update`, `send` …) or whose MCP annotations say `destructiveHint` is refused (`federation/policy.py`). |
| `arguments` | `{}` | Sent with every search call (a team id, a project key). |
| `max_results` / `timeout_seconds` | `search.live` | Per-source overrides. |

## The `@key`

Registration makes a key from the source's name: `linear` becomes `@linear`
(`key` overrides it). A key that collides with a built-in keyword (`@table`,
`@doc` …) or another source's key is refused with `LIVE_KEY_TAKEN` (409).

A leading `@linear` in a question or a search **scopes it to that source**,
in the chat box, in `search_context` / `ask_knowledge_base`, and in
`POST /search` / `POST /assistant/chat`. Several keys may lead
(`@linear @jira blocked releases`), and they combine with format keywords
(`@linear @table open bugs`). The key names its source even where something
else says not to ask live sources (`live: "exclude"`, a folder scope): it is
the most specific thing the caller said.

The chat's keyword reference lists each live source's key, read from
`GET /assistant/status` → `keywords` (kind `live_source`).

## Scope and the off switch

- **Scoped like any source.** `source_name: "linear"` or `source_names`
  chooses live sources as it chooses indexed ones; `exclude_sources: ["linear"]`
  leaves one out.
- **In the chat:** once a live source is registered, **Live sources** in the settings under the question
  can be left out; the question is then sent with `live: "exclude"`.
- **Per request:** `live` on `/search`, `/search/batch`, `/assistant/chat`,
  `search_context` and `ask_knowledge_base` is `include`, `exclude` or `only`
  (only live sources, no index). `@live` / `@nolive` at the front of a question
  say the same.
- **Region default:** `search.live.default` (`include`) decides what a search
  with no `live` argument does.
- **Off for everyone:** `search.live.enabled: false`, or at runtime
  `PUT /live-sources/settings {"enabled": false}`, MCP
  `live_sources(action="off")`, or the toggle on the Sources page
  (`settings.manage`). Every replica follows within a few seconds. A search that
  names a live source while it is off is refused with `LIVE_SOURCES_OFF` (409);
  any other search simply asks none.

A folder or section scope (`path_prefix`, `section`) asks no live source,
because a live source has no folders.

## Keep a result

In `keep_cited` and `sync_selected` modes a cited live result can be kept: it
becomes a document of the source, indexed and searched like any other, and
stays there when the far system is down. Keep and forget are
`POST /live-sources/{name}/keep` / `/forget` with `item_id`, MCP
`live_sources(action="keep"|"forget", item_id=...)`, or **Keep** beside a live
citation in the chat (its ↗ opens the item in its own system). Forgetting removes it at the next sync.

## Tracing

Every call to a live source leaves three things, and none of them waits on the
request path:

- **A span** `pheasant.live.call` per source per search, a child of
  `pheasant.live.search`, under the search or answer that asked. It carries the
  source, tool, outcome and result count, so the call shows in any OTLP backend
  (Application Insights included) beside the rest of the request.
- **Metrics** `pheasant_live_calls_total{source,outcome}` and
  `pheasant_live_call_seconds{source}`. Outcomes: `ok`, `empty`, `timeout`,
  `unreachable`, `refused`, `not_connected`, `no_search_tool`, `rate_limited`,
  `error`.
- **A `live_calls` row** per call: source, action, tool, outcome, results,
  duration, the caller, the surface (ui / api / mcp …), the query's sha256 (its
  text only when the interaction ledger keeps text), and the call's trace and
  span ids, so a row joins its span. `describe` reports a source's last 24
  hours (`calls_24h`, outcomes, mean time) and its recent calls.

The other server's own internal steps are its to trace; pheasant's record ends
at the call, and every call is in it.

Each search and answer that asked live sources carries a `live` block: every
source asked, its outcome, result count and time. A source that times out or
is unreachable is reported there and the search answers with the rest.

## Limits

`search.live` (`docs/configuration.md`) holds every call to
`timeout_seconds` (2.5) and `max_results` (8) per source, and to
`calls_per_minute` (60) per source per process; past it a source is reported
`rate_limited` and not asked. All of them can be changed at runtime with the
settings call above.

## Not built yet

- Per-person credentials: one connection per source serves every caller.
- An MCP resources adapter.

An Exa Webset is not a live source: it is synced into the knowledge base as documents and tables. See [Exa](exa.md#6-link-a-webset).
