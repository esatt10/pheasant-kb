# Exa search: objectives and acceptance criteria

Derived from the Exa research plan (`/mnt/project-files/exa-integration/plan.md`, phases 1 to 3) and the owner's decisions of 20 and 21 December 2026, including "add the logging for cost of Exa and what's been queried". This is the test list for `docs/plans/exa-search.md`.

## Objectives
- O1 SearXNG regions are unchanged: existing web research, agentic, search and GTM tests pass untouched; Exa requests from a region that never configured it: 0.
  **Proven:** full suite green; `test_exa_provider_chain::test_standalone_default_never_calls_exa`, `test_with_no_exa_the_provider_is_the_bare_searxng_object`.
- O2 Every Exa call is on record: calls without an `exa_calls` row 0 (search, Websets, connection check, capped and refused attempts included); rows with the query exactly as sent 100% (empty only for private KBs).
  **Proven:** `test_exa_client.py` (every outcome, rejected queries), `test_exa_provider_chain::test_at_the_kb_cap_exa_is_not_called_and_searxng_answers` (capped rows), `test_exa_websets::test_each_websets_request_is_logged_without_a_cost`.
- O3 Spend stays inside its caps: Exa calls made after a KB or workspace monthly cap is reached 0 (beyond in-flight searches); searches answered by SearXNG at the cap when the KB says fallback 100%; Exa spend counted by the region spend limit 100%.
  **Proven:** `test_exa_provider_chain` cap, workspace-cap and kill-switch tests; `test_exa_usage_ledger::test_exa_spend_alone_trips_the_region_spend_limit`.
- O4 Better web answers: pages fetched by pheasant for hits that came with an Exa excerpt 0; web-step page reads per answer down by at least half when Exa answers (measured in tests with a fake reader).
  **Partly proven:** zero page fetches for Exa-excerpt hits (`test_exa_web_answers::test_a_fallback_answer_with_exa_passages_reads_no_page`, `test_an_agentic_answer_cites_exa_passages_without_a_page_fetch`); the "down by half" ratio is not measured as such. Unproven.
- O5 Websets become knowledge: a 1,000-item fake Webset syncs in under 60 s in CI (2 min target after idle on a real region); a resync with no change indexes 0 documents; every table row opens its item document.
  **Partly proven:** no-change resync indexes nothing (`test_sync_idempotency::test_an_exa_webset_resync_is_free_and_state_is_unchanged`), rows open items (`test_exa_websets::test_webset_table_answers_the_same_on_mcp_and_http_and_lineage_opens_items`). The 1,000-item 60 s timing is unproven (no test at that size).
- O6 Webset tables answer fast: an aggregate over a 2,000-row, 20-column table under 300 ms in-process; 10,000 rows under 1 s.
  **Partly proven:** 2,000x20 under 300 ms (`test_table_answers_fast_load.py`); 10,000 rows measured once at 210 ms (build notes S9) but not under test, and not through `table_pilot.query`. Unproven in CI.

## Acceptance criteria

`[x]` proven by the named test(s) in the full S11 run; `[~]` partly proven, gap noted.

### Keys and settings
- [x] E-KEY-1 Sources > Connections lists Exa; an Admin (`security.manage`) stores a key per workspace; it is sealed in the vault and never returned on any surface. (`test_exa_settings.py`)
  Key never returned: asserted in `test_exa_settings.py`; `searxng_connected` in describe asserted there (S11).
