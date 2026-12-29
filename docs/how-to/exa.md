# Exa: managed web search, the query and cost log, and Webset sources

Exa is a managed web search service. pheasant keeps SearXNG (an instance you run, no key) as the default and adds Exa as a second provider, set up once per workspace by an Admin and then turned on per knowledge base. A region that never configures Exa sends Exa nothing and behaves exactly as before.

## 1. Connect Exa for a workspace

1. As an Admin (`security.manage`), open **Sources > Connections**, pick **Exa** and paste the workspace's API key. The key is sealed in the vault; no page, route or tool returns it.
2. Press **Check**. The check reports whether the key works and whether the Websets API is available on that account (a 402/403/404 on Websets falls back to one `lite` search, so a search-only key still reads as working). Each check is logged as a `connection_check` row.
3. Optional: in **Admin > Answers and models > Web search** (`GET/PUT /research/workspace`, MCP `configure_web_search`) set the connection name (`exa_connection`, default `exa`), a workspace monthly cap (`exa_workspace_monthly_cap_dollars`) and which features may use Exa (`exa_features`: `answers`, `gtm`, `websets`).

A knowledge base only ever uses the key of its own workspace, also in unattended GTM runs and source syncs.

## 2. Turn it on per knowledge base

In **Admin > Answers and models > Web search** (`PUT /research/settings`, MCP `configure_web_research`):

| Setting | Meaning |
|---|---|
| `providers` | Search order, e.g. `[searxng, exa]` or `[exa, searxng]`. Empty means `[provider]`. |
| `exa_type` | `lite`, `auto`, `deep-lite` or `deep`. |
| `exa_passages` | Ask Exa for passages; hits with a passage are cited without a page fetch. |
| `exa_monthly_cap_dollars` | This knowledge base's monthly cap. |
| `exa_over_cap` | `fallback` (next provider answers) or `refuse`. |

Send `"scope": "workspace"` to set workspace defaults that every knowledge base inherits until it overrides them. The panel names whichever provider is missing (`searxng_connected` and `exa.connected` in `GET /research/settings`). When Exa fails (401, 402, 429 after a retry, open breaker) the next provider answers and the research block names why. The block and `@web status` name the provider that answered and this month's Exa spend.

GTM research uses the same order with feature `gtm`; news queries send exact published-date windows and `category: news`, identity queries `category: company`. GTM still reads and attributes every page itself.

## 3. What leaves the region

Only the query, after the egress screen (emails and other personal data removed; a query with nothing left is never sent), under the workspace's account, with a hashed `userIdentifier`. `options.outbound: off` still keeps a question inside. Pages you keep are stored by URL and re-read by pheasant's own reader; Exa text is not stored for web answers. The exception is one an Admin starts: [past pages](time-travel.md#the-web-as-it-was) keeps the text Exa returns for a past date. A dated question sends the date as well (`snapshotAsOf`). Tracking parameters (`utm_*`, `gclid`, `fbclid` and similar) are removed from cited URLs.

## 4. Spend caps and the kill switch

Before each call pheasant checks the knowledge base cap, the workspace cap, the region kill switch and the region monthly spend limit. At a cap no request is sent and a `capped` row is written. Exa spend counts in `usage_daily` as kind `web_search`, so it shows in **Admin > Usage** and counts toward the region spend limit.

## 5. The query and cost log

Every Exa call, including capped and refused ones, writes one `exa_calls` row: workspace, knowledge base, principal, caller, feature, endpoint, type, category, the query exactly as sent, results, cost (Exa's `costDollars.total`, else an estimate flagged `cost_source: estimate`), latency, outcome, error and request id.

- **Admin > Answers and models > Web search** shows spend by knowledge base and the call log with filters and paging.
- `GET /research/exa/calls?knowledge_base=&feature=&workspace=&days=30&limit=100&before=` and MCP `list_exa_calls`; `GET /research/exa/spend?days=30` and MCP `get_exa_spend`. Both need `security.manage`. A workspace Admin sees only their workspace; the operator sees every workspace.
- Rows older than `assistant.web.exa_log_days` (default 180) are pruned. Private knowledge bases' rows carry no query text.

Estimates when Exa reports no cost (per search, as of December 2026): `lite` $0.004, `auto` $0.007, `deep-lite` and `deep` $0.012. Exa's own figure wins whenever it is returned.

## 6. Link a Webset

**Sources > Link an Exa Webset** (`POST /sources/exa-websets/preview` then `POST /sources/exa-websets`, MCP `preview_exa_webset` and `link_exa_webset`). The preview proves access and shows title, entity, criteria and enrichments; linking is read-only and needs the `websets` feature. A sync lands:

- one document per item under `items/<entity>/...md` (properties, criteria with reasoning, enrichments, references);
- `table/<table_name>.csv` (default `webset`), `table/evidence.csv`, `table/references.csv` (when `evidence` is on) and `table/schema.md`.

It refreshes on the source's sync schedule; only changed items are re-indexed, removed items leave the knowledge base, and a resync with no change indexes nothing. Email and phone enrichments stay out unless `contact_enrichments` is on. Each Websets request is logged as `webset_preview` or `webset_sync`; reading past pages as `page_history`. Settings: `sources[].exa_webset` in [configuration](../configuration.md).

## 7. Query Webset tables

Webset tables appear in `list_tables` with origin `exa_webset`. Query them with `query_table` / `ask_table` (MCP), `/tables/query` / `/tables/ask` (HTTP), or the **Tables** panel's *SQL over data* mode, which marks them with a Webset pill. Each result row's lineage opens its item document (**Open item**). The SQL runs in the server's in-memory DuckDB (external access off), which loads columns at once; there is no DuckDB-WASM component.

Limits: 10,000 rows and 64 columns per table (the last three are kept and the dropped names are listed in `schema.md`).
