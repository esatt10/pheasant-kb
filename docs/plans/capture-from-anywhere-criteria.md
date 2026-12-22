# Capture from anywhere: objectives and acceptance criteria (proposal revision 6)

Copied from the proposal page (https://claude.ai/artifact/Cdr6QADdRk6NwWVFW9JAkz). This is the test list.

## Objectives
- O1 Capture without leaving the page: click to receipt p95 <= 800 ms (browser in same Azure geography); receipt to searchable p95 (page < 1 MB) <= 30 s; actions to save with highlights <= 2.
- O2 Highlights make answers better: questions from a highlight retrieving it top 5 >= 90%; those answers citing it as "your highlight" >= 85%; golden-set recall@10 no drop.
- O3 Nothing lost or doubled: captures with a receipt incl. offline retries 100%; duplicate docs from re-saving 0; highlights re-anchoring after re-save >= 95%.
- O4 Saved things come back: captures linked to >= 1 graph entity >= 80%; revisited pages showing earlier highlights 100%; captures sent anywhere but your region 0.
- O5 Trail keeps what matters: automatic uploads in place after 7 days >= 85%; uploads removed as not work <= 10%; tidying time per week <= 5 min; hand-added pages already uploaded by trail >= 60%.
- O6 Private by default: trail data sent outside region 0; private-window and never-collect visits stored 0; delete of a site (trail, chunks, vectors) <= 60 s; collectors on without your switch 0.
- O7 Light on your machine: extension CPU while browsing avg <= 1%; trail event write p95 <= 50 ms; gates 1-3 per page p95 <= 300 ms; page load slowdown <= 2%.
- O8 Accumulation pays off: "that page about..." questions with page in top 5 >= 80%; kept trail items cited within 30 days >= 30%; golden-set recall@10 no drop.
- O9 Adding is instant and certain: star to receipt p95 <= 500 ms; added pages dropped by any filter 0; added pages found top 5 with no boost >= 90%; remove gone from search <= 60 s.
- O10 Every agent search on record: agent searches and fetches logged (local and cloud with plugin) 100%; hook time added p95 <= 20 ms; events lost with region unreachable 24 h 0; repeat searches within 7 days reusing logged results >= 50%.
- O11 Signed in everywhere: uploads without a verified person 0; clients working local and cloud (extension, Claude Code, Cowork) 3 of 3; interactive sign-ins per device per day <= 1.
- O12 Your KB, your call: uploads landing in default KB with its visibility 100%; private KBs/items whose content anyone else can open, Admins included, 0; make shared searchable by others <= 60 s; new upload under Builder live selector joins on next resolution 100%.
- O13 No source stuck on sign-in: sign-in failures turned into a browser job 100%; approved jobs whose pages all get indexed >= 95%; click to indexed, 100 pages, p95 <= 3 min; cookies, tokens or passwords sent off device 0; rescued pages shown to others without your check 0.
- O14 A canvas you can work in: canvas share of Builder page, inspector closed >= 85%; Fit zoom for 3-level tree of 40 cards >= 60%; link styles on canvas 1; overlapping cards after Arrange 0; layout of 1,000 cards p95 <= 50 ms.
- O15 Composed KBs open and answer: build, open in Ask, ask, search, graph end-to-end passes under all sign-ins 100%; panels stuck on "waiting" after a 4xx 0; "What's part of this KB" answered from the composition 100%; read routes refusing a composed KB 0.

## Acceptance criteria

### API
- POST /captures, GET /captures (filter by KB, url, date) and POST /captures/{id}/highlights exist and are listed in the HTTP reference.
- Each capture returns one receipt from the same store as /ingest/submit; a retry under the same key returns that receipt.
- /search hits from a highlight carry origin: "highlight" and the capture's url, note and time.
- A capture over storage.knowledge_base_limit_gb returns 507, as uploads do.

### MCP
- capture_page (url, markdown, highlights, note) lets an agent save what it read, with the same receipt and guard.
- list_captures and get_capture return highlights and notes; search_context returns highlight hits like any passage.
- The tools join the agent profile and the extension's own /mcp/capture URL, with declared permissions.

### UI
- Browser extension for Chromium and Firefox: pick a KB, highlight, note, save, with a keyboard shortcut; shows earlier highlights on revisit.
- A Captures page under the workspace lists recent captures with their highlights and notes, and opens each in the document viewer with highlights drawn.
- Ask shows "your highlight" as the citation label; "Ask now" from the extension opens Ask with the receipt attached.
- Captures show in Activity beside syncs and uploads.

### Performance
- The O1 latency targets hold in a benchmark under benchmarks/ on a laptop-sized machine, and run in CI.
- Search p95 on the reference corpus does not regress by more than 5% with 10,000 captures and 50,000 highlights indexed.
- The extension adds nothing to the main UI bundle (still within PHEASANT_BUNDLE_BUDGET_KB).

### Extension coverage
- Shipped as extensions/capture on the extension protocol: register_http, register_mcp, sources, ui_routes, activity, telemetry and a skills guide.
- Tests cover each contribution, plus GTM and workplace still loading beside it.
- Admin -> Telemetry shows a capture row (count, failures, p95).

### Privacy and safety
- The extension talks only to the configured region and signs in with Entra; the region refuses requests without a verified person or from any other extension id.
- Captures follow the default KB's visibility; any capture can be marked private in the panel.
- The content guard runs on every capture, and its refusal is shown, never silent.
- The extension never reads password fields or form inputs.

### Passive collection (revision 2)
- P-API-1 POST /trail/events takes batches of up to 500 events from the extension, folder watchers and MCP; events from unknown origins are refused, and Gate 0 runs before anything is stored.
- P-API-2 GET /trail, and /trail/sessions (filter by session, site, date) return each event and upload with its signals and score.
- P-API-3 Uploads go through /captures (one receipt, origin trail); POST /trail/{id}/remove marks noise; DELETE /trail by site, time range or all returns what it deleted.
- P-API-4 GET/PUT /trail/settings holds collectors, never-collect rules, schedule, pause and retention; every change is written to the audit trail.
- P-API-5 /search hits from kept trail items carry origin: "trail", sessions and last read time.
- P-MCP-1 trail_note (url or path, agent, task) in the agent profile reports what an agent read; it passes the same four gates.
- P-MCP-2 list_trail, remove_from_trail, forget_trail and trail_settings mirror HTTP and only return the caller's own trail.
- P-MCP-3 search_context takes include_trail: true to search the caller's unkept trail; off by default.
- P-UI-1 Workspace -> Trail: recent uploads by session, with Remove, Make private, Not work, Never this site, Open in Builder and the reasons.
- P-UI-2 Passive collection settings: one switch per collector, folder list, never-collect list with category presets, schedule, pause, retention, export and wipe.
- P-UI-3 The extension icon shows off, noticing or paused; Pause and Not work are one click.
- P-UI-4 The document viewer shows "Seen in" for a kept link; Ask labels trail citations with the day you read them.
- P-PERF-1 The O7 targets hold in benchmarks/ on a laptop-sized machine with a 1,000-page browsing replay and a 10,000-file folder, run in CI.
- P-PERF-2 With 100,000 trail events stored, search p95 regresses by no more than 5%.
- P-PERF-3 The O5 targets are measured on a labelled replay of two weeks of sample browsing before release.
- P-EXT-1 The trail ships inside extensions/capture through register_http, register_mcp, ui_routes, activity, telemetry and a skills guide.
- P-EXT-2 GTM: company pages in the trail resolve to GTM companies through the entity registry's company_id; GTM research marks its own fetches as agent reads.
- P-EXT-3 Harness: runs report reads with trail_note and can read the caller's uploaded trail items. Workplace save stays an explicit capture.
- P-EXT-4 UiExtension contract: Trail and its settings come in through ui_routes; tests show GTM and workplace still load beside it.
- P-PRIV-1 Every collector is off until switched on, in local and company workspaces.
- P-PRIV-2 The extension declares "incognito": "not_allowed", never reads password or form fields, and drops never-collect sites before storage.
- P-PRIV-3 Clearing browser history (onVisitRemoved) clears matching trail; deleting an uploaded item removes its chunks, vectors and graph edges.
- P-PRIV-4 Trail rows carry the principal under forced row security; no admin route returns another person's raw trail.
- P-REUSE-1 No new store or queue: the trail is a table in the Azure region's Postgres; uploads go through /captures and receipts; folders through WatcherService; signals from the interaction ledger, gaps, watched questions and entity registry; snapshots through MediaStore as GTM's web archive does.

### Add button and agent search log (revision 3)
- F-API-1 POST /captures with origin: "added" needs only a URL and the page and lands in the caller's default KB; the response is one receipt. DELETE /captures/{id} removes it.
- F-API-2 GET /captures?origin=added lists added pages; /search hits carry origin: "added" and no ranking boost.
- A-API-1 POST /trail/agent-events takes batches of search, fetch and session events with an idempotency key per event, so a replayed spool never doubles.
- A-API-2 GET /agent-searches filters by session, agent, repo, KB, tool, query text and date; DELETE takes the same filters.
- F-MCP-1 add_page (url, markdown, knowledge base optional, default the caller's) for agents and other clients.
- A-MCP-1 log_agent_search (tool, query or URL, results, agent, session) for clients without hooks.
- A-MCP-2 prior_searches (query, days) returns matching earlier searches with their results and what was kept; agent_searches lists the log.
- A-MCP-3 The tools join the agent profile and only return the caller's own log.
- F-UI-1 Star in the extension toolbar, keyboard shortcut and right-click item; filled on revisit; Change KB and Undo in the toast.
- F-UI-2 An Added filter on the Captures page; Ask cites it as "you added this", ranked like any document.
- A-UI-1 Workspace -> Agent research: sessions with their searches, fetched pages and what was uploaded; filters by agent, repo and KB; delete by the same.
- A-UI-2 Admin -> Telemetry shows the plugin's event rate, spool size and failures.
- A-PLUG-1 pheasant-kb plugin passes claude plugin validate, installs at user scope in Claude Code and from Customize -> Plugins in Cowork, loads with no per-project step, and signs in to the Azure region with Entra.
- A-PLUG-2 It bundles .mcp.json, hooks/hooks.json, scripts/log-event and skills (the new pheasant-research-log plus the repo's existing retrieval, ingest and compose skills); no top-level bin/.
- A-PLUG-3 The hook calls log_agent_search over the signed-in MCP connection, with an async command fallback; region URL and a masked personal key for no-browser runs come from the plugin's settings; uploads go to the caller's default KB; a .pheasant-kb file in a repo overrides KB or turns logging off.
- A-PLUG-4 With the region unreachable, events spool and are delivered once it is back, with none lost or doubled.
- A-PERF-1 The O9 and O10 targets hold in benchmarks/: a replay of 500 agent tool calls with and without the plugin, and 1,000 added pages.
- A-PERF-2 With 100,000 logged searches, prior_searches p95 <= 200 ms and search p95 regresses by no more than 5%.
- A-EXT-1 Harness runs and GTM research report their searches through the same events; GTM's search queries show in Agent research under their run.
- A-PRIV-1 Prompts are never logged unless turned on per repo; the content guard masks secrets in queries before storage; nothing is sent anywhere but your region.
- A-REUSE-1 The log is trail data (revision 2) with an event kind, not a new store; uploaded pages go through /captures; added pages are captures with an origin; the skills are the repo's own .agents/skills.

### Sign-in and your default KB (revision 4)
- K-API-1 GET/PUT /me/default-knowledge-base holds each person's default KB; every upload route uses it when no KB is named.
- K-API-2 PATCH /knowledge-bases/{id} moves visibility between private, owner, members and everyone; PATCH /captures/{id} and folder routes take private: true|false. Every change is audited.
- K-API-3 Requests from the extension, the trail and the plugin without a verified person (extension_oauth, mcp_oauth, entra_token, personal_key) are refused with 401.
- K-MCP-1 default_knowledge_base (get or set) and set_visibility (KB, folder or capture) in the agent profile.
- K-MCP-2 plan_composition and apply_composition accept selectors on added/, trail/ and agents/ folders like any other folder.
- K-UI-1 First run of the extension and the plugin: Sign in with Microsoft, pick or create the default KB, choose private or shared, pick what uploads.
- K-UI-2 A lock or shared mark on every KB, folder and capture, with Make shared and Make private in one click.
- K-UI-3 Open in Builder from any upload, session folder or site folder starts a composition with that selector.
- S-AUTH-1 The extension signs in through the region's OAuth server with launchWebAuthFlow and PKCE, and renews silently while the person's Entra account stays active.
- S-AUTH-2 Claude Code (local and cloud) and Cowork (desktop and cloud tasks) connect the plugin's MCP server with the existing mcp_oauth flow; runs with no browser use a personal key.
- S-AUTH-3 Who may sign in stays decided in Entra (assignment and allowed_roles); disabling an account stops uploads within the region's account-check interval.
- K-PERF-1 The O11 and O12 targets hold in benchmarks/ against an Azure region, with 50 people each uploading 200 pages a day.
- K-PERF-2 Making a KB of 10,000 uploads shared takes effect in search within 60 s.
- K-PRIV-1 A private KB, folder or capture returns content only to its owner. Search, answers, graph, Builder resolution, exports, artifact records and every Admin route return nothing from it to anyone else, Admins included; tests run each surface as an Admin and expect no content.
- K-PRIV-2 Admins see metadata only (name, owner, size, usage, created) and can suspend or delete; deletion is audited and the owner is told.
- K-PRIV-3 Enforced by forced row security on the owner's principal with no Admin bypass policy, not by filtering in the API.
- K-PRIV-4 When the owner's account is disabled, the private KB is frozen and deleted after private_retention_days (default 30) unless restored or shared first.
- K-REUSE-1 One small addition to the access model: shared uses the existing KB visibility values, and private is one new value enforced by the same forced row security; item marks use the existing document ACLs; linking onward is the existing Knowledge Builder; sign-in is the existing Entra and OAuth path.

### Sync rescue (revision 5)
- R-API-1 A sync marks unreadable items with a reason (http_401, http_403, sign_in_page, script_shell) and opens a browser job with the source, site and URL list.
- R-API-2 GET /me/browser-jobs lists jobs the caller may rescue; POST /browser-jobs/{id}/items and /archive take text items or one ZIP with the job's single-use token.
- R-API-3 The token is bound to the signed-in person, the job and its URL list, works once and expires in 30 minutes; items for any other URL are refused.
- R-MCP-1 list_browser_jobs and describe_browser_job in the agent profile, so an agent can tell its person a job is waiting; no MCP tool can fulfil one.
- R-UI-1 Sources shows "Needs your browser" on the source with the job's page count; Activity lists the job; the extension shows a badge.
- R-UI-2 The extension's prompt names the site, page count, target KB and who can read it, with Read with my browser, Export a file instead, and the every-scheduled-sync switch.
- R-UI-3 Source health shows "34 of 36 pages read by Evan's browser at 22:15".
- R-EXT-1 Site access comes from optional_host_permissions requested on the user's click for that one origin and removed when the job ends; the manifest has no cookies permission.
- R-EXT-2 Fetches are GET only, to the job's URLs, with no cross-host redirect; pages that need scripts render in a background tab.
- R-EXT-3 The export fallback saves pages with pageCapture or a site export recipe, and uploads one ZIP of Markdown plus snapshots.
- R-PERF-1 The O13 targets hold in benchmarks/ with a 100-page sign-in-only test site and a 50-page script-shell site.
- R-PERF-2 The browser stays responsive during a job: at most 4 pages in flight and one background tab at a time.
- R-SAFE-1 Rescued items in a shared KB are private to the rescuer until checked; the content guard runs on every item; every job is audited (who, site, pages, when).
- R-REUSE-1 No new ingestion path: items go through the sync pipeline as a worker's results would; the ZIP goes through existing archive ingestion; reasons come from the sync's existing unreadable-item records; export recipes sit beside site adapters.

### Knowledge Builder fixes (revision 6)
- B-UI-1 At 1440x900 with the inspector closed, the canvas covers at least 85% of the Builder's area; the header is one row of at most 48 px.
- B-UI-2 Find or ask sits in the header (Ctrl K); the toolbar is a left icon rail with labels on hover and keyboard access; zoom is a pill; the inspector opens on selection and closes with Esc.
- B-UI-3 Positions come from a tidy tree layout in canvas coordinates with fixed gaps (12 px siblings, 28 px subtrees, 120 px levels); no card overlaps another after Arrange.
- B-UI-4 Every link is drawn by one SVG renderer: 1.5 px at any zoom, right angles with 8 px corners, shared trunk per parent, solid for included and dashed for excluded. builderBranchPath curves and the CSS branch borders are removed.
- B-UI-5 Fit margin 48 px, minimum Fit zoom 50%; beyond that the deepest level collapses into a count; an overview map is shown when the tree is larger than the view.
- C-API-1 /overview, /sources, /documents, /taxonomy, /graph, /search and /assistant/chat answer for a composed KB through the composition resolver; only writes return READ_ONLY_COMPOSITION.
- C-API-2 /overview for a composed KB returns kind: "composed", its origins, selectors, file count, revision and digest.
- C-API-3 Builder save succeeds, or fails with a named reason, under local account, shared token and Entra; a local account's allowed KBs include compositions it created.
- C-MCP-1 list_documents, search_context and ask_knowledge_base work on a composed KB; explain_composition answers what it contains.
- C-UI-1 Sources shows "Composed from" with Open in Builder for a composed KB; Add is hidden; Ask answers "what's part of this KB" from the explanation.
- C-UI-2 Polled panels show the server's error on a 4xx and stop showing "waiting".
- B-PERF-1 The O14 layout and frame targets hold in a browser benchmark with 1,000 cards; the Builder chunk stays within PHEASANT_BUNDLE_BUDGET_KB (the tidy layout is in-house, no new dependency).
- C-TEST-1 An end-to-end test builds a composed KB from two origins, opens it in Ask, asks, searches and opens the graph, under each sign-in; it runs in CI.
- B-REUSE-1 The composition resolver, /scopes/{id}/explain and the existing viewport (pan, zoom, positions) are reused; the canvas keeps the UiExtension contract for extension routes.