- [x] E-KEY-2 The connection check says whether the key works and whether the Websets API is available, and logs a `connection_check` row. (`test_exa_settings.py`)
- [x] E-KEY-3 A KB in workspace B never uses workspace A's key, including in unattended GTM runs and syncs. (`test_exa_provider_chain.py`, `test_exa_websets.py`)
- [x] E-SET-1 `PUT /research/settings` and `configure_web_research` set `providers`, `exa_type`, `exa_passages`, `exa_monthly_cap_dollars` and `exa_over_cap` per KB, with workspace defaults through scope `workspace`; same answers and refusal text on both surfaces. (`test_exa_settings.py`)
- [x] E-SET-2 `GET/PUT /research/workspace` and `configure_web_search` set the connection name, workspace cap and features; only `security.manage` may change them. (`test_exa_settings.py`)
- [x] E-SET-3 No new top-level config section; new `assistant.web` fields and `sources[].exa_webset` are documented in `docs/configuration.md`. (`test_config_surface_freshness.py`)

### Search and fallback
- [x] E-SRCH-1 A KB with `providers: [exa, searxng]` answers through Exa; with Exa failing (402, 401, 429 after retry, open breaker) SearXNG answers and the research block names why. (`test_exa_provider_chain.py`)
  `test_exa_at_402_falls_back_to_searxng_and_the_block_says_why`; 401/429/breaker paths in `test_exa_client.py`.
- [x] E-SRCH-2 Every Exa query passes the egress check and an `outbound` breaker (`exa.search`, `exa.websets`). (`test_exa_client.py`)
- [x] E-SRCH-3 With no Exa configured, the provider is the same SearXNG object as before. (`test_exa_provider_chain.py`, existing suites)
- [x] E-SRCH-4 Hits with an Exa excerpt are cited without a page fetch; kept pages are kept by URL and re-read by pheasant's reader. (`test_exa_web_answers.py`)
  Cited URLs drop tracking parameters: `test_exa_client::test_tracking_parameters_are_stripped_from_cited_urls` (S11).
- [~] E-SRCH-5 The research block and `@web status` name the provider that answered and this month's Exa spend for the KB. (`test_exa_provider_chain.py`, `test_exa_usage_surfaces.py`)
  `@web status` text is covered through `exa_status` only; no test asserts the chat command output.

### GTM
- [x] E-GTM-1 GTM searches go through the KB's provider order with `feature=gtm`; news queries send exact published-date windows and `category: news`, identity queries `category: company`. (`test_gtm_web_search.py`)
- [x] E-GTM-2 GTM still reads and attributes every page itself; SearXNG-only runs send the same requests as before. (`test_gtm_web_search.py`)

