# Capture from anywhere: build plan

Plan for proposal revision 6 (claude.ai artifact `Cdr6QADdRk6NwWVFW9JAkz`). The test list is
`docs/plans/capture-from-anywhere-criteria.md`. Branch `feat/capture-from-anywhere`, cut from main at
2.8.0 (`cc68c57`, includes PR #216 company workspaces and forced row security).

Ground rules this plan keeps (CLAUDE.md): one implementation per operation in a `services` module and
two adapters; MCP tools are additive public API; PostgreSQL and NATS only, no new store or queue; no
code comments or docstrings (`tests/test_no_comments.py`, `ui/tests/no-comments.test.mjs`); a
license check for every new dependency (the plan adds none to the Python package or the main UI);
every new core table goes into `_migrate_postgres`'s `required` map in the same change.

---

## 1. Architecture

### 1.1 Where each piece lives

| Piece | Location | Notes |
|---|---|---|
| Capture extension (server) | `extensions/capture/` (`pyproject.toml`, entry point `capture = "pheasant_capture.plugin:extension"`, package `src/pheasant_capture/`) | Mirrors `extensions/workplace`: `plugin.py`, `permissions.py` (`HTTP`, `MCP`), `schema.py` (`MIGRATIONS`), `http.py`, `mcp.py`, `service.py` (captures), `trail.py`, `gates.py`, `sessions.py`, `agent_log.py`, `rescue.py`, `telemetry.py`, `activity.py`, `connector.py`, `benchmark.py`, `skills/pheasant-research-log/SKILL.md` |
| Capture UI contribution | `extensions/capture/ui/` (`extension.tsx` satisfying `UiExtension`, `CapturesPage.tsx`, `TrailPage.tsx`, `TrailSettings.tsx`, `AgentResearchPage.tsx`, `CaptureTelemetryPanel.tsx`, `api.ts`) | Lazy routes, so the main bundle does not grow (CAP-PERF-3) |
| Browser extension | `extensions/capture/browser/` with `manifest.chromium.json`, `manifest.firefox.json`, `src/` (`background.ts`, `content.ts`, `panel.tsx`, `auth.ts`, `highlights.ts`, `trail.ts`, `gate0.ts`, `gate1.ts`, `rescue.ts`, `spool.ts`), `build.mjs` (uses `vite` from `ui/node_modules`, no new package), `tests/` (node tests + Playwright) | Out of the main UI build; `ui/tests/no-comments.test.mjs` `SCOPE` widened to `extensions/[^/]+/browser/` |
| Claude Code / Cowork plugin | `extensions/capture/plugin/pheasant-kb/` (`.claude-plugin/plugin.json`, `.mcp.json`, `hooks/hooks.json`, `scripts/log-event`, `skills/`), plus `.claude-plugin/marketplace.json` at the repo root pointing at it | Skills are byte copies of `.agents/skills/pheasant-{retrieval,ingest,compose}` plus `pheasant-research-log`; a test asserts byte equality, so the copies cannot drift |
| Core: default KB and `private` | `src/pheasant/services/default_kb.py`, `src/pheasant/services/visibility.py`, `src/pheasant/persistence/private_scope.py`, changes to `services/knowledge_bases.py` (`VISIBILITIES += "private"`), `services/kb_access.py`, `services/kb_scope.visible`, `persistence/workspace_rls.py`, `persistence/workspace_scope.prelude_sql` | Core, because every upload route and every read surface must honour them |
| Core: extension OAuth clients | `src/pheasant/api/auth.py` (`RegionOAuthProvider`), `src/pheasant/services/identity.py`, `src/pheasant/security/identity.py` (`EXTENSION_OAUTH = "extension_oauth"`, added to `is_person`), `config/identity.py` (`EntraSettings.extension_clients: list[str]`) | Nested field on an existing section, so no rule-11 triple |
| Core: composed KB read path | `api/knowledge_base_routes.KnowledgeBaseBinding._check`, `services/inventory.py`, `services/inventory_detail.py`, `services/source_browser.py`, `services/graph_views.py`, `services/fluid_cut_views.py`, `assistant/inventory.py`, `services/kb_scope.resolve` | No new module; route the existing reads through `fluid_cut.cut_for` |
| Core: unreadable reasons + rescued pages | `sync/health.py` (reason codes), `sync/web_connector.py` (record status, read `rescued_pages` before fetching), `persistence/rescued_pages.py` | The rescue job itself lives in the extension, fed by the change feed |
| Core: extension hooks (additive, `API_VERSION` stays 1) | `src/pheasant/extensions.py`: `Extension.hit_annotations` (adds `origin` and capture fields to hits and citations), `Extension.search_arms` (the trail arm for `include_trail`), `Extension.private_tables` (extension tables carrying a `principal` column for the principal policy) | Each validated in `installed_extensions()` and tested in `tests/test_extensions.py` |
| Builder canvas | `ui/src/pages/builderLayout.ts` (tidy tree, in-house), `ui/src/pages/builderLinks.tsx` (one SVG renderer), `builderCanvasGeometry.ts`, `builderViewport.tsx`, `KnowledgeBuilder.tsx`, `knowledgeBuilder.css`; `builderBranchPath.ts` deleted | |

### 1.2 Reuse, per REUSE clause

| Clause | Existing code reused |
|---|---|
| Receipts (CAP-API-2, F-API-1, P-API-3) | `services/ingestion.submit` + `persistence/receipts.py` (`receipt_ledger`), `SubmissionItem.idempotency_key`, `services/size_guard.require_room` (507) |
| Ask now (CAP-UI-3) | `services/attachments.py` (receipt ids as `attachments` on `/assistant/chat`) |
| Guard (CAP-PRIV-3, R-SAFE-1, A-PRIV-1) | `services/ingestion._blocking_scanner`, `security/content_guard.Scanner`, the sync's `sync/content_guard_pass.py` |
| Sign-in (K-REUSE-1, S-AUTH-*) | `api/auth.RegionOAuthProvider` (the MCP OAuth server), `services/identity.py`, `/auth/keys` personal keys, `security/entra`, `services/offboarding.disable_person`, `security.entra.account_check_minutes` |
| Visibility (K-REUSE-1) | `knowledge_base_lifecycle.visibility`, `services/kb_access.set_access`, `services/audit.record`, `persistence/workspace_rls._policy/_role/_triggers` |
| Item marks | `artifacts.acl` for display; enforcement through the same fill triggers `workspace_rls._triggers` already installs |
| Linking onward (K-MCP-2, K-UI-3) | `services/fluid.py` plan/apply, `/scope-plans`, `/scopes/{id}/explain`, `services/fluid_cut.resolve` |
| Trail store (P-REUSE-1, A-REUSE-1) | Extension migrations (`persistence/extension_migrations.migrate_extensions`), Postgres only |
| Folder collector | `sync/watcher.WatcherService` (gains an `on_change` callback; default keeps dispatching syncs) run by a local `pheasant capture watch` command (`Extension.commands`) |
| Signals (Gate 2) | `telemetry/interactions` ledger, `services/gaps.py`, `services/watches.py`, `graph/entity_registry.py`, the region embedder (`search/vector_indexer`) |
| Snapshots | `ingestion/media.MediaStore` (as `extensions/gtm/src/pheasant_gtm/web_archive.py` does) |
| Rescue (R-REUSE-1) | `sync_events` unreadable items (`sync/health.current_failures`), `sync/change_feed.Runner` consumer, `sync/zip_archive.py` for the export ZIP, `sync/web_adapters.py` for export recipes |
| Activity / telemetry | `Extension.activity` (`services/activity.py`), `Extension.telemetry` (`services/telemetry_status.py`) |
| Composed KBs (B-REUSE-1) | `services/fluid_cut.cut_for/overview/documents/search`, `fluid_cut_views`, `/scopes/{id}/explain`, `builderViewport.tsx` |

### 1.3 Tables and migrations

Core tables (in `persistence/schema.py` `CORE_SCHEMA` **and** `state_store._migrate_postgres`'s `required` map, same change, per the trap):

| Table | Columns (key ones) | `required` entry |
|---|---|---|
| `person_defaults` | `principal`, `workspace_id`, `default_kb`, `updated_at`, PK (`workspace_id`, `principal`) | `"person_defaults": "default_kb"` |
| `private_scopes` | `kb_id`, `source_id`, `path_prefix`, `owner_principal`, `created_at`; PK (`source_id`, `path_prefix`) | `"private_scopes": "owner_principal"` |
| `rescued_pages` | `kb_id`, `source_id`, `url`, `sha256`, `media_key`, `rescuer`, `job_id`, `created_at` | `"rescued_pages": "job_id"` |
| new column `private_owner TEXT NULL` on every `SOURCE_SCOPED` table and `chunks_fts` partitions | added by a guarded `ALTER` in `workspace_rls._scope_columns`, filled by the existing insert triggers | `"chunks": "private_owner"` (the newest column) |

Extension tables (in `pheasant_capture/schema.py` `MIGRATIONS`, revisioned through `pheasant_schema_meta` key `extension:capture`; these do not use the `required` map, so a new table is a new revision, never an edit of revision 1):

`capture_items`, `capture_highlights`, `trail_events` (`kind` in visit, file, download, link, agent_read, question, agent_search, agent_fetch, session; unique (`principal`, `idempotency_key`)), `trail_sessions`, `trail_settings`, `browser_jobs`. Every one carries `principal` and `workspace_id` and is declared in `Extension.private_tables`.

### 1.4 The private policy (K-PRIV-3)

A second, **restrictive** policy `pheasant_private` beside PR #216's `pheasant_workspace`:

```
USING (private_owner IS NULL
       OR private_owner = current_setting('pheasant.principal', true)
       OR current_setting('pheasant.system', true) = 'on')
```

(`principal = …` instead of `private_owner` on the extension's trail tables, which are always private.)
`workspace_scope.prelude_sql` sets `pheasant.principal` from the bound identity and `pheasant.system`
to `on` only when no request identity is bound (indexer, scheduler, sync child); it must also set the
`pheasant_app` role whenever an identity is bound, not only when the scope is not `*`, or a pooled
read would skip both policies. No Admin role gets `system`. A `private` KB marks all its sources in
`private_scopes`; an item or folder mark is a path prefix; the fill trigger stamps `private_owner` on
insert; make-shared deletes the scope row and clears the column in batches. `private` refuses to be
set when `storage.row_security` is off (`PRIVATE_NEEDS_ROW_SECURITY`).

### 1.5 Surfaces

HTTP (extension routes, all classified in `permissions.HTTP`): `POST/GET /captures`, `GET/PATCH/DELETE /captures/{id}`, `POST /captures/{id}/highlights`, `POST /trail/events`, `POST /trail/agent-events`, `GET /trail`, `GET /trail/sessions`, `POST /trail/{id}/remove`, `DELETE /trail`, `GET/PUT /trail/settings`, `GET/DELETE /agent-searches`, `GET /me/browser-jobs`, `POST /browser-jobs/{id}/items`, `POST /browser-jobs/{id}/archive`.
HTTP (core): `GET/PUT /me/default-knowledge-base`, `PATCH /knowledge-bases/{id}` (`visibility`), `PATCH /documents/private` (folder or item mark).

MCP (extension, all in `permissions.MCP`, `agent` profile via `mcp_profiles`, and `/mcp/capture`): `capture_page`, `list_captures`, `get_capture`, `add_page`, `trail_note`, `list_trail`, `remove_from_trail`, `forget_trail`, `trail_settings`, `log_agent_search`, `prior_searches`, `agent_searches`, `list_browser_jobs`, `describe_browser_job`.
MCP (core, added to `AGENT_CORE_TOOLS`): `default_knowledge_base`, `set_visibility`; `search_context` gains `include_trail` (default false, payload unchanged when false).

UI routes: `/captures`, `/trail`, `/agent-research` (from `extensions/capture/ui`), Admin tab "Capture" and Telemetry rows through `Extension.telemetry`.

---

## 2. Slices

Executors: **Opus** = Opus 5.5, low effort (design-heavy server or security). **Haiku** = Haiku 5.5, high effort (mechanical UI, tests, docs).

Common verification for every slice (run from the worktree):

```bash
ruff check src tests extensions && ruff format --check src tests extensions
PHEASANT_TEST_POSTGRES_DSN=postgresql://pheasant:test@127.0.0.1:55432/pheasant \
PHEASANT_TEST_NATS_URL=nats://127.0.0.1:14222 PHEASANT_REQUIRE_PG_TEXTSEARCH=1 \
python -m pytest -q -n 4 --dist loadfile <slice tests> tests/test_no_comments.py \
  tests/test_service_layering.py tests/test_surface_conformance.py tests/test_extensions.py
cd ui && npm test && PHEASANT_BUNDLE_BUDGET_KB=250 npm run build
```

About 24 tests fail on Windows on main too; compare against main in a separate worktree before chasing one.

### S1. Composed KBs: reproduce the creation failure locally, then fix the read path (Opus)

**Reproduce first.** On the capture stack (section 4), not the user's `pheasant-kb` stack:
1. Create two origin KBs with a few documents each (`create_knowledge_base` placement pool, `submit_documents`).
2. Sign in three ways, each in its own browser profile driven by Playwright: local account (`pheasant` local-account enroll, `/auth/local/login`), shared token (`/run/pheasant/secrets/api-token`), and Entra through a local OIDC issuer (the fake issuer and JWKS used by `tests/test_entra_identity.py`, served by a small fixture app on 127.0.0.1).
3. In each: Builder, compose a KB from both origins, Save (`POST /scope-plans`, then `/scope-plans/{id}/apply`). Record every response's status and body with `page.on("response")`, plus the `/auth/me` identity and whether the page showed "Shared-token workspace".
4. Open the new KB in Ask; record `/overview`, `/sources`, `/documents`, `/taxonomy`, `/graph/*`, `/search`, `/assistant/chat` statuses with the `x-pheasant-knowledge-base` header.

Hypotheses to confirm or kill, in order: (a) `ui/src/api/client.ts` sends a stored API token as `Authorization` beside a local session, so the Builder acts as `shared-token` while the header shows the local account, and the composition is owned by the wrong actor; (b) `kb_scope.resolve`'s local-account check refuses a composition missing from `allowed_kbs`; (c) `fluid.builder_context` raises a `ValueError` that `/scope-plans` turns into a bare 400; (d) `KnowledgeBaseBinding._check` applies `_UNSCOPED`/`_TAXONOMY` refusals to virtual KBs; (e) `inventory_detail`, `source_browser` and the source listing never call `fluid_cut.cut_for`, so they reach `refuse_native`. Write each confirmed cause as a failing test before fixing it.

**Fix.** Every read listed in C-API-1 goes through `fluid_cut.cut_for` before native resolution; only writes raise `ReadOnlyComposition`. `fluid_cut_views.overview` returns `kind: "composed"`, origins, selectors, file count, revision and digest. A local account's allowed KBs include compositions whose actor is that account (checked in `kb_scope.resolve`, never by `replace_allowed_kbs`, which revokes credentials). Builder save failures become named `ServiceError`s. `assistant/inventory.py` answers "what's part of this KB" from `/scopes/{id}/explain`. `explain_composition` already exists; `list_documents`, `search_context`, `ask_knowledge_base` get conformance cases.

Files: `api/knowledge_base_routes.py`, `api/fluid_routes.py`, `services/{inventory,inventory_detail,source_browser,graph_views,fluid_cut_views,kb_scope,fluid}.py`, `assistant/inventory.py`, `ui/src/api/client.ts` (if (a) holds).
Closes: C-API-1, C-API-2, C-API-3, C-MCP-1; server half of O15.
Tests: `tests/test_composed_kb_reads.py` (every route x three sign-ins, real Postgres), cases in `tests/test_surface_conformance.py`, `tests/test_local_account.py` addition.
Verify: the common block plus `pytest tests/test_composed_kb_reads.py tests/test_fluid_*.py tests/test_local_account.py tests/test_entra_identity.py`.

### S2. Composed KBs in the UI, and errors that look like errors (Haiku)

Sources shows "Composed from" (origins, selectors, file count, revision, Open in Builder), Add hidden for a composed KB; every polled panel (`SourceRail`, overview, jobs tray, ingest monitor) renders the server's error on a 4xx and stops polling it. End-to-end browser test: build a composed KB from two origins, open in Ask, ask, search, open the graph, under each sign-in.
Files: `ui/src/components/SourceRail.tsx`, `ui/src/pages/SourcesPage.tsx`, the shared query hook in `ui/src/api/`, `tests/test_composed_kb_browser.py`, `.github/workflows/ci.yml` (add the file to the `mcp-app-browser` job's pytest list; keep `tests/test_workflow_coverage.py` green).
Closes: C-UI-1, C-UI-2, C-TEST-1; O15.
Tests: `ui/tests/composed-kb.test.mjs`, `tests/test_composed_kb_browser.py` (Playwright, Chromium, built UI).
Verify: `cd ui && npm run build && cd .. && pytest tests/test_composed_kb_browser.py -q`.

### S3. Knowledge Builder canvas: tidy layout, one link renderer, full-page chrome (Opus)

In-house Reingold-Tilford layout in canvas coordinates (fixed card size, 12 px siblings, 28 px subtrees, 120 px levels; dragged cards keep positions), one SVG link renderer (1.5 px with `vector-effect: non-scaling-stroke`, right angles, 8 px corners, shared trunk per parent, solid/dashed), Fit with a 48 px margin and a 50% floor, deepest level collapsed to a count past that, overview map when the tree exceeds the view. Header one row of at most 48 px with Find or ask (Ctrl K), left icon rail with hover labels and keyboard focus, zoom pill, inspector drawer that opens on selection and closes on Esc. Delete `builderBranchPath.ts` and the CSS branch borders.
Files: `ui/src/pages/builderLayout.ts`, `ui/src/pages/builderLinks.tsx`, `builderCanvasGeometry.ts`, `builderViewport.tsx`, `KnowledgeBuilder.tsx`, `knowledgeBuilder.css`, `builderTree.ts`.
Closes: B-UI-1..5, B-PERF-1, B-REUSE-1; O14.
Tests: `ui/tests/builder-layout.test.mjs` (no overlaps after Arrange on random trees; exact gaps; 1,000-card layout p95 <= 50 ms in node), `ui/tests/builder-links.test.mjs` (one path style, no curve commands), `tests/test_builder_canvas_browser.py` (1440x900: canvas share >= 85%, header <= 48 px, Fit >= 60% for 40 cards in 3 levels, frame time with 1,000 cards).
Verify: `cd ui && npm test && npm run build` (Builder chunk inside `PHEASANT_BUNDLE_BUDGET_KB`), `pytest tests/test_builder_canvas_browser.py`.

### S4. Default KB per person and `private` under forced row security (Opus)

`person_defaults`, `GET/PUT /me/default-knowledge-base` and MCP `default_knowledge_base`; `resolve_write_kb` uses it when no KB is named (every upload route: `/ingest/submit`, uploads, quick add, captures). `visibility: private` on `PATCH /knowledge-bases/{id}` and `set_visibility` (KB, folder, capture), each audited through `services/audit.record`. The restrictive policy of section 1.4 on every `SOURCE_SCOPED` table, `chunks_fts` and its partitions, plus metadata-only reads for Admins (name, owner, size, usage, created). Leaks outside Postgres closed: vector hits (Lance and the resident matrix) re-admitted by one `= ANY(chunk_ids)` read under the caller's policy before they leave the arm; `graph_nodes_fts` (unpolicied today) filtered through `graph_nodes`; MediaStore reads go through the artifact row; `pheasant export` and `export_source` run with no `system` bypass; answer reuse, source guides, entity cards and composition digests keyed or filtered per principal. Owner disabled (`offboarding.disable_person`) freezes the KB; the scheduler beat purges after `knowledge_bases.private_retention_days` (30) through the existing purge path, unless restored or shared. Admin suspend/delete is audited and the owner gets a watch notice.
Files: `services/default_kb.py`, `services/visibility.py`, `persistence/private_scope.py`, `persistence/{schema,state_store,workspace_rls,workspace_scope}.py`, `services/{knowledge_bases,kb_access,kb_scope,ingestion,offboarding,source_export}.py`, `search/{vector_scope,vector_resident,graph_search}.py`, `config/knowledge_bases.py`, `api/knowledge_base_routes.py`, `mcp_server/team_tools.py`, `mcp_server/profiles.py`, `docs/how-to/team-ready.md`.
Closes: K-API-1, K-API-2, K-MCP-1, K-PRIV-1..4, K-REUSE-1, K-PERF-2; O12 (local part).
Tests: `tests/test_private_visibility.py` (owner, other person, Admin, shared token over search, answer, graph walk and slice, Builder resolution, `export_source`, Parquet export, artifact records, `read_document`, `/documents/raw`, every Admin route: Admins get metadata and no content), `tests/test_private_table_coverage.py` (every table with `source_id`, `artifact_id` or `chunk_id` is policied or listed as metadata-only), `tests/test_private_vectors.py`, `tests/test_default_kb.py`, a K-PERF-2 test (10,000 private uploads shared, searchable by another person within 60 s). Cases in `tests/test_sync_idempotency.py` (a private source's incremental equals full) and `tests/test_workspace_isolation.py`.
Verify: the common block plus `pytest tests/test_private_*.py tests/test_default_kb.py tests/test_workspace_*.py tests/test_sync_idempotency.py`; run the policy tests once with the store connected as a non-superuser role, since superusers bypass RLS.

### S5. Verified sign-in for the extension, the plugin and the trail (Opus)

`extension_oauth`: pre-registered OAuth clients whose redirect URIs are the configured extension ids' `https://<id>.chromiumapp.org/` and Firefox's `identity.getRedirectURL()` host, listed in `security.entra.extension_clients`; dynamic registration cannot claim those hosts. Tokens minted for them carry `method=extension_oauth` and the client id; the guard refuses any `/captures`, `/trail`, `/agent-searches`, `/browser-jobs` request whose identity is not a person (`extension_oauth`, `mcp_oauth`, `entra_token`, `personal_key`) with 401, and refuses an `extension_oauth` token presented by a different client. Silent renewal uses the existing refresh tokens (`oauth_refresh_days`); offboarding revokes them (`disable_person`), so a disabled account stops within `account_check_minutes`.
Files: `api/auth.py`, `services/identity.py`, `security/identity.py`, `config/identity.py`, `telemetry/surface.py`, `docs/security.md`, `docs/how-to/attach-to-coding-agent.md`.
Closes: K-API-3, S-AUTH-1, S-AUTH-3, CAP-PRIV-1 (server half); S-AUTH-2 local half.
Tests: `tests/test_extension_oauth.py` (PKCE flow against the fake issuer, wrong client refused, shared token refused on capture routes, refresh, revoke on disable), additions to `tests/test_entra_identity.py`.
Verify: common block plus `pytest tests/test_extension_oauth.py tests/test_entra_identity.py tests/test_offboarding.py`.

### S6. `extensions/capture`: captures, receipts, guard, MCP (Opus)

Package skeleton (plugin, permissions, migrations revision 1, `SourceContribution` type `captures`: a landing document folder per KB with top folders `captures/`, `added/`, `trail/`, `agents/`), `service.capture()` building one Markdown document with front matter (url, title, captured_at, note, origin) and one section per highlight, submitted through `services.ingestion.submit` with the idempotency key `sha256(url_norm)` per KB so a re-save updates one document and keeps a version; a retry returns the same receipt; size limit 507; guard refusal returned with its detectors. The extension sends cleaned HTML (inputs, textareas, selects, forms and contenteditable removed before serialization); the server extracts text with the existing `ingestion/html_text`, so no Readability or Turndown dependency. `origin: added` needs only url and page and lands in the caller's default KB; `DELETE /captures/{id}` archives through `services/archive`. MCP tools `capture_page`, `list_captures`, `get_capture`, `add_page` on the agent profile and `/mcp/capture`. Activity rows (`Extension.activity`), the skills guide (`Extension.skills`), the telemetry row (count, failures, p95).
Files: `extensions/capture/**` (server), `pyproject` install line in `.github/workflows/ci.yml` and `Dockerfile` build arg docs, `docs/reference/http-api.md`, `docs/mcp_tools.md`.
Closes: CAP-API-1, CAP-API-2, CAP-API-4, CAP-MCP-1, CAP-MCP-3, CAP-EXT-1, CAP-EXT-2, CAP-EXT-3 (server), CAP-PRIV-2, CAP-PRIV-3, F-API-1, F-API-2 (listing), F-MCP-1.
Tests: `extensions/capture/tests/` is not collected by the root suite, so tests go in `tests/test_capture_*.py` like `tests/test_workplace.py`: `test_capture_api.py` (receipt identity on retry, re-save is one document, 507, guard refusal text, default KB, private mark), `test_capture_surfaces.py` (HTTP and MCP identical results and refusals), `test_capture_extension.py` (every contribution; GTM and workplace still load beside it).
Verify: `pip install -e ./extensions/capture` then the common block plus `pytest tests/test_capture_*.py tests/test_workplace.py tests/test_gtm_profiles.py`.

### S7. Highlights retrieved and cited (Opus)

`Extension.hit_annotations` adds `origin` (`highlight`, `added`, `trail`, `capture`) and the capture's url, note and time to search hits and answer citations, read from `capture_highlights`/`capture_items` by chunk id in one query; no ranking change (F-API-2 "no boost"). Highlight chunks are anchored by W3C text-quote selectors and re-anchored on re-save (exact, then prefix/suffix, then fuzzy within the section). Captures link to entities through the ordinary entity pass. Chat labels: "your highlight", "you added this", "you read this on <day>".
Files: `src/pheasant/extensions.py`, `services/retrieval.py`, `assistant/chat.py` (`_citation_origin`), `pheasant_capture/highlights.py`, `ui/src/chat/trustModel.ts` label map.
Closes: CAP-API-3, CAP-MCP-2, F-API-2 (hits), P-API-5 (hit shape); O2, O3, O4 (server side).
Tests: `tests/test_capture_highlights.py` (questions written from highlights retrieve them top 5; re-anchoring after edits >= 95% on a fixture set; golden-set recall@10 unchanged with captures indexed, SciFact subset), cases in `tests/test_surface_conformance.py`.
Verify: common block plus `pytest tests/test_capture_highlights.py`.

### S8. Browser extension: save, star, highlights, first run (Haiku)

MV3 for Chromium (service worker) and Firefox (event page, `browser_specific_settings.gecko.id`), `"incognito": "not_allowed"`, no `cookies` permission, `identity` for `launchWebAuthFlow` with PKCE against the region, KB picker, highlight with text-quote selectors, note, Save (Ctrl+Shift+S), star (Alt+Shift+F, toolbar, context menu) with Change KB and Undo, earlier highlights and filled star on revisit (`GET /captures?url=`), "Ask now" opening Ask with the receipt attached, first-run setup (sign in, pick or create default KB, private or shared, what uploads), an offline spool in `chrome.storage.local` keyed by idempotency key.
Files: `extensions/capture/browser/**`, `ui/tests/no-comments.test.mjs` scope.
Closes: CAP-UI-1, CAP-PRIV-4, F-UI-1, K-UI-1 (extension), CAP-UI-3 (Ask now), CAP-PRIV-1 (client half).
Tests: `extensions/capture/browser/tests/*.test.mjs` (manifest keys, selectors, form stripping, spool replay never doubles), `tests/test_capture_browser.py` (Playwright Chromium with `--load-extension` against an in-process region: save, star, revisit, offline retry).
Verify: `node extensions/capture/browser/build.mjs && node --test extensions/capture/browser/tests && pytest tests/test_capture_browser.py`. Firefox: load `dist/firefox` in `about:debugging` by hand.

### S9. Trail: events, four gates, sessions, settings, deletes (Opus)

`POST /trail/events` (batches <= 500, origin client checked, Gate 0 before storage), Gate 1 on the device (S12 wires the collector), Gate 2 (title, headings, key terms against KB documents, canonical entities, open gaps, watched questions, recent questions; region embedder) and Gate 3 (URL or content hash already held, near-duplicate merge, content guard), sessions split on 3 minutes idle or topic shift and filed under `trail/<date>/<session>/`, uploads through the S6 capture path with origin `trail`, `remove`, `DELETE /trail` by site, time range or all with what was deleted (rows, chunks, vectors, graph edges within 60 s through `services/archive`), settings with audit, 14-day retention on the beat, `include_trail` through `Extension.search_arms` (caller's unkept trail, never another's), `trail_note` and the trail MCP tools, `pheasant capture watch` (local `WatcherService` in trail mode posting with a personal key), GTM: company pages resolve through the entity registry's `company_id`, GTM research reports its fetches as agent reads.
Files: `pheasant_capture/{trail,gates,sessions,watch}.py`, `sync/watcher.py` (`on_change`), `extensions/gtm/src/pheasant_gtm/workflow.py` (report reads), migrations revision 2.
Closes: P-API-1..5, P-MCP-1..3, P-EXT-1, P-EXT-2, P-EXT-3 (server), P-PRIV-1, P-PRIV-3 (server), P-PRIV-4, P-REUSE-1; O5, O6, O8 (server side).
Tests: `tests/test_trail_api.py`, `tests/test_trail_gates.py` (fixture browsing replay with labels), `tests/test_trail_privacy.py` (collectors off by default in local and company workspaces, never-collect dropped before storage, another person and an Admin read nothing, delete-by-site under 60 s), `tests/test_trail_watch.py`, `tests/test_gtm_trail.py`.
Verify: common block plus `pytest tests/test_trail_*.py tests/test_gtm_*.py -q`.

### S10. Agent search log and the `pheasant-kb` plugin (Opus)

`POST /trail/agent-events` (search, fetch, session events, idempotency key per event), `GET/DELETE /agent-searches` with the A-API-2 filters, MCP `log_agent_search`, `prior_searches` (p95 <= 200 ms at 100,000 rows: trigram-free, an index on (`principal`, `query_norm`) plus pg_textsearch over `query_text`), `agent_searches`; queries masked by the content guard before storage; prompts stored only when a repo's `.pheasant-kb` says `log_prompts: true`. The plugin: `plugin.json` with `userConfig` (`region_url`, `personal_key` sensitive), `.mcp.json` to `${region_url}/mcp` with OAuth, `hooks/hooks.json` (`PostToolUse` matcher from the proposal, `mcp_tool` hook first, async `command` fallback), `scripts/log-event` (POSIX sh and curl, spool under the plugin data directory, replay with idempotency keys), skills. GTM search queries reported under their run.
Files: `pheasant_capture/agent_log.py`, `extensions/capture/plugin/pheasant-kb/**`, `.claude-plugin/marketplace.json`, migrations revision 3.
Closes: A-API-1, A-API-2, A-MCP-1..3, A-PLUG-1..4, A-EXT-1, A-PRIV-1, A-REUSE-1, S-AUTH-2 (plugin half); O10 (local part).
Tests: `tests/test_agent_log.py`, `tests/test_capture_plugin.py` (`claude plugin validate` when the CLI is on PATH, else a JSON-schema check; skills byte-identical to `.agents/skills`; no top-level `bin/`; spool replay after a 24 h outage loses and doubles nothing).
Verify: common block plus `pytest tests/test_agent_log.py tests/test_capture_plugin.py`; by hand: `claude plugin validate extensions/capture/plugin/pheasant-kb`, `claude plugin marketplace add ./` then install at user scope against the capture stack.

### S11. Sync rescue (Opus)

Core: the web connector records each unreadable item's reason (`http_401`, `http_403`, `sign_in_page`, `script_shell`) in `sync_events` details; before fetching, it serves URLs present in `rescued_pages` for an open job, so rescued text enters the ordinary sync pipeline and checkpoint. Extension: a change-feed consumer opens a browser job (source, site, URL list) per sign-in failure; `GET /me/browser-jobs` (jobs the caller may rescue, by read access to the source); `POST /browser-jobs/{id}/items` and `/archive` with a single-use token bound to person, job and URL list, 30-minute expiry, other URLs refused; ZIP through `sync/zip_archive`; rescued items private to the rescuer until checked when the KB is shared (S4 item mark); every job audited; source health "34 of 36 pages read by <name>'s browser at 22:15". Extension client: `optional_host_permissions` requested on click for the one origin and removed at the end, GET only, no cross-host redirect, at most 4 pages in flight and one background tab; export fallback with `pageCapture` (Chromium) or a recipe beside `sync/web_adapters.py`.
Files: `sync/{health,web_connector}.py`, `persistence/rescued_pages.py`, `pheasant_capture/rescue.py`, `extensions/capture/browser/src/rescue.ts`, migrations revision 4.
Closes: R-API-1..3, R-MCP-1, R-EXT-1..3, R-PERF-2, R-SAFE-1, R-REUSE-1; O13.
Tests: `tests/test_sync_rescue.py` (a local sign-in-only site and a script-shell site served by a fixture app; jobs opened for 100% of sign-in failures; token reuse, expiry, foreign URL refused), cases in `tests/test_sync_idempotency.py` (a rescued pass then an incremental equals full), `tests/test_capture_browser.py` rescue case.
Verify: common block plus `pytest tests/test_sync_rescue.py tests/test_sync_idempotency.py tests/test_capture_browser.py`.

### S12. Workspace UI: Captures, Trail, Agent research, marks (Haiku)

Captures page (recent captures with highlights and notes, Added filter, opens the document viewer with highlights drawn as a second highlight style beside `ui/src/browser/passage.ts`), Trail page (by session, Remove, Make private, Not work, Never this site, Open in Builder, the reasons), passive-collection settings (one switch per collector, folders, never-collect presets, schedule, pause, retention, export, wipe), Agent research page with filters and delete, lock/shared marks with one-click Make shared / Make private on KBs, folders and captures, Open in Builder from any upload, session or site folder (a composition with that selector), "Needs your browser" on Sources, the job in Activity, "Seen in" on kept links, trail citations labelled with the day, extension icon states (off, noticing, paused) with one-click Pause and Not work, Telemetry rows for capture and plugin (event rate, spool size, failures).
Files: `extensions/capture/ui/**`, `extensions/capture/browser/src/{panel.tsx,trail.ts}`, `ui/src/pages/SourcesPage.tsx`, `ui/src/browser/*`.
Closes: CAP-UI-2, CAP-UI-4, F-UI-2, A-UI-1, A-UI-2, P-UI-1..4, P-EXT-4, P-PRIV-2, K-UI-2, K-UI-3, R-UI-1..3, CAP-PERF-3.
Tests: `ui/tests/captures.test.mjs`, `ui/tests/trail.test.mjs`, `ui/tests/extension-contract.test.mjs` (GTM, workplace and capture load together), browser cases in `tests/test_capture_browser.py`.
Verify: `cd ui && npm test && PHEASANT_BUNDLE_BUDGET_KB=250 npm run build` (main chunk unchanged), the browser tests.

### S13. Benchmarks, CI and docs (Haiku)

Benchmarks under `benchmarks/` (specs as JSON beside the existing ones, runner `python -m pheasant_capture.benchmark`): O1 (click to receipt, receipt to searchable for pages < 1 MB), 10,000 captures plus 50,000 highlights search p95 (<= +5%), O7 (1,000-page browsing replay, 10,000-file folder: event write p95, gates p95, extension CPU and page-load cost from Playwright traces), 100,000 trail events and 100,000 logged searches (search p95, `prior_searches` p95), O9/O10 (500 agent tool calls with and without the hook, 1,000 added pages), O13 (100-page sign-in-only site, 50-page script-shell site), and a load profile for K-PERF-1 (50 people x 200 pages a day) that runs against any region URL. A CI job `capture-benchmarks` on the laptop-sized runner publishing measured beside target; the labelled two-week replay format and its scorer for P-PERF-3. Docs: `docs/how-to/capture.md`, `docs/how-to/trail.md`, `docs/how-to/agent-research-plugin.md`, `docs/configuration.md` (new nested fields), `docs/security.md` (private, extension sign-in), CLAUDE.md section 5 entry.
Closes: CAP-PERF-1, CAP-PERF-2, P-PERF-1, P-PERF-2, P-PERF-3 (tooling), A-PERF-1, A-PERF-2, R-PERF-1, K-PERF-1 (tooling); O1, O7, O9 (laptop numbers).
Tests: `tests/test_capture_benchmark.py` (each runner runs on a tiny corpus and emits the declared fields), `tests/test_workflow_coverage.py` kept green with the new job.
Verify: `python -m pheasant_capture.benchmark --suite all --scale small`, then the CI job.

Dependency order: S1 -> S2; S3 independent; S4 -> S5 -> S6 -> S7 -> S8; S6 -> S9 -> S10; S6 + S4 -> S11; S7..S11 -> S12 -> S13.

---

## 3. Criteria table

Assigned IDs for unlabelled bullets: **CAP-API-1** routes exist and are in the HTTP reference; **CAP-API-2** one receipt, retry returns it; **CAP-API-3** highlight hits carry origin, url, note, time; **CAP-API-4** 507 over the limit. **CAP-MCP-1** `capture_page`; **CAP-MCP-2** `list_captures`/`get_capture`, highlight hits in `search_context`; **CAP-MCP-3** agent profile and `/mcp/capture` with permissions. **CAP-UI-1** browser extension; **CAP-UI-2** Captures page; **CAP-UI-3** "your highlight" label and Ask now; **CAP-UI-4** Activity. **CAP-PERF-1** O1 benchmark in CI; **CAP-PERF-2** search p95 with 10k captures / 50k highlights; **CAP-PERF-3** main bundle unchanged. **CAP-EXT-1** shipped on the extension protocol; **CAP-EXT-2** contribution tests, GTM and workplace load; **CAP-EXT-3** Telemetry row. **CAP-PRIV-1** region only, Entra, other ids refused; **CAP-PRIV-2** default KB visibility, mark private; **CAP-PRIV-3** guard refusal shown; **CAP-PRIV-4** no password or form reads.

Where: **L** passes locally, **P** partly locally (the rest needs Azure, a real tenant, Firefox by hand, or real usage), **A** only on Azure.

| ID | Slice | Where | ID | Slice | Where | ID | Slice | Where |
|---|---|---|---|---|---|---|---|---|
| CAP-API-1 | S6 | L | P-API-1 | S9 | L | K-API-1 | S4 | L |
| CAP-API-2 | S6 | L | P-API-2 | S9 | L | K-API-2 | S4 | L |
| CAP-API-3 | S7 | L | P-API-3 | S9 | L | K-API-3 | S5 | L |
| CAP-API-4 | S6 | L | P-API-4 | S9 | L | K-MCP-1 | S4 | L |
| CAP-MCP-1 | S6 | L | P-API-5 | S7, S9 | L | K-MCP-2 | S1, S9 | L |
| CAP-MCP-2 | S7 | L | P-MCP-1 | S9 | L | K-UI-1 | S8, S10 | P |
| CAP-MCP-3 | S6 | L | P-MCP-2 | S9 | L | K-UI-2 | S12 | L |
| CAP-UI-1 | S8 | P | P-MCP-3 | S9 | L | K-UI-3 | S12 | L |
| CAP-UI-2 | S12 | L | P-UI-1 | S12 | L | S-AUTH-1 | S5, S8 | P |
| CAP-UI-3 | S7, S8 | L | P-UI-2 | S12 | L | S-AUTH-2 | S5, S10 | P |
| CAP-UI-4 | S12 | L | P-UI-3 | S12 | L | S-AUTH-3 | S5 | P |
| CAP-PERF-1 | S13 | L | P-UI-4 | S12 | L | K-PERF-1 | S13 | A |
| CAP-PERF-2 | S13 | L | P-PERF-1 | S13 | L | K-PERF-2 | S4 | L |
| CAP-PERF-3 | S12 | L | P-PERF-2 | S13 | L | K-PRIV-1 | S4 | L |
| CAP-EXT-1 | S6 | L | P-PERF-3 | S13 | P | K-PRIV-2 | S4 | L |
| CAP-EXT-2 | S6 | L | P-EXT-1 | S9 | L | K-PRIV-3 | S4 | L |
| CAP-EXT-3 | S6, S12 | L | P-EXT-2 | S9 | L | K-PRIV-4 | S4 | L |
| CAP-PRIV-1 | S5, S8 | P | P-EXT-3 | S9 | P | K-REUSE-1 | S4 | L |
| CAP-PRIV-2 | S6 | L | P-EXT-4 | S12 | L | R-API-1 | S11 | L |
| CAP-PRIV-3 | S6 | L | P-PRIV-1 | S9 | L | R-API-2 | S11 | L |
| CAP-PRIV-4 | S8 | L | P-PRIV-2 | S12 | L | R-API-3 | S11 | L |
| F-API-1 | S6 | L | P-PRIV-3 | S9, S12 | L | R-MCP-1 | S11 | L |
| F-API-2 | S6, S7 | L | P-PRIV-4 | S9 | L | R-UI-1 | S12 | L |
| A-API-1 | S10 | L | P-REUSE-1 | S9 | L | R-UI-2 | S12 | L |
| A-API-2 | S10 | L | B-UI-1 | S3 | L | R-UI-3 | S12 | L |
| F-MCP-1 | S6 | L | B-UI-2 | S3 | L | R-EXT-1 | S11 | P |
| A-MCP-1 | S10 | L | B-UI-3 | S3 | L | R-EXT-2 | S11 | L |
| A-MCP-2 | S10 | L | B-UI-4 | S3 | L | R-EXT-3 | S11 | P |
| A-MCP-3 | S10 | L | B-UI-5 | S3 | L | R-PERF-1 | S13 | L |
| F-UI-1 | S8 | L | B-PERF-1 | S3 | L | R-PERF-2 | S11 | L |
| F-UI-2 | S12 | L | B-REUSE-1 | S3 | L | R-SAFE-1 | S11 | L |
| A-UI-1 | S12 | L | C-API-1 | S1 | L | R-REUSE-1 | S11 | L |
| A-UI-2 | S12 | L | C-API-2 | S1 | L | O1 | S6, S13 | P |
| A-PLUG-1 | S10 | P | C-API-3 | S1 | L | O2 | S7 | L |
| A-PLUG-2 | S10 | L | C-MCP-1 | S1 | L | O3 | S6, S7, S8 | L |
| A-PLUG-3 | S10 | P | C-UI-1 | S2 | L | O4 | S7, S8 | L |
| A-PLUG-4 | S10 | L | C-UI-2 | S2 | L | O5 | S9, S13 | P |
| A-PERF-1 | S13 | L | C-TEST-1 | S2 | L | O6 | S9 | L |
| A-PERF-2 | S13 | L | O7 | S13 | L | O8 | S9, S13 | P |
| A-EXT-1 | S10 | L | O9 | S6, S13 | L | O10 | S10, S13 | P |
| A-PRIV-1 | S10 | L | O11 | S5, S8, S10 | P | O12 | S4, S13 | P |
| A-REUSE-1 | S10 | L | O13 | S11, S13 | L | O14 | S3 | L |
| | | | O15 | S1, S2 | L | | | |

Why the P and A rows are not local: CAP-UI-1, R-EXT-1 (Firefox's MV3 host-permission behaviour is checked by hand; Chromium is automated); R-EXT-3 (Firefox has no `pageCapture`, so its fallback is the recipe path only); CAP-PRIV-1, K-UI-1, S-AUTH-1, S-AUTH-3 (locally the Entra code path runs against a fake issuer; real-tenant assignment, `allowed_roles` and `accountEnabled` through Graph need the Azure tenant); S-AUTH-2, A-PLUG-1, A-PLUG-3 (Claude Code cloud sessions and Cowork cloud tasks need a region reachable over public HTTPS; Cowork's Customize -> Plugins install is checked by hand); P-EXT-3 (the harness runs in the Azure kit, `harness.tf`); P-PERF-3 (needs a labelled two-week browsing set that does not exist yet); K-PERF-1 (states "against an Azure region"). Objectives: O1's 800 ms is "browser in the same Azure geography"; O5 and O8 need real use over 7 and 30 days; O10 and O11 need cloud sessions; O12's load target is K-PERF-1.

Totals: of 112 acceptance criteria, **99 local, 12 partly local, 1 Azure-only**. Of 15 objectives, **9 local, 6 partly local, 0 Azure-only**.

---

## 4. Local run

Pytest uses the existing test containers and never touches them otherwise: `unified-test-pg` (127.0.0.1:55432) and `unified-test-nats` (127.0.0.1:14222); each test clones its own database and stream, so nothing collides with other work.

The build's own stack, separate from `pheasant-kb` (8765), `pheasant-questions` (8766), `pheasant-ws` (8777), `pheasant-sync-ui` (18765) and the exited 18768/18769 containers:

```bash
cd C:/Users/esatt/OneDrive/Documents/GitHub/pheasant-kb/.claude/worktrees/capture
docker build --build-arg PHEASANT_BUILD_EXTENSIONS=gtm,workplace,capture -t pheasant:capture-dev .
# env file kept OUTSIDE the worktree (.gitignore ignores only the exact name .env):
#   C:/Users/esatt/.pheasant-capture.env with
#   OPENAI_API_KEY copied from the main checkout's .env, or empty for offline stubs
#   PHEASANT_IMAGE=pheasant:capture-dev  PHEASANT_PORT=8790  PHEASANT_WORKERS=1
docker compose -p pheasant-capture --env-file C:/Users/esatt/.pheasant-capture.env up -d
docker compose -p pheasant-capture exec api sh -c 'cat /run/pheasant/secrets/api-token'
```

UI at `http://127.0.0.1:8790`; load `extensions/capture/browser/dist/chromium` unpacked in a separate Chromium profile with the region URL set to it, and register its id in `security.entra.extension_clients` through a `compose.override` file kept untracked. Stop with `docker compose -p pheasant-capture stop`; never `down -v` and never remove a volume. If a second stack is needed, use another project name and port (8791).

---

## 5. Azure step (later; not in the PR's first pass)

Starting point: the local-only kit `examples/compose-ai-platform/export/pheasant-kb-aca-1.6.0` (never pushed; read-only now). First compare live against tfvars and confirm prod already runs a release with PR #216 and `storage.row_security: true` (the 1.6.0 template's `pheasant.yaml.tftpl` predates it and sets `defaults: flagship`, which turns it on).

What capture needs there:
- **Images**: rebuild the `-ext` api/indexer/worker images with `PHEASANT_BUILD_EXTENSIONS=gtm,workplace,capture` and push to ACR (GHCR images carry no extensions). No new container app: captures, trail and rescue run on api and indexer.
- **Entra app registration**: probably no change. The extension and the plugin authenticate against the region's own OAuth server, whose redirect URIs (`https://<id>.chromiumapp.org/`, the Firefox `extensions.allizom.org` host, `http://localhost:*` for Claude Code) are registered with the region, not Entra; Entra still returns to `<public_url>/auth/callback`, already in `identity.tf` (`redirect_uris = [... "/auth/callback"]`). Verify on a plan that nothing else is needed; if the team wants Entra-side visibility of the extension as a client, that is a separate app registration and a decision.
- **Config** (`config/pheasant.yaml.tftpl` and its tfvars): `security.entra.extension_clients` (the published extension ids), `knowledge_bases.private_retention_days`, `security.entra.account_check_minutes` > 0 with `User.Read.All` granted to the managed identity (S-AUTH-3).
- **Postgres**: the migration creates `pheasant_app` (`NOLOGIN NOBYPASSRLS`) and grants it to the server's admin user; on Flexible Server the admin is in `azure_pg_admin` (has `CREATEROLE`, not superuser), so RLS applies to it, which is what we want. The new `pheasant.principal` and `pheasant.system` settings are custom placeholders, no server parameter change.
- **Plugin and extension distribution**: the marketplace lives in the public repo; the browser extension needs a store listing or an enterprise force-install policy with a pinned id (outward-facing, the user's call).
- **Run**: `terraform plan` only, saved as `capture-<sha>.tfplan` beside the others. Apply, image push to prod and any state migration on the live region need the user's explicit yes; K-PERF-1 and the O1/O11 cloud checks run after that.

---

## 6. Risks and open decisions

Risks:
1. **Content outside Postgres escapes RLS.** LanceDB vectors, the resident matrix, `graph_nodes_fts`, MediaStore files, `/exports` Parquet and every cache (answer reuse, source guides, entity cards, composition digests) can carry private text. S4 re-admits vector hits through Postgres and adds a coverage test over every table, but each cache needs its own check; this is where K-PRIV-1 will fail first.
2. **The prelude change touches every request.** Setting the role and principal whenever an identity is bound, not only when the workspace scope is narrowed, changes the plan of every statement on flagship regions. Measure search p95 before and after (CAP-PERF-2, P-PERF-2).
3. **The composed-KB failure is not yet reproduced.** S1's hypotheses may all be wrong; the slice stays open until one is confirmed by a failing test.
4. **Firefox differences**: no `pageCapture`, event-page background, per-install `moz-extension://` origins (so extension identity rests on the OAuth client binding, not on an `Origin` header).
5. **MV3 service workers stop at idle**, so the spool and trail batching must survive restarts (storage-backed, idempotent).
6. **O1's 30 s receipt-to-searchable** depends on index lanes: captures must publish `live`, not `bulk`.
7. **CI shape is tested** (`tests/test_workflow_coverage.py`, `architecture-regression` and `benchmarks/repository-architecture-budget.json`): new routes belong in routers, new jobs need their coverage assertions updated in the same change.
8. **Proposal gaps**: P-EXT-3's "harness" means the Azure kit's harness; GTM edits must bump `runtime._PARSER_REVISION` only if parser output changes.

Open decisions for the user:
1. `private` requires `storage.row_security`; on a standalone region (off) the plan refuses it with `PRIVATE_NEEDS_ROW_SECURITY` rather than enforcing in the API. Agree?
2. Background writers (indexer, scheduler) get `pheasant.system = on` so they can index private content; anyone holding database credentials can set it. The proposal already puts database access out of scope. Agree?
3. Who may capture: `services/ingestion.submit` requires `sources.manage`. Should a Reader be able to capture into a private KB they own? The plan says yes (owner of a private KB may write to it), Readers still cannot write to shared KBs.
4. Page text: server-side extraction with the existing `ingestion/html_text` (no new dependency) instead of Mozilla Readability (Apache-2.0) and Turndown (MIT) in the extension. Recommended: server-side.
5. Work folders on an Azure region need a process on the laptop: `pheasant capture watch` (an `Extension.commands` CLI using a personal key). Acceptable, or drop the folder collector from the first release?
6. Session limits: the region's 8 h session and 60 min idle limits would sign the extension out daily (O11 allows one sign-in a day). Keep them, or give `extension_oauth` the OAuth refresh policy (`oauth_refresh_days`) instead?
7. `scripts/log-event` as POSIX sh plus curl (runs in Claude Code's Git Bash on Windows) or Node. Recommended: sh.
8. Publishing: Chrome Web Store, Edge Add-ons and AMO listings versus enterprise sideloading with a pinned id; and whether `.claude-plugin/marketplace.json` goes in the public repo.
9. New extension protocol fields (`hit_annotations`, `search_arms`, `private_tables`) are additive under `API_VERSION` 1. Alternative: bump to 2. Recommended: stay at 1.