### Log, cost and caps
- [x] E-LOG-1 Each row holds workspace, KB, principal, caller, feature, endpoint, type, category, query, requested, results, cost (Exa's `costDollars.total`, else estimate, flagged), latency, outcome, error and request id. (`test_exa_client.py`)
- [x] E-LOG-2 `GET /research/exa/calls`, `GET /research/exa/spend`, `list_exa_calls` and `get_exa_spend` give identical answers; they need `security.manage`; a workspace Admin sees only their workspace, the operator every workspace. (`test_exa_usage_surfaces.py`)
- [x] E-LOG-3 Spend totals by workspace, KB, feature, day and outcome equal the sum of the rows. (`test_exa_usage_surfaces.py`)
- [x] E-LOG-4 Exa spend shows in `usage_daily` as kind `web_search` and in Admin > Usage. (`test_exa_usage_ledger.py`)
- [x] E-LOG-5 Rows older than `assistant.web.exa_log_days` are pruned; private KBs' rows carry no query. (`test_exa_client.py`, `test_exa_provider_chain.py`)
- [x] E-CAP-1 At the KB or workspace monthly cap no Exa request is sent, a `capped` row is written, and SearXNG answers (fallback) or the search says the cap was reached (refuse). (`test_exa_provider_chain.py`)
- [x] E-CAP-2 The region kill switch and monthly spend limit stop Exa calls too. (`test_exa_provider_chain.py`, `test_exa_usage_ledger.py`)

### Websets
- [x] E-WS-1 `link_exa_webset` and `POST /sources/exa-websets` link a Webset by id (read-only), after a preview proves access; `preview_exa_webset` shows title, entity, criteria and enrichments. (`test_exa_websets.py`)
- [x] E-WS-2 A sync lands one document per item (properties, criteria with reasoning, enrichments, references), `table/<name>.csv`, `table/evidence.csv`, `table/references.csv` and `table/schema.md`. (`test_exa_websets.py`)
- [x] E-WS-3 Incremental sync re-indexes only changed items and the tables; removed items leave the KB; a no-change resync is free. (`test_exa_websets.py`, `test_sync_idempotency.py`)
- [x] E-WS-4 Email and phone enrichments stay out unless turned on for the source. (`test_exa_websets.py`)
- [x] E-WS-5 Each Websets request is logged as `webset_sync` or `webset_preview`. (`test_exa_websets.py`)

### Tables
- [x] E-TBL-1 Webset tables appear in `list_tables` marked `exa_webset` and are queried with `query_table` / `ask_table` / `/tables/query` / `/tables/ask`, with receipts and lineage. (`test_exa_websets.py`)
- [x] E-TBL-2 Each result row's lineage opens its item document. (`test_exa_websets.py`, `ui/tests/tables-query.test.mjs`)
- [x] E-TBL-3 The in-memory DuckDB loads columns at once with results identical to the row-by-row loader, external access still off. (`test_table_answers_fast_load.py`)
- [x] E-TBL-4 The browser runs SQL over a Webset table through the server path (no DuckDB-WASM component exists); the plan says so. (`TablesPanel.tsx`, docs)
  Proven by inspection (`TablesPanel.tsx`) and docs/how-to/exa.md §7.

### UI
- [x] E-UI-1 Admin > Web research shows the provider order, Exa type, passages, cap, over-cap behaviour and this month's spend for the KB, and names whichever provider is missing. (`ui/tests/exa-usage.test.mjs`)
- [x] E-UI-2 Admin > Web search shows the workspace's Exa connection, cap and features, spend by KB (and workspace for operators) and the call log with filters and paging. (`ui/tests/exa-usage.test.mjs`)
- [~] E-UI-3 Sources has "Link an Exa Webset" with preview; Tables has a SQL mode and a Webset pill. (`ui/tests/tables-query.test.mjs`)
  Webset pill and SQL mode: `ui/tests/tables-query.test.mjs`. "Link an Exa Webset" panel (`ExaWebsetLink.tsx`) has no UI test: unproven.
- [x] E-UI-4 The main bundle stays within `PHEASANT_BUNDLE_BUDGET_KB=250`; no new UI dependency.
  Checked by `PHEASANT_BUNDLE_BUDGET_KB=250 npm run build` in S11.

### Surfaces and house rules
- [x] E-SURF-1 Every new operation is one `services/` function with an HTTP and an MCP adapter, classified in `HTTP_PERMISSIONS`/`MCP_PERMISSIONS` and the observation table. (`test_role_permissions.py`, `test_traceability.py`, `test_service_layering.py`)
- [x] E-SURF-2 MCP changes are additive and the snapshot is regenerated. (`test_mcp_surface_snapshot.py`)
- [x] E-SURF-3 No comments or docstrings; ruff clean. (`test_no_comments.py`, `ui/tests/no-comments.test.mjs`)
- [x] E-TEST-1 The suite never reaches api.exa.ai: an autouse fixture fails any default-transport call; all Exa tests use `tests/fake_exa.py` and recorded fixtures. (`conftest.py`)
- [x] E-REUSE-1 Built on the vault, setting scopes, egress, outbound, usage ledger, spend guard, plugin connector registry, sync engine, MediaStore and table pilot; the only new table is `exa_calls`, because the usage ledger refuses per-query text.
  Proven by review of the diff; no single test.

### Docs
- [x] E-DOC-1 `docs/how-to/exa.md`, plus updates to web research, GTM research, table pilot, configuration, HTTP reference, MCP tools, security and index; `CLAUDE.md` pointers.
  Done in S11.
