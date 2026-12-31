# MCP Tools, Resources, and Prompts

MCP is the primary agent interface. Tool responses should be compact, ranked, and provenance-rich.

## Which tools a caller is shown

`tools/list` shows each caller the tools its role may call, so an agent is never
shown a tool it can only be refused by:

| Caller | Tools listed |
|---|---|
| Admin, the shared token, or no caller (stdio, the local operator) | every tool |
| Contributor | every tool except the `security.manage` ones: usage totals and traces, default and embedding models, connected organizations and services, the fleet, and promoting a runtime source into the config |
| Reader | the `knowledge.use` tools: search, answers, reading and browsing documents, exports, the graph, status |

The rule is the one each call is checked against (`MCP_PERMISSIONS` in
`security/permissions.py`, read through the caller's role), applied before
listing, so a listed tool is one the caller may call. Calling a tool that was
not listed is still refused with the permission it needs (`permission
required: security.manage`), not "unknown tool". A connector signed in as a
different person sees a different list.

## Smaller tool lists: profiles

A client puts every listed tool in its model's context before it asks
anything. All of pheasant's definitions together are over 200 KB, so `/mcp` and
`/mcp/agent` do not list them. They list about ten everyday tools in short form
and three that reach the rest, about 5 KB in all:

| Tool | What it does |
|---|---|
| `find_tools` | `query` finds tools by what you want to do: the six best, each with its arguments and which tool to call it with, and the names of weaker matches. `names` gives up to five tools in full. With neither, it lists every name |
| `use_read_tool` | Calls a found tool that only reads. A client can allow this one without asking |
| `use_tool` | Calls a found tool that changes something, spends or removes |

Nothing is out of reach. `find_tools` shows a caller the tools its role may
call at that address, and a call through either door is checked, recorded and
limited as that tool, not as the door. A call with a missing or unknown
argument is refused with the tool's arguments. A tool can also be called
directly by its name, listed or not, so an agent that already knows a name
keeps working.

**Every definition at once:** add `/all`: `/mcp/all`, `/mcp/agent/all`,
`/k/<kb>/mcp/all`, `/mcp/workspace/all`. Use it with a client that searches tools itself and
loads only what it needs, or that asks for approval tool by tool. Over stdio it
is `--profile all` or `--profile agent/all`.

The addresses, all with the same token, the same sign-in and the same role
filtering:

| URL | Tools it serves |
|---|---|
| `/mcp` | every tool the caller may call: the everyday ones listed, the rest found |
| `/mcp/work` | nine tools for an agent on a task: the brief, search, answers, reading, findings, shared jobs and changes ([guide](how-to/agents-share-knowledge.md)) |
| `/mcp/agent` | the same way, only the 39 core tools an agent needs to search, read, answer, add content, follow jobs, watch questions, find saved artifacts and check quality (`AGENT_CORE_TOOLS` in `mcp_server/profiles.py`), plus the few each installed extension nominates (`Extension.mcp_profiles`) |
| `/mcp/<extension>` | one extension's tools (for example, `/mcp/gtm` or `/mcp/workplace`) plus `list_knowledge_bases`, `get_job`, `wait_for_job` and `get_region_status` |

A call to a tool outside the profile is refused with where it is served
(`grant_access is not served at /mcp/agent; connect /mcp`), never "unknown
tool". Over stdio, `pheasant mcp --profile agent` pins a profile, and
`pheasant client-config <client> --profile agent` writes a config that does.
Profiles compose with the knowledge base URLs (`/k/<kb>/mcp/agent`,
`/mcp/workspace/agent`); over stdio, `--knowledge-base <kb>` or
`--workspace [a,b]` on either command does the same
([Knowledge bases](how-to/knowledge-bases.md#an-mcp-url-per-knowledge-base)).
`GET /mcp/info` lists each profile with its URL and tool count. A profile
names a tool that is not registered only as a startup refusal, and
`tests/test_mcp_catalog_budget.py` holds each owner's `tools/list` bytes under
a ceiling, so a list that grows back fails CI.

`tools/list` is also sent without the `title` Pydantic generates for every
property and model (arguments are still checked against the schema as
registered) and without the empty `null` choice of an optional argument, and on the 2026-07-28 revision it carries `cacheScope: private`
with a `ttlMs`, because what it lists depends on who asks.

## Server transports

pheasant exposes MCP through the official Python MCP SDK (`mcp>=2.1,<3`) when the `mcp` extra is installed. The Docker image includes this runtime.

That SDK line speaks the **2026-07-28** protocol revision and still answers the earlier ones, so a client negotiates the newest revision both ends support and an older agent keeps working unchanged. Three transports are available — `stdio` (the default), `streamable-http`, and `sse` — selected with `--transport` and gated per deployment by `server.mcp.transports`. The streamable-HTTP endpoint is also mounted inside `pheasant serve` at `/mcp`; `GET /mcp/info` reports which transports this region offers and the URL to use.

```bash
pheasant mcp --config /config/pheasant.yaml --transport stdio
```

For VS Code, keep pheasant running with Docker Compose and let VS Code start the MCP protocol process inside that container:

```bash
pheasant compose-env pheasant.yaml --output .pheasant/compose.env
docker compose --env-file .pheasant/compose.env up -d
docker exec -i pheasant python -m pheasant mcp --config /config/pheasant.yaml --transport stdio
```

The command is intended to be owned by the MCP client, so it waits on stdio. Do not add Docker's `-d` detach flag to the MCP stdio command.

## VS Code client config

Create `.vscode/mcp.json` locally from the reusable template:

```bash
mkdir -p .vscode
cp examples/vscode/mcp.json .vscode/mcp.json
```

Or generate it from the pheasant CLI:

```bash
pheasant client-config vscode --output .vscode/mcp.json
```

The committed template contains no host-specific paths. `.vscode/mcp.json` is ignored because users often customize container names, images, volumes, or local environment values.

## Tools

> [!WARNING]
> **Removed in 0.10.0: `export_obsidian_notes`**
>
>
> The Obsidian vault projection was removed, and with it the
> `export_obsidian_notes` tool and the `POST /obsidian/export` endpoint. The
> UI's graph workspace (`/graph`) covers what the vault was used for.
>
> This is a **breaking change to the MCP tool surface**, which is otherwise
> evolved additively — an agent still calling `export_obsidian_notes` will
> get an unknown-tool error rather than a deprecation warning. It was
> removed outright rather than deprecated because, with the exporter gone,
> there is nothing left for the tool to do.
>
> Indexing an Obsidian vault as a **source** is supported as
> `type: markdown_folder` (the retired `obsidian_vault` loads as that).

| Tool | Purpose |
|---|---|
| `get_brief` | What the knowledge base already knows about a task, in about 1,500 tokens |
| `leave_findings` | Leave up to 20 findings, each citing a page. A person confirms them |
| `list_findings` | Findings by state: `proposed`, `shared`, `needs_a_look`, `expired`, `rejected` |
| `flag_finding` | Say a shared finding looks wrong. It leaves briefs until a person looks |
| `review_finding` | Reject a finding a person says is wrong. Confirming is for a person |
| `open_job`, `claim_work` | A job several agents share, and its next free part |
| `list_changes` | What changed since a cursor: documents, findings, watched answers, drafts, gaps, conflicts, scheduled results |
| `who_relies_on` | What uses a document, and what read an older version of it |
| `correct_answer` | Propose the right answer to a question, or the right value of a field such as a GTM company's. A person accepts it |
| `list_corrections` | The ledger of corrections. `as_of` reads it as it was then |
| `get_source_usage` | How often sources and documents were found, used in answers and opened |
| `list_unanswered` | Answers marked unanswered; `mark_unanswered` with `undo` takes one back |
| `talk_to_agent` | Say something to the person's agent in plain words. `scope` is `knowledge_base` or `workspace` (every one the caller can open). Returns typed parts and text; only the person can use an item, resume it or save a task |
| `admin_settings` | Admin settings: find one by common words, set, lock or reset it, and what needs an Admin. See [Admin settings](how-to/admin-settings.md) |
| `action_sets` | Sets of steps kept by name: `action` is `list`, `read`, `run`, `save`, `edit`, `share`, `put_away` or `bring_back`. `save` and `edit` take `fields`: `name`, `about`, `steps` or `from_list`, and the `version` you read. `run` returns a link when a person must press, and follows when called again with `run`. See [Several steps and sets](how-to/action-sets.md) |
| `agent_session` | Your sessions with the agent: list, read, undo a step, settings, locks, export, what waits for your approval and what is held. `id` is a session, or a step for `step` and `undo`. See [Agent sessions](how-to/agent-sessions.md) |
| `ask_my_agent`, `follow_my_agent`, `stop_my_agent`, `list_my_agent_actions`, `list_my_approvals` | Your own agent. Only at `/mcp/me`, which is off until an Admin sets `own_agent_tools`. See [Agent actions](how-to/agent-actions.md) |
| `list_prepared`, `pause_agent` | What the always-on agent prepared for the caller, and stopping it. Using an item and resuming are for the person |
| `create_schedule` | Propose a scheduled task. It runs only after the person saves it |
| `list_schedules`, `get_schedule_results` | The caller's tasks and their past results |
| `update_schedule`, `run_schedule` | Pause a task, or run an active one now |
| `read_aloud`, `list_voices` | A link that reads text or an item to the caller, once, within minutes; and the voices. See [Listen](how-to/listen.md) |
| `list_knowledge_bases` | Every knowledge base the caller may see on this region, the configured one and those created on its shared resources, with kind, status, documents, bytes, sources, last sync, owner and expiry. `overview=true` (`security.manage`) adds each one's last seven days of requests, totals, what expires soon and the settings. Same operation as `GET /knowledge-bases` and `GET /knowledge-bases/overview`. Pass an id as `knowledge_base` to any tool that takes one. `access=true` returns who can open each one instead: visibility in words, owner, members, whether the caller can change it, warnings where a setting opens it to Admins alone, and (for an Admin) each person and group with the knowledge bases they open; the same map as `GET /knowledge-bases/access`. |
| `register_source` | Add a source at runtime after path/include/exclude validation. Optional `sync_now`; `wait=false` returns a followable background job. For web pages pass `source_type="web_collection"` and `urls=[…]` with no `path`; only public http(s) URLs are accepted unless the operator set `security.allow_agent_private_urls`. A name that exists is **replaced**, URL list included; use `edit_source_urls` to add or remove pages. `connection` names a connected account it reads with. |
| `add_source` | Add a source from one string, as the web UI's Add box does: a folder path, a repository URL (github.com, gitlab.com, dev.azure.com …), a page, `gdrive:`, or a glob with `split`. `connection` names the account to read it with (`list_connections`). Clones what needs cloning, registers, and with `sync_now` (default) starts indexing; follow it with `wait_for_sync`. `targets` adds several at once; unreadable ones come back under `refused`. Same registration as `POST /sources/quick-add`. |
| `agents` | [Agents over A2A](how-to/agents-a2a.md). One tool, `action`: `status`, `publish` / `unpublish` this knowledge base, `tasks` other agents started, `add` (`name`, `address`) / `remove` an agent it may ask, `review` a held card (`decision`), `ask` one (`name`, `question`), `reply` to its question (`question_id`, `answer`). An agent's question back is an elicitation where the client supports it, else `agent_question` in the result. Same operations as `/agents*`. |
| `live_sources` | [Live sources](how-to/live-sources.md): other systems (an MCP server such as Linear, or a search API) asked at question time. One tool, `action`: `list`, `describe` (its `@key`, kept items, recent calls), `add` (`name`, `endpoint`, optional `key`, `connection`, `options`: `mode`, `search_tool` …), `test` (its allowed tools, and one search with `query`), `keep` / `forget` (`item_id` from a live hit), `settings` (with `options`), `on` / `off` (every live source, `settings.manage`). Registration makes the source's `@key`; a leading `@linear` on `search_context` / `ask_knowledge_base` scopes the question to it, and `live` (`include` / `exclude` / `only`) on both says whether live sources are asked. Same operations as `/live-sources*`. |
| `list_connections` | Connected accounts (never a secret: provider, account, a four-character hint, the check, which sources read with it) and the catalog of what can be connected, with each method's `fields`. Same operation as `GET /connections`. |
| `connect_service` | Connect an account with a token or key: `github`, `gitlab`, `azure_devops`, `google_drive` (`method: service_account` or `token`), `api_token`, `openai`, `azure_foundry`, `anthropic`, `gemini`, or `environment` (any variable a setting names). The service is asked first and a rejected secret is not stored (`CONNECTION_REJECTED`). A model key stands in for its variable (`OPENAI_API_KEY` …) unless the operator set it. Same operation as `POST /connections`. |
| `start_service_sign_in` | Begin a sign-in with GitHub, Microsoft (Azure DevOps), GitLab or Google (Drive) and return `authorize_url` for the person to open; the connection appears once they allow access. `list_connections` says which services have an OAuth client here (`oauth.client_configured`). Same operation as `POST /connections/oauth/start`. |
| `test_connection` | Ask a connection's service again whether it accepts it. |
| `remove_connection` | Remove a connection; refused while a source reads with it unless `force`. |
| `edit_source_urls` | Add pages to a web collection (or API source) or take them out: `add` and `remove` each take one URL or a list; every other page stays as indexed. Returns `urls` (the list afterwards), `added`, `removed`, `already_listed` and `not_listed`; with `sync_now` (default) the source syncs, which fetches an added page and drops a removed one. Refuses to empty a collection, and (unless `security.allow_agent_private_urls`) a non-public address. Same operation as `POST /sources/{name}/urls`. |
| `wait_for_sync` | Wait, on the region's side and for at most 55 seconds a call, until nothing is outstanding for a source, then say how its last sync went. Pass `since` (the source's `last_indexed_at` before the write, or when you made it) so an earlier sync does not count. `state` is `finished`, `running`, `queued` (call again while `timed_out`) or `not_started` (start one with `sync_source`); a finished answer carries `documents`, `health` (`percent`: the share of the source that reads, which leaves out a URL removed or a document archived since the sync; `status` is `degraded` only when at most half reads) and `last_sync` (`unreadable` names what could not be read, with the error). Use it after any write: on a fleet the write only publishes the sync, and its job reads `succeeded` at once. `until` (`words`, `meaning`, `links`) stops at one stage; `words` does not wait for embeddings. Same operation as `GET /sources/{name}/wait`. |
| `wait_for_visible` | Wait (at most 55 seconds a call) until one write is searchable. `token` is the `visibility.token` a write returned (`<source>:<seq>`): a submission, an upload, `add_source`, `edit_source_urls` or a sync asked for. `visible` is true once the source's watermark has passed the token and this replica's vectors hold that commit; `state` is `received` or `searchable`, and `links.catching_up` says the source's cross-source links are still being drawn. Call again while `timed_out`; `sync` says what the source's sync is doing. Narrower than `wait_for_sync`, which says how a source's last sync went. Same operation as `GET /visibility/wait`. See [index partitions and receipts](how-to/index-partitions.md). |
| `start_sync_source` | Start one source sync. Keep the returned `request_id` when present and pass it to `list_activity` in the same knowledge base to follow this specific run. A queued response means the indexer has yet to claim the work. |
| `register_gtm_collection` | Add a company to a GTM catalog, one folder per company. Put many companies in one catalog source: leave `name` unset for the general `gtm-research` catalog (the folder comes from the company name) or reuse one name with a `company_id` each. A `name` without `company_id` registers a single-company source. Follow the sync with `wait_for_sync`. |
| `list_gtm_playbooks` | List the industry playbooks (one per NAICS sector, plus utilities, airlines and public companies) with their NAICS prefixes, keywords and slots. Pass an id as `target.industry_pack`. |
| `query_gtm_catalog` | List indexed companies in company ID order. Filter by company ID, NAICS industry or sub-industry, technology name or category, or exact field key, status, and typed value. |
| `get_gtm_technology_taxonomy` | Read the versioned technology vocabulary, including category IDs, aliases, and broader category relationships. Set `format` to `skos` for W3C SKOS JSON-LD. |
| `list_gtm_technologies` | List technology families with their core and extended counts, or one family's technologies with their spellings, tier and kind. Filter by `tier`, `kind` and `query`, and page with `limit` and `offset`. Use the names and family IDs in a research request's `technologies` selection. |
| `get_gtm_company` | Read a company's indexed Markdown, field definitions and typed values, and graph provenance IDs. Pass `field` to select one field. |
| `sync_gtm_company` | Mark a company due and queue its catalog's ordinary source sync. With `overrides`, set or clear manual field values (republished from saved pages, nothing collected). |
| `describe_gtm_collection` | Inspect a GTM source's progress and compare its curated and indexed revisions. |
| `sync_gtm_collection` | Refresh a GTM source's public evidence through the standard sync pipeline. |
| `start_gtm_run` | Create a checkpoint for an individual company research run. |
| `step_gtm_run` | Advance one checkpoint in that run. |
| `control_gtm_run` | Pause or resume a run. Change the acquisition policy, page budget, or pending URLs during collection. |
| `inspect_gtm_persistence` | Read saved checkpoint size, record counts, acquisition methods, and model token usage. |
| `get_gtm_run` | Read the run's phase and progress counts. |
| `get_gtm_report` | Read the structured GTM summary with opaque evidence references. |
| `list_sync_pipelines` | Every source's sync pipeline — one per source, made when it was added: `state` (scheduled, paused, manual, deleted), the schedule in words, `last_run` (status, times, counts, `trace_id`), `running`, `queued`, `next_run`, `due_next_hour`, `health`, `quality` and `pacing` (a site's crawl delay from robots.txt). Same operation as `GET /sync/pipelines`. |
| `describe_sync_pipeline` | One pipeline in depth: also `stages` (seconds per stage of the latest run), `runs` (the last ten, each with a `trace_id` whose OpenTelemetry spans are in the region's logs), `failures` (unreadable documents by cause), `next_due` and `settings`. Same operation as `GET /sync/pipelines/{name}`. |
| `configure_sync_pipeline` | Change how and when a source syncs; only the settings given change (`schedule`, `paused`, `pipeline`, `interval_seconds`, `max_refresh_seconds`, `max_items_per_run`, `min_request_interval_seconds`, `respect_robots`, `fetch`, `on_startup`, `on_file_change`, `on_git_commit`). `fetch: rendered` re-reads a web page that came back as a script shell through an installed page renderer ([rendered fetch](how-to/index-partitions.md#rendered-fetch)). `sync_now` starts a sync after saving. Same operation as `PATCH /sync/pipelines/{name}`. `min_interval_seconds` is how often the scheduler syncs the source (900 to 604800; `null` follows the region default) and `yield_to_content` makes it wait while other sources sync. |
| `configure_sync_defaults` | The region's default cadence, `default_source_interval_seconds` (`null`: every scheduler beat), for every source that sets none; every replica reads it at once. `list_sync_pipelines` reports it, with the choices, under `defaults`. Same operation as `PUT /sync/pipelines/defaults`. |
| `delete_sync_pipeline` | `what="schedule"`: the source syncs only when asked. `what="pipeline"`: nothing syncs it, its documents stay searchable; `configure_sync_pipeline` with `pipeline: true` restores it. |
| `list_pipeline_documents` | A pipeline's document ledger: when each document was read, changed and is next checked, what the server said, and its quality with reasons; `state` filters (`due_soon`, `changed_week`, `attention`, `unreadable`, `stale`, `little_text`). `path` returns one document with the runs that could not read it. Same operation as `GET /sync/pipelines/{name}/documents`. |
| `recheck_documents` | Read documents that did not read again: `paths` (paths or URLs, as `get_ingest_monitor` or `list_pipeline_documents` list them) and `when`: `now` (marks them due and starts a sync) or `tonight` (a web page only: due at 02:00 UTC, read by the scheduled sync, nothing starts now). Same operation as `POST /sync/pipelines/{name}/documents/recheck`. |
| `get_ingest_monitor` | Per source: its lane (index partition and owning indexer), freshness (when its watermark last moved), whether its cross-source links are catching up, and its unreadable items, each with a reason and the fixes that apply (`retry_now`, `retry_tonight`, `use_rendered`, `upload_as_files`); plus how many indexers own how many of the 256 partitions. Same operation as `GET /ingest/monitor` and Activity → Ingest. See [the ingest monitor](how-to/index-partitions.md#the-ingest-monitor). |
| `cancel_sync` | Stop the sync of one source, running or still queued, in whichever process has it. A running sync (`stage: "running"`) stops at its next item or inside a long one (a paced page, a PDF's next page range), so the answer is `status: "cancel_requested"`; `list_jobs` and `get_sync_status` show it as `cancelled` once it has. One still waiting in `get_index_queue` (`stage: "queued"`, listed in `queued`) never starts: every delivery of its task is checked against its request, including the redelivery after an indexer died. A worker that does not stop within `sync.concurrency.cancel_grace_seconds` (60) is ended by the process supervising it, and the next sync of the source repairs what that leaves. Everything indexed before the stop is kept, and the next incremental sync carries on from there; a web collection also keeps the revalidation schedule of the pages it finished. Refused with `SYNC_NOT_RUNNING` when nothing of the source is running or waiting. `reason` and `requested_by` are recorded in the `sync.cancelled` event. Same operation as `POST /sources/{name}/cancel`. |
| `get_job` | Read one background job's phase, counters, log tail and terminal result/error. |
| `list_jobs` | List recent jobs, optionally active jobs only. |
| `wait_for_job` | Wait for a background job (an export, upload, sync or composition) to finish, for at most `timeout_seconds` (55 per call); `timed_out: true` means call again. |
| `start_source_export` | Export a source (or one folder: `path_prefix`) as **one** file in the background and return its job at once. Idempotent: the same export over unchanged content returns the running or finished job (`reused`). Follow it with `wait_for_job`; `result.files` and `result.download` (the HTTP path that serves the file) say where it is. The job shows on the UI's Activity page. |
| `list_sources` | List sources with filters, status, and pagination. |
| `describe_knowledge_base` | What the knowledge base holds, without searching: name, description, every source with its type, status, last-indexed time and document count, totals, and the file types in play. Memory records and internal sources are not counted; under `security.acl_enforced`, only what `principal` may read. |
| `list_documents` | The indexed documents, listed rather than searched. Filters: `source_name`, `extensions` (`["pdf", ".md"]`), `path_contains`, `path_prefix` (one folder or file, matched exactly), `exclude_documents` (as `search_context`); `order` is `path` or `recent`; `as_of` lists what was held on a past date; pages with `limit` (≤ 500) and `offset`, returning `total` and `has_more`. Each `id` is a graph node id. `ask_knowledge_base` answers "list all documents" from this same function. |
| `describe_source` | One source in detail, without searching: type, location, status, document count and size, what its last sync did (`last_sync`: fetched, indexed, and the items it could not read with their errors), `health` (`percent`: the share that reads, less anything removed or archived since; `status` is `degraded` only when at most half reads), documents by file type and by top-level folder, the five newest, and link counts per other source and edge type, outgoing and incoming. `guide` is the source's model-free guide: its main headings and named entities, and up to five questions it can answer, each checked by a search scoped to the source. |
| `describe_document` | One document by `path` (relative, `<source>/<path>`, or a unique part of one): its row, chunk count, outline, the symbols it defines, `links_to` and `linked_from` (other documents, with edge types and `cross_source`), and references that resolve to nothing held, and `document.quality`: the file's state (`ok`, `warning`, `error`) and its flags, each with a `code`, `severity` and `reason`. Several matches return `document: null` and `candidates`; none is `UNKNOWN_DOCUMENT`. |
| `list_quality_issues` | The files that need cleaning up, worst first, each with its state and flags (`code`, `severity`, `reason`): `unreadable` (the last sync could not read it and the index holds nothing for it; an error), `stale` (its last read failed, so the text served is older), `script_shell` (its server sent only a JavaScript shell), `no_text` and `little_text` (no text extracted, or almost none). Filter by `source_name`, `severity` (`warning` / `error`) or one `code`; paged by `limit`/`offset`. `totals` counts every file by state and by code. A URL removed with `edit_source_urls` or a document archived is no longer listed, before any sync. Same operation as `GET /quality`. |
| `list_document_links` | Links between indexed documents (graph edges with a document at both ends; never containment). `source_name`, with `other_source` for the links between two sources either way; `document` (a path naming one document) with `direction` `in` / `out` for one document's links, which is how its backlinks page; `edge_types`, `cross_source_only`; a `summary` per source pair and edge type, then one row per pair, paged with `limit` (≤ 500) and `offset`. |
| `get_entity` | One entity's card, by `entity_id` (an entity or mention node) or `name`: its canonical name and the names it goes by, the sources that mention it, and the documents mentioning it that the caller may read. An entity mentioned only where the caller cannot read is `UNKNOWN_ENTITY`, as one that does not exist is. Same operation as `GET /entities`. See [the graph model](graph_model.md). |
| `browse_source` | A source as a file collection, one folder at a time: with no `source_name`, the sources themselves; with one, the folder at `path` (`""` is its root, matched without regard to case): its sub-folders, each with the number of documents beneath it, and the files directly in it (each with its `viewer` and graph node `id`), paged with `limit` (≤ 500) and `offset`. `breadcrumbs` and `parent` lead back up. Health and data quality ride along: each file carries `quality` (its state and flags, each with a reason, as `list_quality_issues` gives them), each sub-folder and the folder itself carry `health` (`percent` readable, `status`, and `ok` / `warning` / `error` counts for everything beneath), and each source at the top level its score. A file the source lists and the index holds nothing for appears in its folder with `id: null`, `viewer: null`, its `url` and an `unreadable` flag. Read from the index, not the filesystem; with `security.acl_enforced`, only what the principal may read. An unknown folder is refused. |
| `archive_documents` | Remove documents from the index and keep them out of every later sync. `documents` names each one by id, `source/path`, path, or a path tail matching exactly one document (several is refused with the candidates, `AMBIGUOUS_DOCUMENT`; none is `UNKNOWN_DOCUMENT`); at most 50. Chunks, full-text rows, embeddings and graph nodes are removed. A folder, repository or connector document is **archived** (`disposition: "archived"`): its file stays, incremental and full syncs skip it, and `reinstate_documents` lets it back. An upload is **removed**: its bytes are deleted and it cannot be reinstated. On a region where an indexer does the writing, `status` is `queued` and the removal lands with that sync. Same operation as `POST /documents/archive` and the chat's `@remove`. `folders` (`["<source>/<path>"]`) removes every document beneath each folder -- up to 5,000 a call; a source's root is refused (`remove_source` does that) -- and an artifacts folder retires the artifacts in it. |
| `reinstate_documents` | Let archived documents back in, named as `list_archived_documents` lists them. Each one's source runs an incremental sync, which reads the file again and rebuilds its chunks, embeddings and graph nodes; `sources` reports the job or the queued task. A removed upload is refused (`DOCUMENT_NOT_REINSTATABLE`). Same operation as `POST /documents/reinstate`. `folders` lets back everything archived beneath each folder (removed uploads are skipped). |
| `list_archived_documents` | The documents held out of the index, optionally of one `source_name` and folder (`path_prefix`), with when and by whom each was archived and whether it is `reinstatable`; paged with `limit` (≤ 500) and `offset`. Same operation as `GET /documents/archived`. |
| `read_document` | One document's whole content as the index holds it, by a `path` `describe_document` accepts (it must name exactly one): the original file while its sha256 still matches, otherwise the chunks reassembled in order with their overlap removed (`content_origin`); PDFs and office documents as their extracted text. Says how to render it (`viewer`: `markdown`, `code`, `json`, `yaml`, `table`, `notebook`, `html`, `pdf`, `spreadsheet`, `slides`, `document`, `image`, `audio`, `text`; `language`), its `outline` with line numbers, and, given a cited passage's `chunk_id`, the lines it spans (`focus`). `as_of` reads it as it was then. |
| `list_document_versions` | One document's versions, newest first: when each was current, why it ended (`changed`, `removed`) and where it came from (`indexed`, `exa_snapshot`). Works for a document its origin has deleted. Same operation as `GET /documents/versions`. See [time travel](how-to/time-travel.md). |
| `add_past_pages` | Fill in a web source's past from Exa: its pages (or `documents`) as they were on `as_of`, kept as past versions. At most 25 a call; `dry_run` gives the count and price first. `sources.manage`. Same operation as `POST /sources/{name}/past-pages`. |
| `export_source` | Every document of one source as **one file** to keep, instead of a `read_document` call per document. `format`: `zip` (each document at its path under `files/` — its original bytes while they are still the ones indexed, otherwise the text the index holds, a binary format's extracted text with a `.txt` suffix — plus `manifest.jsonl` and a `README.md`), `jsonl` (one object per document: metadata, `content`, `content_origin`, `outline`) or `parquet` (the same rows as one table; needs the `analytics` extra). `include_chunks` adds every chunk with its line span and heading path (`chunks.jsonl` in a zip). Returns `filename`, `media_type`, `encoding` (`base64` for zip and parquet, `utf-8` for jsonl) and `content`. **Paged by size**: a part stops past ~32 MB of text and always holds at least one document; while `has_more` is true, call again with `offset=next_offset`. The text is `read_document`'s; the documents are the ones `list_documents` lists (archived ones are not exported), and with `security.acl_enforced` only those the principal may read. Needs `knowledge.use`, as `read_document` does, so Readers may call it. The same operation is `GET /sources/{name}/export` and the UI's **Export source**. `path_prefix` narrows it to one folder or file. |
| `disable_source` | Disable a source without deleting its indexed state. |
| `remove_source` | Remove a source and its indexed state. |
| `promote_runtime_source_to_config` | Return a deterministic YAML patch, or write one by policy, for runtime sources. |
| `sync_source` | Trigger `incremental`, `full`, `validate_only`, or `repair` sync for one source. |
| `sync_all` | Trigger sync for all enabled sources. |
| `record_artifact` | Append one agent-memory record (`session`/`user`/`org` scope, optional `subject`/`supersedes`/`tags`) to the configured `type: memory` source and, by default, index it immediately — the memory is retrievable via `search_context` in the same session. Recall is ordinary search; there is no separate read path. |
| `consolidate_artifacts` | Run one consolidation pass now: archive superseded and TTL-expired memory records (files renamed `.md.archived`, never deleted) and re-sync the memory source so they leave the index. The scheduler runs this automatically; this is the on-demand edge. |
| `list_artifact_candidates` | Memory this region has **proposed** from how it is used, awaiting a decision. These are not memories: nothing listed is retrievable, and nothing becomes retrievable until it is promoted. Each carries the evidence behind it — which rule, how many observations, across how many sessions. |
| `promote_artifact_candidate` | Admit one proposal, making it an ordinary record through the same write path `record_artifact` uses. |
| `reject_artifact_candidate` | Decline one proposal, permanently. The rule that proposed it will not suggest it again. |
| `search_context` | Search graph/search state in `text` (BM25 full-text over chunk content and paths), `graph` (node/relationship labels, types and attribute values), `vector` (embedding similarity; requires `search.embeddings.enabled`, otherwise contributes nothing), or `hybrid` (merged and re-ranked) mode. Also accepts **retrieval criteria** an agent can set per call instead of relying on how the region was configured: `source_name`, `source_names`, `path_prefix`, `exclude_documents`, `source_types`, `exclude_source_types`, `exclude_sources`, `node_types`, `min_score`. `source_names` keeps several sources at once (`["notes", "runbooks"]`); one name means exactly what `source_name` means, and a `source_name` given beside it joins the list. `path_prefix` keeps one file, or everything under one folder, of `source_name` (a path as `browse_source` lists it, matched exactly); like `section` it narrows every arm rather than filtering a ranked page. `exclude_documents` leaves documents out — each a file name (`deploy.md`: every document in scope with that name), a path (`guide/deploy.md`), a `source/path`, or an artifact id; at most 50 names. A name that matches no document at all is refused (`UNKNOWN_DOCUMENT`), and one that matches only documents outside the scope needs nothing doing; the response's `scope` block lists what was left out. `source_types` scopes by the *kind* of source (`repository`, `gdrive`, `web_collection`, …) rather than by name, which is what you want when you do not already know every source in the region; every hit reports its own as `provenance.source_type`, and `describe_retrieval` lists the types present. All optional and additive — an existing caller is unaffected. `snapshot_id` pins the search to a sealed snapshot: the region answers from that state or refuses with `SNAPSHOT_DRIFTED`, naming the sections that moved. `as_of` (a date or an ISO time) searches the past: documents, records and, with Exa, the web as they stood then; left out, the search reads the latest. See [time travel](how-to/time-travel.md). `expand` attaches each hit's **graph neighbourhood** under `hit.graph` — see [raw retrieval with graph expansion](#raw-retrieval-with-graph-expansion). `include_chunks` and `include_graph_neighbors` are accepted for compatibility and do nothing. Each hit inside an [OKF bundle](how-to/okf-bundles.md#what-its-nearest-index-says-at-retrieval) also carries `okf`: what its nearest `index.md` says of it, and a `verdict`. `web` (`true` or an effort) asks the web beside the index, as `POST /search` does: pages read are `origin: "web"` hits, and the `web` block says what was searched and read. `visible_after` takes a write's visibility token: the search waits briefly for that write to be searchable here, and never answers from an older vector copy. |
| `search_context_batch` | Bulk context retrieval: up to 25 `queries` in one call, at most 1,000 hits in total (`queries × max_results`). Every other argument means exactly what it means on `search_context` and applies to every query, and each query is answered exactly as it would be alone. `results` is the merged context — each passage once, ordered **by rank across queries** (every query's best hit, then every query's second), so truncating it keeps coverage of every query; each hit's `batch` block names the query indexes that found it and its best rank. `searches` holds each query's own payload unless `per_query` is false. A `snapshot_id` pin is verified once for the whole batch. `counts.overlap` is how many hits a query shared with an earlier one — high overlap means the queries are paraphrases rather than facets. `expand` is applied once, to the merged `results`; the per-query `searches` are not expanded. |
| `describe_retrieval` | Report how this knowledge base retrieves and what an agent may override per call: default mode and result count, which modes actually work here (`vector` is only offered when a vector index exists), the sources present, the `assistant.retrieval` settings, and one line of help per knob. Call this before guessing at parameters for an unfamiliar region. |
| `preview_retrieval` | Run retrieval criteria and report how they differ from the standing configuration — both result sets plus the delta (added / dropped / kept). Lets an agent test a setting against real content before anyone writes it into `pheasant.yaml`. Read-only: nothing is persisted. |
| `get_relevant_files` | Return files likely needed for a coding task. |
| `ask_knowledge_base` | A synthesized, cited answer from the configured workflow (extractive with no model). Takes `history` (the conversation so far, `[{question, answer}]`, oldest first — the region keeps no chat state), `depth` (`short` / `medium` / `long`, or unset to read it off the question; a pinned `long`, or `"deep"`, is [deep research](how-to/conversations-and-visuals.md#deep-research)), `visual` (`diagram` / `image` / `none`) and `intent` (`knowledge` / `procedural` / `compose`, or unset to read it off the question — `compose` writes a NEW artifact, such as a configuration or set of files, assembled from what the sources document and checked identifier by identifier against them; `@compose` leading the question says the same), plus the retrieval criteria and `memory` `search_context` takes — `path_prefix` included, which keeps every retrieval the answer runs inside one file or folder, and `exclude_documents`. `current_document` and `current_directory` (`source/path`, or an artifact id) are what `@current` and `@dir` in the question mean: the region keeps no UI state, so the caller says what it has open. A name `@exclude` gives that matches nothing is a note in the answer, not a refusal; `scope` says where the answer was allowed to look. The answer carries `route`, numbered `figures` for `[fig:n]` markers, and `visual`. A question about the knowledge base itself ("list all sources", "what links to deploy.md", or anything with `@pheasant`) is answered from the inventory tools instead of a search: `route.intent` is `inventory`, `inventory` holds the tool's result, and a paged listing's `inventory.page.next_question` asks for the next page. `web` (`auto`, the default, follows the region; `fallback`, `always`, `off`) is [web research](how-to/web-research.md) for this answer: cited pages are `type: "web_page"` citations with `url`, `site` and `read_at`, and `web` in the answer says what was searched, read and kept. A first-word keyword (`@table`, `@steps`, `@detailed`, `@search`, `@web` …) shapes the answer; `keywords` says which were read. See [answer length, conversations, visuals and figures](how-to/conversations-and-visuals.md). `attachments` takes `submit_documents` receipt ids: those files are read for this question at once, before they are indexed (no `wait_for_sync`), cited with `origin: "attachment"`, and only for the principal who submitted them; the answer's `confirmation` is `pending` until they are indexed, when the same question asked again with the same attachments reads them from the index ([ask as you add](how-to/ask-as-you-add.md)). `suggestions` holds up to three next questions from the cited sources' guides. `timings` says where the time went: each stage with its start, milliseconds, model and cached and uncached input tokens, and what no stage explains (`search_context` has it too). When `late` is `running`, the disagreement check is still going: read it with `conflicts` (`action: "answer"`). A client that shows progress is told the passages as they are found. |
| `research_knowledge_base` | [Deep research](how-to/conversations-and-visuals.md#deep-research) as a job: the same answer as `ask_knowledge_base(depth="long")` or a question led by `@detailed` / `@deep`. The region plans one search per aspect of the question, follows up on what the evidence names, reads more of each document and writes a sectioned, cited answer; it stops searching once the evidence is sufficient, a follow-up finds nothing new, or the knowledge base holds nothing, and says which. Each answer has the operator's spend limit (default 5; research wraps up at 95% of it) and a region runs a few at once per server (default 2; past it `DEEP_RESEARCH_BUSY`, retryable, refused at once rather than as a failed job). By default it returns a job; follow it with `wait_for_job` or `get_job`. The result is `answer`, `answer_mode`, compact `citations` (`[{index, source, path, section}]`), `steps` (the research trail), `research` (`{mode, spend: {limit, spent, enforced, unpriced_models}}`), `route`, `models`, `error`. `wait=true` blocks and returns it directly. Takes `question`, `source_names` / `source_name`, `history`, `session`, `principal`, `options`. MCP only: over HTTP the same work is `POST /assistant/chat` with `depth: "long"` and its resumable stream. |
| `compose_artifact` | Offload building a **new artifact** — a configuration, script, module or set of files assembled from parts the sources document — to the region. The same composition as `ask_knowledge_base(intent="compose")`: one search per component, each component's own reference page read, the whole artifact written in one pass, then checked (arguments against their component's page, required arguments, undeclared references, invented types, omitted components, components that would not do what the request says they are for) and corrected in an edit of the draft. By default it returns a job at once; follow it with `get_job` (a composition of two dozen components takes minutes). The job's `result` is compact: `summary`, `files` (`[{name, language, content}]`), `not_covered` (what the sources do not document), `citations` (`[{index, source, path, section}]`), `trace` (plan, review, edits), `route`, `error`. `wait=true` blocks and returns it directly. Takes `request`, `source_names` / `source_name`, `previous_job` (revise an earlier composition: the region edits its artifact from that job, keeping what the request does not change, so a revision sends only the changes — your validator's errors, a design fix; `dropped_from_previous` in the result lists component types the revision no longer declares), `history` (the same for a job the region no longer holds), `principal`, `options`. While a job runs, `get_job`'s `progress.phase` names the last workflow step it finished and its `log` lists every step so far. MCP only: over HTTP the same work is `POST /assistant/chat` with `intent: "compose"`. The [`pheasant-compose` skill](https://github.com/esatt10/pheasant-kb/blob/main/.agents/skills/pheasant-compose/SKILL.md) covers writing the request and iterating with a validator. |
| `create_visual` | A visual grounded in the knowledge base, in whatever shape the request needs, or the images it holds. `request` says what to draw and from what viewpoint; `node_ids` (up to 12 chunk or file ids) draws from exactly those passages — "visualize this passage", or redraw the same evidence as another shape — and without them the region searches for the request. `kind`: `flow`, `sequence`, `hierarchy`, `mindmap`, `concept`, `cycle`, `timeline`, `swimlane`, `layers`, `groups`, `table`, `quadrant`, `chart`, `canvas`, the UML `class`, `activity`, `state` (state machine) and `usecase`, or `image` (everyday names such as "org chart", "2x2" or "class diagram" work too). Every node, edge, lane and cell lists the passages (`cites`) that support it; an unsupported element is `inferred`, a chart value no cited passage states is unverified, and a mostly-inferred visual is declined with a reason. `visual.mermaid` is the Mermaid export where Mermaid has the shape (`visual.markdown` for a table); `visual.redraw` carries the `node_ids` to redraw it. With no model connected the visual is the graph's own edges. |
| `assess_evidence` | Whether *your* evidence answers a question, for an agent doing its own retrieval with `search_context`: pass `question` and the passages you hold (`[{text, title}]`, up to 24) and, optionally, your `answer`. The region asks the same typed questions its own agent loop asks, through the OpenAI Decisions API, and returns `sufficient` (verdict, probability, threshold), `missing.kind` when it is not (`content`, `location`, `kind`, `absent`), per-passage `relevant`, and for an answer `grounded` / `responsive` / `accepted`. Nothing is read from the index. Refused with `DECISIONS_NOT_CONFIGURED` without an OpenAI key (or with `assistant.decisions.mode: off`), and with the retryable `DECISIONS_UNAVAILABLE` when the endpoint did not answer. |
| `get_image` | An indexed image as MCP **image content** plus its caption and path, so a vision-capable agent can look at what a document shows. `node_id` comes from an answer's `figures`, an `image` search hit, or `create_visual`. Raster formats only. Also readable as the resource `pheasant://knowledge-bases/{kb_id}/media/{node_id}`. |
| `get_graph_neighbors` | Traverse graph neighbors with true depth-aware BFS along outgoing edges (two hops by default), structural `contains` edges first. `edge_types` keeps only those edges; `exclude_edge_types` and `exclude_node_types` prune the walk itself, as on `GET /graph/neighbors`; `max_nodes` bounds it (set it when starting from a `directory` or `source` hub). Any search hit's `node_id` or `chunk_id`, or an expanded neighbour's `node_id`, is a valid start. |
| `get_graph_slice` | The induced sub-graph around a node: `nodes`, every link between any two of them, each node's hop distance (`depths`) and `truncated` when `limit` was reached. The same operation as `GET /graph/slice` and the `graph-slices` resource, now callable with bounds and exclusions. |
| `get_file_summary` | Return a compact summary and provenance for a file. |
| `get_repo_map` | Return repository structure, important modules, and dependencies. |
| `explain_node` | Explain a graph node and why it matters. `wiki` holds its page and citations when the wiki has one. |
| `list_wiki_pages` | The [wiki](how-to/living-wiki.md)'s pages with summaries, and what the wiki is doing. `query` finds one by its words |
| `read_wiki_page` | One page: sentences with citations and marks, sources, related pages and what changed |
| `manage_wiki` | Look after the wiki: `held`, `publish`, `turn_down`, `edit`, `undo`, `pin`, `drop`, `keep`, `note`, `estimate`, `build` with a `limit`, `pause`, `resume`, `remove`, `restore`, `export` |
| `get_sync_status` | Return queue, lock, error, freshness, and connector checkpoint status. |
| `get_sync_history` | Return runtime registration, sync, promotion, disable, and removal audit events. |
| `record_evidence` | Record what came of a result this region returned: `cited`, `selected`, `explicit_accept`, `explicit_reject`, `downstream_success`/`failure`, or a `deterministic_validation_pass`/`fail`. The only way *proof* enters the region — retrieval already records what was served, and only the caller knows whether it helped. Being served is not evidence of usefulness and **not** selecting something is not evidence against it, so an agent that reports nothing lowers the evaluation's coverage rather than corrupting its conclusions. See `pheasant://evaluation/taxonomy`. |
| `start_evaluation` | Start an effectiveness batch and return a job id, not a report — a batch is minutes of work. Poll `get_evaluation_status`. Safe to call twice: the run takes the region's lease and is content-addressed, so a second call joins the batch in flight rather than starting a competing one. Measures the `knowledge_base` given (a pooled one replays only its own sources and its own questions). |
| `get_evaluation_status` | How far a batch has got: `phase`, cohort/variant replays done against planned, `attempts` (above 1 means an earlier attempt was interrupted and this one resumed it), and the terminal status. Read from `/state`, so it answers for a run this process did not start and for one whose container has stopped — a run whose heartbeat expired reports `interrupted` rather than pretending to still be working. Also `state` (`off`, `collecting`, `due`, `queued`, `running`, `interrupted`, `ready`, `failed`) with `reason`, `next_step` and `questions` / `needed`, identical to `GET /evaluation/status`. |
| `get_evaluation_report` | Return the latest knowledge-effectiveness report: the health vector, the hard gates, learned-versus-holdout generalization, candidate decisions, the stated limitations, and the actions the report permits. Every number carries its denominator; one that could not be computed reports `insufficient_evidence`, never `0.0`. |
| `start_retrieval_tuning` | Find **which step** of retrieval is failing, and tune the parameters that reach it. Returns a job id, not a report. `diagnose_only=true` runs the first movement only — it attributes every miss to the stage that lost it (lexical arm, a filter, the fusion, the cut) and proposes nothing, which is the right first call: it can tell you the failures are somewhere no retrieval parameter reaches. `apply=true` lets a winner that passed every gate become the fleet's live ranking; off by default, because producing a bundle changes nothing and applying one re-ranks every replica. |
| `get_retrieval_tuning_status` | How far a tuning batch has got: `phase`, units done against planned, `attempts`, terminal status. Read from `/state`, so it answers for a batch this process did not start and one whose container has stopped; an expired heartbeat reports `interrupted` and the next attempt resumes from its trials. |
| `get_retrieval_diagnosis` | Where retrieval loses documents, by pipeline stage, with the denominator and — per stage — whether a parameter can reach it at all. A stage marked `reachable_by_tuning: false` (a document that was never indexed, say) is a statement that no ranking work will help; that is the most useful thing this reports. |
| `get_retrieval_parameters` | What this region ranks with, whether the values come from `config` or an applied `bundle`, and the full tunable space with each parameter's stage and bounds. A ranking nobody expects is most often a bundle somebody applied, and this is where that shows. |
| `list_tuning_bundles` | Configuration bundles this region has produced, and which one is live. Each carries the decision, gates and comparisons behind it. |
| `apply_tuning_bundle` | Make a bundle this region's live retrieval overlay. **Fleet-scoped**: one row in `/state`, resolved by every replica within its refresh window. There is deliberately no per-principal or per-request variant — parameters that varied by caller would make two agents disagree about what the region contains. Reversible. |
| `rollback_tuning_bundle` | Stand the active overlay down; the region returns to its configured values. What the bundle replaced is stored on it, so this does not depend on anyone remembering what the config used to say. |
| `get_readiness_contract` | What this build supports, with a digest a harness can pin. **Read this before hard-coding a tool name or assuming a capability.** Every row names the readiness gap it closes and reports `proven`, `supported`, `declared_untested` or `unsupported` — and an unsupported row carries its reason, because "this region cannot" and "this region did not mention it" call for different responses. Also publishes the refusal-code table: this transport carries a string and nothing else, so an agent maps a refusal's text onto a machine-readable code here. |
| `run_readiness_check` | Probe this region and return the go/no-go verdict per gate set. Performs real work — it submits documents to a scratch source it owns, indexes them, seals snapshots and runs searches — and never writes to a configured source or to memory. A gate set with skipped gates reports `null`, not `true`: an unchecked box and a failed one are equally disqualifying for a result somebody will publish. |
| `submit_documents` | Persist documents with an idempotency key and one receipt per item. Refused with `KNOWLEDGE_BASE_FULL` when the knowledge base is at its size limit (as `add_source` is). Re-submitting under a key this region has already seen folds onto the receipt it wrote rather than making a second copy. **Acceptance is not searchability** — sync the source, then call `acknowledge_ingest`. |
| `get_ingest_status` | Receipts: `accepted`, `indexed`, `rejected` or `failed`, per submitted item, with the error code and retryability of anything refused. |
| `acknowledge_ingest` | Cross the index barrier for receipts whose artifacts now exist. Read from `artifacts` rather than from what a sync reported, because a sync's summary is a claim about what it did and this is a question about what the region holds. |
| `get_index_queue` | Outstanding index tasks and whether an indexer has claimed each one. On a fleet `sync_source` answers `status: queued` — the sync was **published, not run** — and until an indexer claims it the task is `awaiting_claim` with a growing `waiting_seconds`. Other states: `retry_scheduled`, `claimed`, `claim_lapsed` (its indexer stopped heartbeating) and `dead`. On NATS `listing` is `"ledger"`: the tasks are the syncs requested through the region's request ledger (each with a `request_id`; `cancel_sync` reaches them), while `depth` counts the broker's messages. `listing: "unavailable"` means it cannot list them at all, so an empty `tasks` there is not "nothing waiting". |
| `get_indexing_timings` | Time from change detection to sync end, including interrupted runs. The legacy `visible_ms` measures time from commit to sync end. Use `wait_for_visible` for reader confirmation. Each committed document contributes a timing row when available. The response reports p50/p95/p99 milliseconds per stage (`queue_ms`, `lane_wait_ms`, `prepare_ms`, `commit_ms`, `visible_ms`, `total_ms`) for the knowledge base and each source, over the last `hours` (default 24, at most the 14-day retention). A stage that does not apply (nothing is queued on a standalone region) is `null`, never 0. `recent` lists the latest documents with their own timings. Same operation as `GET /indexing/timings`. |
| `list_activity` | Every action this region knows about as **one item with one lifecycle**: `requested`, `waiting` (published, no indexer has it yet; `retry` / `lapsed` say why it is waiting again), `claimed`, `running` (with `progress`), `stalled`, `attention` (nothing is running and a person has to decide, such as pages a site refused; `active` is false and `attention` says what and why) and `done` (with `outcome`: `succeeded`, `failed`, `cancelled`, `dead`). A sync's queue task and the job that runs it share one `id` from waiting to done, and the job that only published it is folded in, so nothing is counted twice. Each item says which surface started it (`origin`: `ui`, `api`, `mcp`, `cli`, ...), its source and who claimed it. `active_only` drops finished items; `version` changes whenever anything a reader would see changes. Same operation as `GET /activity`; `GET /activity/stream` sends the same snapshot as server-sent events. |
| `list_artifacts` | Kept artifacts, **newest day first, then person, then time**; `owner`, `conversation_id`, `kind` narrow it and `archived: true` lists what retention archived. Keeping is **opt-in**: `save_artifact`, `save: true` on `ask_knowledge_base` / `compose_artifact`, or every composed answer while the region's `auto_save` is on (`configure_artifacts`). They are **knowledge**: each lands in the `artifacts` source at `<yyyy>/<mm>/<dd>/<owner>/<session>/<title>--<id>/` -- its files, a `README.md` whose Sources link every document it cites (the graph's `references` edges), and `report.html` when it holds a diagram -- indexed on the beat at most every `index_interval_seconds` and never at save time, so `index_status` is `pending` until then. Each entry is `{id, kind (files/report/thread), title, created_at, owner, conversation_id, channel (ui/api/mcp), folder, files, has_visual, index_status, trace: {intent, keywords, accepted, degraded, trace_id}}`, without contents. Same operation as `GET /artifacts`. |
| `get_artifact` | One kept artifact with its contents: the listing entry plus `payload` (`question`, `summary`, `files: [{name, language, content}]`, `not_covered`, `citations`, and a report's `answer`). Declares the artifact view (`ui://pheasant/artifact-view.html`, below), so a host that renders MCP Apps shows it the way pheasant does. When it quotes a served knowledge base, `validity` says whether each passage is still served as quoted and which citations are no longer provable; `recheck=true` checks now. Same operation as `GET /artifacts/{id}`. |
| `save_artifact` | Keep a report, a set of files or a whole conversation: `title`, `markdown`, `files` (`[{name, language, content}]`), `kind` (`report` / `files` / `thread`), `session` (the conversation it is filed under), `turns` for a thread (`[{question, answer: <the ask_knowledge_base result>, visual?}]`, each kept with its trace and citations, a compose turn's files included), and `visual` + `citations` to keep a diagram `create_visual` returned (the MCP App view's **Save** sends the diagram as drawn, redraws included). Every kept answer carries `trace`: conversation, channel, ids, keywords, intent, `confidence` (the loop's `decisions`, `accepted`, `degraded`) and `steps`. Same operation as `POST /artifacts`. |
| `view_artifact` | The artifact, or one `file` of it, as a self-contained HTML page in pheasant's style: without `file` the whole artifact as one report (its diagram drawn by the knowledge view, embedded); with `file`, `mode: "code"` (the source, highlighted in pheasant's syntax colours) or `"preview"` (an `.html` file running, `.md` rendered, `.svg` as a picture). `theme` `light`/`dark`, or omitted to follow the reader's system. Every page carries a policy that lets it run its own inline scripts and fetch nothing. Same renderer as `GET /artifacts/{id}/view`, the web UI's viewer and the downloads. |
| `export_artifact` | The artifact as a file to save: `format` `markdown` or `html` (`{filename, media_type, content}`) or `zip` (every file at its path, a README and the HTML report, as `{filename, media_type, base64}`); with `file`, that one file exactly as written. Same operation as `GET /artifacts/{id}/export`. |
| `delete_artifact` | Delete a kept artifact and remove its files from the index, as `archive_documents` would; it cannot be undone. Same operation as `DELETE /artifacts/{id}`. |
| `delete_artifacts` | Delete many at once by `ids`, or by `owner` / `session` / `kind` / `before`; `dry_run` defaults to **true** and lists what would go. At most 500 per call; a selection naming nothing is refused. Same operation as `POST /artifacts/delete`. |
| `archive_artifacts` | Archive the same selection (out of search and the graph, kept, restorable), or `restore: true` to land them again from their records. Retention does the same on its own. Same operations as `POST /artifacts/archive` / `/artifacts/restore`. |
| `create_draft` | Start a [grounded draft](how-to/grounded-drafts.md) from `request`, `outline` or `text`, kept to `source_names` and `path_prefix` when given. Returns up to three `questions`, the `assumptions` made and an `outline` with the passages behind each section; nothing is written unless `skip_questions`. With `draft_id` it shapes the same draft: `answers` (`intent`, `reader`, `scope`, `latitude`) and `outline`. `latitude` is `strict`, `minimal`, `moderate` or `creative`. Same operations as `POST /drafts`, `POST /drafts/{id}/brief` and `PUT /drafts/{id}/outline`. |
| `get_draft` | One draft: sections, sentences with their `state`, sources, unmet `ready` rules and `follow_ups`; `full` adds passage text and claims. Without `draft_id`, the recent drafts. Same operation as `GET /drafts/{id}`. |
| `write_draft_section` | Approve the outline and write every empty section, or `section` alone, as a job (`wait` blocks). `markdown` sets a section's text instead: `[n]` cites source n, and a sentence without one is marked as added, unless `written_by` is `person`. Same operations as `POST /drafts/{id}/write` and `PATCH /drafts/{id}`. |
| `check_draft` | The sentences that need work (`partly`, `not_backed`, `stale`) and why, missed rules, gaps, conflicts and follow-ups. Unchanged sentences are not checked twice. Same operation as `POST /drafts/{id}/check`. |
| `fix_sentence` | One change to one sentence: `trim`, `find_support`, `rewrite`, `edit`, `mine`, `remove`, or `undo` for the draft's last change. Same operations as `POST /drafts/{id}/sentences/{sid}/fix` and `POST /drafts/{id}/undo`. |
| `export_draft` | The draft as `md`, `json`, `html`, `pdf`, `docx`, `pptx` or `zip`; `save_version` keeps all six and makes one copy searchable. Same operations as `GET /drafts/{id}/export` and `POST /drafts/{id}/versions`. |
| `get_artifact_settings` | How the region keeps artifacts: `enabled`, `auto_save` (default off), `index_interval_seconds`, `yield_to_content`, `retention_days`, `retention_kinds` -- in force, the config's defaults, and who changed what. Same operation as `GET /artifacts/settings`. |
| `configure_artifacts` | Change those for every replica at once (they live in `/state`, over the config). Same operation as `PUT /artifacts/settings`. |
| `configure_web_research` | The region's [web research](how-to/web-research.md): with no `mode` or `keep` it says what is in force (`settings`, `connected`, `source`); `mode` (`off` / `fallback` / `always`) and `keep` (keep the pages answers cite) change it for every replica, which needs `settings.manage`. One question overrides it with `web` on `ask_knowledge_base` (`auto` / `fallback` / `always` / `off`). Same operations as `GET` / `PUT /research/settings` and `@web on\|off\|status` in the chat. |
| `configure_web_search` | The workspace's [Exa](how-to/exa.md) settings (`exa_connection`, `exa_workspace_monthly_cap_dollars`, `exa_features`, `reset`); no arguments describes them. Changing needs `security.manage`. Same as `GET` / `PUT /research/workspace`. |
| `list_exa_calls` | The Exa query and cost log, newest first, with `knowledge_base`, `feature`, `workspace` (operator only), `days`, `limit`, `before`. `security.manage`. Same as `GET /research/exa/calls`. |
| `get_exa_spend` | Exa spend by workspace, knowledge base, feature, day and outcome over `days`. `security.manage`. Same as `GET /research/exa/spend`. |
| `preview_exa_webset` | Show an Exa Webset's title, entity, criteria and enrichments before linking (`knowledge_base`, `webset_id`, `connection`). |
| `link_exa_webset` | Link an Exa Webset read-only as a source that syncs into documents and `table/*.csv`. Same as `POST /sources/exa-websets`. |
| `conflicts` | Pairs of cited documents that answers found disagreeing (`assistant.conflicts`): the claim, a quote and date from each side, and the stance (`conflicting`, `outdated`, `misinformation`). `action: list` (default) takes `status` (`open`, `resolved`, `all`), `source_name`, `limit` and `offset`. `action: answer` with an answer's `late.answer` as `run_id` says what its late checks found (`wait_seconds` up to 20). With `conflict_id`, `prefer` ranks `side` `a` or `b` first for that claim, `archive` removes that side's document as `archive_documents` does, and `dismiss` says it is not a disagreement; deciding one needs `artifacts.manage`. Same operations as `GET /conflicts` and `POST /conflicts/{id}/resolve`. |
| `get_speed` | Median and 95th percentile time of each stage of answers, searches and agent steps over `days` (default 7, at most 30), by surface (`ui`, `api`, `mcp`, `a2a`, `cli`). Same operation as `GET /speed`. |
| `configure_answer_reuse` | Answer reuse (`assistant.reuse`): with no arguments it says what is in force and how many answers are kept; `mode` (`off` / `auto`) and `ttl_seconds` change it for every replica (`settings.manage`). Under `auto` a repeated question by the same person, in the same scope, whose search finds the same documents at the same versions is served its kept answer with no model call; `reuse` in the answer says whether it was, and every answer's `receipt` says what it took (seconds, model calls, tokens, cached share; cost for an operator). Same operations as `GET` / `PUT /assistant/reuse/settings`. |
| `list_workplace_bindings`, `bind_workplace_channel`, `unbind_workplace_channel` | (The `workplace` extension.) Which sources `@pheasant` answers from in a Slack or Teams channel, and where `@pheasant save` keeps its threads. Binding and unbinding need `settings.manage`. Same operations as `/workplace/bindings`. |
| `set_notice_delivery` | (The `workplace` extension.) Send your watch and gap notices (`watch_change`, `watch_notice`, `gap_assigned`; `[]` stops them) as messages to your linked Slack or Teams account, with quiet hours (`HH:MM` in `tz`). Same operation as `PUT /workplace/delivery`. |
| `capture_page`, `add_page` | (The `capture` extension, agent profile and `/mcp/capture`.) Keep a page in your default knowledge base: `capture_page(url, html\|markdown\|text, note, highlights, knowledge_base, private)`, `add_page(url, markdown, knowledge_base)`. One receipt; the same URL again updates one document and keeps a version. Same operation as `POST /captures`. |
| `get_capture_guide` | (The `capture` extension, agent profile and `/mcp/capture`.) How to use captures, trail and agent research in this region, from the caller's own state: the steps with their commands, what is switched off here and example questions. Call it when someone asks how to use them. Same as `GET /capture-guide`. |
| `list_captures`, `get_capture` | (The `capture` extension.) Your captures, by `origin`, `url` or knowledge base, and one with its highlights and versions. Same as `GET /captures`. |
| `ai_history` | (The `capture` extension.) Your own AI conversations, private to you: `view` is `timeline`, `channels`, `sessions`, `topics`, `products`, `conversation` or `changes`, with the filters `channel`, `topic`, `session`, `conversation`, `product`, `voice`, `since`, `until` and a `cursor`. `action` renames, joins, splits, moves, pauses, resumes or undoes; `forget` returns a link for the person. Same as `GET /ai-history/{view}` and `PATCH /ai-history/{kind}/{id}`. |
| `get_context_channel` | (The `capture` extension.) A channel's brief or exchanges within `max_tokens`, each line with who said it. Name a `channel` or `repository`; narrow by `topic`, `query`, `voices`, `since`, `until`. Same as `POST /ai-history/context`. |
| `watch_question` | Watch a question, so its answer is checked again after each sync. `question` is answered once and kept as a `question` artifact; anyone watching the same words (case and spacing aside) joins that artifact. `artifact_id` watches any saved artifact instead: only a question is re-checked, but every watcher is told before it is deleted, archived or retired. `sources` limits the re-check (empty: the sources its answer cited). Returns the watch with `created_question` and `already_watching`. Same operation as `POST /watches` and the chat's `@watch`. See [watched questions](how-to/watched-questions.md). |
| `list_watches` | The caller's watches, unread changes first: `version`, `unread`, `state` (`active` / `paused` and why), `watchers`, `checked_at`, `changed_at`, plus `unread_notices`. `state` filters. Same operation as `GET /watches`. |
| `update_watch` | Pause (`state: "paused"`) or resume (`"active"`) one watch, or mark its changes seen (`seen: true`). Same operation as `PATCH /watches/{id}`. |
| `unwatch` | Stop watching one question (`watch_id`, which is the artifact's id) or `"all"`. Only the caller's watch ends; the artifact, its versions and other people's watches stay. A second call answers `status: "not watching"`. Same operation as `DELETE /watches/{id}` and the chat's `@unwatch`. |
| `list_watch_changes` | A watched question's answer versions, newest first: the answer `before` and `after`, the `documents` added, modified and removed that caused the re-ask, the `citations`, and whether the caller has seen it. Same operation as `GET /watches/{id}/changes`. |
| `list_watch_notices` | What was removed or paused under the caller's watches: the question and its last answer (copied, so a notice outlives the artifact), the `reason` (`deleted`, `deleted_bulk`, `archived`, `archived_retention`, `folder_removed`, `thread_deleted`, `output_retired`, `access_lost`, `restored` ...) with a readable `label`, who acted, and whether it can be restored. Same operation as `GET /watches/notices`. |
| `mark_watch_notices_read` | Mark notices read: `ids`, or every unread one. Same operation as `POST /watches/notices/read`. |
| `verify_answer` | Vouch that a watched answer is right for `days` (30, 90 or 180, default 90; null for "until its evidence changes"), or `remove=true` to take it back. It lapses to `needs_recheck` when a document behind it changes; it never decides who may read it. Same operation as `POST /watches/{id}/verify`. |
| `list_verifications` | Every verified answer, optionally by `state`. Same as `GET /verifications`. |
| `default_knowledge_base` | Read or set your default knowledge base, where uploads land when none is named. Same as `GET`/`PUT /me/default-knowledge-base`. |
| `set_visibility` | Make a knowledge base, folder or document private or shared; private needs forced row security. Same as `PATCH /knowledge-bases/{id}` and `PATCH /documents/private`. |
| `set_source_owner` | Give a source to an owner (an email), or clear it. Same as `PUT /sources/{name}/owner`. |
| `refresh_source_permissions` | Re-read a Drive or SharePoint source's sharing as a sync, without re-reading text. Same as `POST /sources/{name}/permissions/refresh`. |
| `list_audit_events` | The append-only audit trail (Admins), filtered by `actor`, `action`, `action_prefix`, `entity_type`, `knowledge_base`, `via`, `since`, `until`. Same as `GET /audit`. Every change an agent makes through MCP is recorded with `via: "mcp"`. |
| `get_region_controls` | The operator's controls over this knowledge base (Admin): `access.suspended` (the kill switch) with its reason, and `spend`, this calendar month's chat, judgement and embedding spend against its `limit` (default 500), `percent_used`, `reached` and `resets_on`. The amounts are an operator admin's; others get `null` and the percentage. `can_change` says whether the caller may change them. Same operation as `GET /region/controls`. |
| `set_region_controls` | Suspend or restore access (`suspended`, `reason`) or set the month's spend limit (`monthly_spend_limit`, a number, or `"default"` for the deployment's), what one deep-research answer may spend (`deep_answer_spend_limit`) and how many run at once per api process (`max_concurrent_deep_answers`), and how many answers of any kind one api process runs at once (`max_concurrent_answers`, 1 to 256; past it a question waits briefly, then `ASSISTANT_BUSY`), each a number or `"default"`. Operator admin only (`OPERATOR_REQUIRED` otherwise). While suspended every caller but an operator admin is refused with `ACCESS_SUSPENDED`; at the limit model calls are refused with `SPEND_LIMIT_REACHED`. Same operation as `PUT /region/controls`. |
| `get_telemetry_status` | Where this region's telemetry goes and what it records (Admin): `destinations` (Prometheus, stdout span lines, the OTLP collector with its protocol, whether this process exports and its sampling ratio, and Azure Monitor / Application Insights, `via` a connection string or Container Apps' managed OpenTelemetry agent), `recording` (UI events, the interaction ledger and its stage digest, usage metering, log export), every `signal` the region emits by name, KQL `queries` for Log Analytics, and each installed extension's summary with its Admin tab and its `cost` (the extension's usage channel, priced exactly as `get_usage` prices it). `answered_by` names the process. Collector addresses are an operator admin's (`addresses_shown`). Same operation as `GET /telemetry`. |
| `test_telemetry_destination` | Send one test span to `prometheus`, `stdout`, `otlp` or `azure_monitor` (operator admin; `OPERATOR_REQUIRED` otherwise) and get `outcome` (`sent`, `not_configured`, `refused`, `unreachable`, `unavailable`), `trace_id` and, for a collector, the KQL `query` that finds it in Application Insights. Same operation as `POST /telemetry/test`. |
| `get_region_status` | Whether the region is fully awake after scaling up from idle, and if not, what is still starting. `status` is `ready` (nothing to wait for), `waking` (a part is still starting: calls that need it may fail, so wait and retry), `warming` (everything answers, but the database is still reloading its cache after waking, so the first answers may be slower) or `unavailable` (a part still silent long after a wake should have finished). `components` gives each part (`database`, and `graph_service` on a fleet) with its state and a sentence; `elapsed_seconds` is how long this wake has taken so far and `typical_seconds` how long one usually takes. While the database itself is starting, MCP calls are answered by the api's wake gate with HTTP 503, `code: "REGION_WAKING"` and `Retry-After`. Same operation as `GET /region/status`. |
| `region_upkeep` | Preview a tidy (`action: preview`), list held items (`held`) or restore one (`restore` with `item_id`). An agent cannot apply a tidy or remove a held item early; the answer carries the page where a person can. Same operations as `/region/upkeep*`. |
| `list_models` | The answering, judgement and embedding models the region offers and the default of each. Pass an `id` as `model` / `decision_model` to `ask_knowledge_base`. `embedding.state` says whether the index is in the selected embedding model's space (`ready`) or still being re-embedded. Same operation as `GET /models`. |
| `select_embedding_model` | Switch the embedding model the whole region indexes and searches with (application Admin). Every chunk already indexed is re-embedded; no source is re-read. Same operation as `PUT /models/embedding`. |
| `get_model_routing` | Saved automatic routing settings, low/medium/high reasoning defaults, and `can_save`. Same operation as `GET /models/routing`. |
| `configure_model_routing` | Save region defaults (Contributor/Admin): `configuration` has `mode` (`openai`, `anthropic`, `custom`, `off`), `models` (custom catalog IDs), optional `criteria` and `reasoning_levels`. For a session/runtime override available to Readers, pass that object as `model_routing` to `ask_knowledge_base`; omit `model`. The decision model receives the runtime rubric and eligible model choices. Same save operation as `PUT /models/routing`. |
| `list_access` | Who has access, the roles the caller may grant, and the connected organizations (with `security.entra.delegated_access`). A Contributor sees their own organization; a Reader is refused. Same operation as `GET /access`. |
| `grant_access` | Give a person a role by sign-in name, or change it. An Admin grants Admin, Contributor or Reader; a Contributor grants Contributor or Reader in their own organization (`ACCESS_ROLE_NOT_GRANTABLE` above that). Returns the sign-in link to hand them. Same operation as `POST /access/grants`. |
| `revoke_access` | Remove a person's access; their sessions, personal keys and connected clients stop within seconds. Same operation as `DELETE /access/grants/{id}`. |
| `offboarding` | Withdraw or restore a person's access and limit sessions (Admin). `action`: `list` (people disabled by an Admin or the identity provider), `disable` / `enable` a `person` (sign-in address or object id; disabling revokes every session, key and MCP token), `sessions` (the limits; with `session_hours` or `session_idle_minutes` it shortens them, `0` resets). Same operations as `/access/disabled` and `/access/sessions`. |
| `manage_media` | Pages, pictures and recordings in a knowledge base ([how-to](how-to/pages-pictures-video.md)). `action`: `status` (what waits and its cost), `approve` (Admin), `retry`, `mark_sponsor`, `unmark_sponsor`, `source`, `settings`, `change_settings`, `found`, `add_found`, `dismiss_found`, `note`, `drop_note`, `google_notes`, `remove_links`. Times are in seconds. Same operations as `/media/*`. |
| `check_media_link` | What adding a video, sound or podcast link would do: what becomes searchable, its length and its cost. Adds nothing; `add_source` adds it. Same operation as `POST /media/links/check`. |
| `search_videos` | Find public videos with a connected video search; results are not kept. Same operation as `POST /media/search`. |
| `set_guard_policy` | The sensitive content guard's policy for a knowledge base ([how-to](how-to/content-guard.md)). With no `changes` it reads it: per category action, detectors, the GTM business contact exception and finding counts. With `changes` (Admin) it sets `enabled`, `actions`, `custom_patterns`, `disabled` for the knowledge base, or `business_contact_exception` for the workspace; secrets and identifiers can never be `allow`. Audited. Same operation as `GET`/`PUT /guard/policy`. |
| `list_sensitive_findings` | Documents the guard flagged: detector, category, lines, count, outcome (`masked`, `held`, `blocked`, `allowed`), any exception; never the values. Filters `source_name`, `category`, `severity`, `status`, `exception`. Same as `GET /guard/findings`. |
| `resolve_finding` | `release` (index a held document, masked), `dismiss`, or `erase` (remove the document and keep it out of every sync) one flagged document (Admin). Audited. Same as `POST /guard/findings/resolve`. |
| `scan_for_sensitive_content` | Record findings in documents indexed before the guard was on, from their stored text; changes nothing (Admin). Pages by `next_offset`. Same as `POST /guard/scan`. |
| `connect_organization` | Let a customer's Microsoft Entra tenant sign in (Admin): its tenant id, optional domains and a default role (Reader or Contributor) for every member. Returns the admin-consent link its directory admin opens once and the sign-in link for its people. Same operation as `POST /access/organizations`. `workspace` (operator admin) binds the tenant to one [company workspace](how-to/workspaces.md). |
| `workspaces` | The [company workspace](how-to/workspaces.md) the call is served in (`current`), and for an operator admin the region's workspaces: `list`, `describe`, `create` (bound to one Entra tenant), `update` (rename, rebind, home knowledge base, suspend) and `place` (the fleet stack it belongs on). `GET/POST/PATCH /workspaces*`. |
| `disconnect_organization` | Disconnect an organization and remove every grant made to its people (Admin). |
| `set_default_models` | Choose the region's default answering (`chat`) and judgement (`decision`) models by `list_models` id (Admin); `"deployment"` returns a kind to the deployment's default. Same operation as `PUT /models/defaults`. |
| `list_usage_sessions` | The sessions behind the usage totals (Admin), newest first, for a `person`, `organization` or `model` over `days` (`calls`: `questions` by default, or `all`; `match`: a wildcard search over each call's question, answer, operation and session, `*` any characters and `?` one), with a KQL query for their spans and how far back the ledger reaches. Same operation as `GET /usage/sessions`. Narrowed further by `modality` (the surface: `ui`, `api`, `mcp`, `cli`, `internal`, `gtm`, `indexing`), `operation`, `client`, `token`, `kind` and `job`; `calls` also takes `actions` and `jobs`; a page ends at `next_cursor`, passed back as `before`. |
| `get_usage_session` | One session's calls (Admin): each question and answer, its models and route, the steps it took with tokens and timings, and a KQL query for its spans; with `match`, only the calls it finds. Same operation as `GET /usage/sessions/{session}`; the JSON-lines export is HTTP only. Takes the same filters as `list_usage_sessions`; `session` may be left out when `job` is given (one job's rows and the call that started it); a page ends at `next_cursor`, passed back as `after`. Each call carries its depth in the trace, kind, client, models, tokens and cost. |
| `get_model_prices` | What each catalog model costs per million tokens (operator admin): `catalog`, any runtime `override`, `effective` (charged now; null is unpriced), and `history` (who changed which price, when, from what to what). Same operation as `GET /models/prices`. |
| `set_model_prices` | Set or clear prices by catalog id (operator admin): `prices` maps an id to `{input, output, cached_input}` (omitted fields keep the catalog's) or null for the catalog's price. Applies to calls made after it; what was already spent keeps its price. Same operation as `PUT /models/prices`. |
| `export_usage` | The Usage tab's measures as one file (Admin): `format` `csv` is a ZIP (`encoding: base64`) of one CSV per section of `get_usage` plus `spend.csv` (this month's spend against its limit, and whether access is suspended) and `report.json`; `json` is one document (`encoding: utf-8`). Returns `filename`, `media_type`, `encoding`, `content`, `bytes`. Same operation as `GET /usage/export`. |
| `export_usage_traces` | The ledger rows behind the totals as JSON lines (Admin), filtered as `list_usage_sessions` is or for one `session`, in pages of 2,000 (`offset`, `has_more`, `next_offset`), taking the same filters. The same rows as the HTTP JSONL downloads. |
| `get_usage` | What the region was used for over the last `days` days (Admin): tokens by model, questions, searches, people, organizations, answer and search p50/p95, and size against its ceiling. Cost is at the operator's stated prices and null unless the caller operates the region. Same operation as `GET /usage`. |
| `list_fleet` | The knowledge bases the caller administers in this fleet, how many slots are free, and capacity requests; the operator sees every slot with its usage. Same operation as `GET /fleet`. |
| `create_knowledge_base` | Create a knowledge base. `placement: pool` (the default where the region is not in a fleet) makes one on this region's shared resources at once (`sources.manage`): `ttl_days` archives it after that many days (0 never), `visibility: owner` hides it, `template: copy` with `copy_from` copies another's sources, `sources` adds paths or URLs as `add_source` does, `workspace` (operator admin) names the company workspace it joins. Same operation as `POST /knowledge-bases`. `placement: slot` claims a free fleet slot instead (Admin): the caller and `admins` become its Admins, and `FLEET_NO_CAPACITY` means none is free (`POST /fleet/knowledge-bases`). |
| `manage_knowledge_base` | Describe or change a knowledge base created on this region (`sources.manage`; another person's also needs `security.manage`). `action`: `describe`, `update` (`ttl_days`, `pinned`, `description`, `visibility`), `archive` (read-only, reversible), `restore`, `remove` (sources removed after the grace period), `remove_now` (Admin: no grace period, `confirm` its id), `cancel_removal`, `access` (who can open it) or `set_access` (`visibility`, `owner`, `add_members`, `remove_members`, changed together and checked before any is written; `PUT /knowledge-bases/{id}/access`). `attach_source` (`source`, `place`) and `confirm_source` keep a source opened from a pack up to date. Same operations as `/knowledge-bases/{id}`.  For [packs](how-to/knowledge-packs.md), `pack` is an object of arguments: `versions`, `check`, `update_pack`, `rollback`, `keep_note`, `follow`, `publish`, `redact`. Serving, with settings in `pack`: `serve`, `grants`, `change_grant`, `end_grant`, `grant_requests`, `served_settings`, `leave_served`. |
| `export_knowledge_base_pack` | What would leave this knowledge base in a [pack](how-to/knowledge-packs.md) and what stays, or with `preview=false` the export job. `recipients` (pack addresses) encrypts it; `onward` lets them pass it on. More options on `POST /knowledge-bases/{id}/packs`. |
| `inspect_pack` | A pack's signer, contents, cost and next step, by `pack` (digest) or `content_base64`. Opens nothing. Also reads an invitation to a [served knowledge base](how-to/serve-a-knowledge-base.md); `open_pack` accepts it. |
| `open_pack` | Open an inspected pack as a new knowledge base; a job. `mode` is `copy`, `mount` (read-only) or `subscribe` (kept current from `feed`, `updates` auto or manual); `index="pack"` keeps the pack's own embedding model. An unknown signer is refused until a signed-in Admin trusts it. |
| `request_capacity` | Ask the operator for more knowledge-base slots or more storage (Admin). Files a request; provisions nothing. Same operation as `POST /fleet/requests`. |
| `resolve_capacity_request` | Record the operator's answer to a capacity request: approved, declined or fulfilled. Operator only. |
| `reconcile_ingest` | Submitted against held. `silent_loss` is the number to read: receipts claiming an artifact this region does not have — deliberately not a difference between two totals, which can agree while one item was lost and another double-written. |
| `seal_snapshot` | Seal the current state as a run's reference snapshot. Idempotent over an unchanged region, because the id is a digest of the state. Pin a search to the returned `snapshot_id` and this region answers from that state **or refuses** — it does not hold older corpus versions, so the guarantee is that two runs naming one snapshot cannot silently have seen different corpora. |
| `get_snapshot` | A snapshot's manifest, and whether the region still stands where it says. Drift names the manifest *sections* that moved: `corpus` means somebody indexed, `retrieval` means a tuning bundle was applied, `memory` means a record was written. |
| `list_snapshots` | Every snapshot this region holds, saying which are sealed. |
| `list_gaps` | The knowledge gaps queue: questions asked in the last `memory.gaps.window_days` that found nothing, got an answer citing nothing, or were marked not answered, grouped by similarity, most asked first. `status`, `cause`, `sort` (`demand`/`recent`/`oldest`), `limit`, `offset`. Says `enabled: false` with the reason when the interaction ledger or `memory.gaps` is off. See [Knowledge gaps](how-to/knowledge-gaps.md). |
| `describe_gap` | One gap: its demand, likely cause (`missing`, `not_visible`, `unreadable`, `vocabulary`, `weak_answer`), the questions that make it up and its history. `not_visible` is shown only to an operator admin; anyone else reads `missing`. |
| `update_gap` | Work a gap: `assign`, `add_source` (`target`, as `add_source`), `write_record` (`text`), `accept_alias` (`candidate_id`), `fix_applied`, `reject` (`reason` required) or `reopen`. Needs `artifacts.manage`. No action closes a gap: only a re-ask that finds a new document does. |
| `recheck_gap` | Ask a gap's question again now. It closes only if a document the original asks did not reach now covers it. A sync already re-asks every open gap it could answer. |
| `mark_unanswered` | Say an answer did not answer: `question` (or `interaction_id`) and an optional `reason`. The question joins its gap at once, or opens one. In the agent profile. |

`submit_documents` carries each binary document as base64 inside one MCP JSON
request. Pheasant defaults to **64 MiB per HTTP MCP request**, configured by
`server.mcp.max_request_body_size_mb`. The limit covers the entire JSON body,
including base64's roughly one-third expansion. The separate default
`sync.limits.max_file_size_mb` is **1024 MiB per file**; to submit a file near
that size through MCP, raise the whole-request limit accordingly. An MCP client,
gateway, or reverse proxy may impose a smaller limit before Pheasant sees the
call. Batch by encoded request size so each request stays below the smallest
limit in the path. `POST /sources/upload` accepts multipart originals, but it
does not return ingestion receipts or preserve submission idempotency keys; it
is not interchangeable with `submit_documents` for receipt-based workflows.

### Raw retrieval with graph expansion

`search_context` is retrieval with no model in the path — three arms fused by
reciprocal rank fusion, nothing planned, graded or written. `ask_knowledge_base`
is the region's own answering workflow on top of the same retrieval. A client
that runs its own evaluation, reranking or synthesis wants the first, and
`expand` gives it the structure around each hit as well, so it can follow
imports, calls, references, headings and memory supersession without the
region deciding which neighbours matter.

| `expand` | Meaning |
|---|---|
| omitted / `false` / `0` | No expansion; the payload is unchanged (default) |
| `true` | 1 hop, up to 8 neighbours per hit |
| `1`–`3` | That many hops |
| `{"depth", "max_neighbors", "edge_types", "exclude_edge_types"}` | Any of them; `max_neighbors` 1–50 |

Each hit gains `graph: {seed, neighbors, truncated}`; each neighbour carries
`node_id`, `type`, `label`, `relative_path`/`source_id`/`artifact_id` where it
has them, a short `summary`, its `depth`, the `edge_types` it was reached by
and `via`, the node it was reached from. The response's `expansion` block
reports the settings in force and how many distinct hits were walked (at most
25; `seeds_skipped` counts the rest). `has_chunk` and `indexes` are skipped by
default — a file's own passages and the source-to-every-file shortcut — and so
are `next_chunk`, `section_has_chunk` and `next_heading`, a document's own
order ([document structure](graph_model.md#document-structure)); naming
`edge_types` drops those defaults and naming `exclude_edge_types` replaces them.

Expansion never changes retrieval — the same hits, in the same order, under
the same `lineage.query_id`. Under `security.acl_enforced` neighbours pass the
same artifact check the hits do, anything reached *through* a withheld node is
withheld too, and a node that belongs to no artifact is withheld. `POST /search`
and `POST /search/batch` take the same `expand`, with the same refusal text.
The [`pheasant-retrieval` skill](https://github.com/esatt10/pheasant-kb/blob/main/.agents/skills/pheasant-retrieval/SKILL.md)
and the `use_pheasant_for_raw_retrieval` prompt package the whole workflow.

### Agent memory in retrieval

`search_context` and `preview_retrieval` take a `memory` argument: one of
`"auto"` (default), `"off"`, `"only"`, `"prefer"`, or an object with
`scopes` / `subject` / `current_only` / `as_of` / `max_results` /
`include_rules` (default `false` — steering records steer ranking but are not
returned as passages) / `tiers` (`["hot"]` default; `["cold"]` or
`["hot","cold"]` reaches records demoted by compaction, `current_only: false`
and `as_of` widen to both automatically). Records a
later record corrected are excluded automatically — pass an `as_of` instant to
ask what was believed then. Hits that came from memory carry a `memory` block
naming the record, its scope, when it was asserted, and its tier.

### Saved artifacts in retrieval

`search_context`, `search_context_batch` and `ask_knowledge_base` take an
`artifacts` argument, the same kind of switch for the `artifacts` source
(composed answers and saved reports): `"include"` (default — they are
knowledge like any other document), `"exclude"` (the corpus as it was before
anything was composed from it) or `"only"` (search what has been composed).
`true`/`false` mean include/exclude. `exclude` is an ordinary
`exclude_sources` entry and shows in the response's `criteria`; `only` beside
a scope naming another source is refused.

`record_artifact` takes `kind` (`fact` by default; `alias` / `preference` /
`exclusion` are retrieval rules), `principal` (who asserted it — part of the
record id, and what scopes it under `security.acl_enforced`) and `valid_until`.
Its response carries `outcome` (`"created"` \| `"reinforced"` \| `"duplicate"`)
alongside the existing `created` boolean — a write whose normalized text
already matches a live record in the same scope/subject/kind/ACL bucket folds
into it instead of creating a new file (`artifacts.learning.reinforcement_enabled`, on by
default). A fold only ever targets a record a *default* query can return: a
claim a later record corrected becomes its own new record rather than folding
into the record it contradicts, and a write matching a compaction-demoted
record folds into that cluster's canonical one. See `docs/artifact-records.md` §8
for reinforcement and compaction.

`describe_retrieval` reports the memory source's name, its scopes and counts,
how many records are wired into the graph, and any steering in force, so an
agent never has to guess the source name to exclude it.

`synthesize_artifacts` LLM-merges a near-duplicate cluster deterministic
compaction could not resolve (complementary partial facts, progressive
refinement, abstraction) into one canonical record, subsuming the inputs the
same way medoid promotion does. Off by default (`artifacts.learning.synthesis.enabled`)
and **never automatic** — only this explicit call runs it, so the scheduler
beat never makes a network request. Returns `{"skipped": reason}` when
disabled, no memory source is configured, or no model is reachable.

## MCP Apps

`ask_knowledge_base`, `create_visual` and `get_image` declare
`_meta.ui.resourceUri: "ui://pheasant/knowledge-view.html"` (plus the deprecated
flat `ui/resourceUri`). The resource is served as `text/html;profile=mcp-app`
(MCP Apps, protocol 2026-01-26): a host that supports apps renders the answer,
diagram or image in a sandboxed iframe, and one that does not reads the same
JSON. The view is self-contained, loads nothing from the network, never parses
a result as HTML, and calls back only through the host: `get_image` for an
image, `create_visual` for its **Redraw as** row. pheasant's web UI hosts the
same file.

**Expanding a visual.** The view can ask its host for the whole window with the
standard `ui/request-display-mode` request (`fullscreen`, and `inline` to go
back). It shows its **Expand** button only when the host's
`hostContext.availableDisplayModes` includes `fullscreen` — a host that does not
offer it is never asked — and it follows the host if the host changes the mode
itself (`ui/notifications/host-context-changed` with a `displayMode`). Expanded,
the shapes whose nodes are free to move (flow, tree, mind map, concept, cycle,
swimlanes, layers, canvas and the UML class, activity, state and use case
diagrams) can be dragged, and their edges follow; sequence, timeline, 2×2,
chart, table and groups expand but do not move. A rearranged layout is view
state: nothing about it is sent to the host or the region, and it does not
change what a `create_visual` call returns. While expanded, clicking a node
does not send `ui/message`, because the message would land in a conversation
the frame is covering. See
[expand a visual, and move things around](how-to/conversations-and-visuals.md#expand-a-visual-and-move-things-around).

A host implementing this needs three things: list `fullscreen` in
`availableDisplayModes` at `ui/initialize`, answer `ui/request-display-mode`
with the mode it actually granted, and send `host-context-changed` when the mode
changes. Restyle the existing frame rather than moving it in the page — a moved
iframe reloads and loses the layout — and ignore `size-changed` while
fullscreen. `ui/src/chat/McpAppFrame.tsx` is a working reference.

**The artifact view.** `get_artifact` declares
`_meta.ui.resourceUri: "ui://pheasant/artifact-view.html"`, a second view for
kept artifacts: a tab per file plus the whole artifact, a Source/Preview switch
for HTML, Markdown and SVG files, and Copy. It holds no rendering of its own --
each document comes from `tools/call view_artifact`, the region's renderer, and
is shown in a nested frame sandboxed to scripts alone, under the policy every
rendered document carries (no fetch, no form, no load from anywhere). An HTML
report runs; it reaches nothing.

## Resources

```text
pheasant://knowledge-bases
pheasant://knowledge-bases/{kb_id}/sources
pheasant://knowledge-bases/{kb_id}/graph
pheasant://knowledge-bases/{kb_id}/sources/{source_id}/manifest
pheasant://knowledge-bases/{kb_id}/sources/{source_id}/repo-map
pheasant://knowledge-bases/{kb_id}/sources/{source_id}/history
pheasant://knowledge-bases/{kb_id}/sync-history
pheasant://knowledge-bases/{kb_id}/graph-slices/{node_id}
pheasant://knowledge-bases/{kb_id}/nodes/{node_id}
pheasant://evaluation/taxonomy
```

Skills are resources too: `skill://pheasant/<name>/SKILL.md` for each guide
under `.agents/skills/` (`pheasant-ingest`, `pheasant-retrieval`,
`pheasant-compose`, `pheasant-deploy`) and `skill://<extension>/<name>/SKILL.md`
for an installed extension (for example, `skill://gtm/gtm-research/SKILL.md`), served byte for byte to any role that may
use the knowledge base. A client that understands skills loads one when it needs
it; any other client sees an ordinary Markdown resource.

## Prompts

### `use_pheasant_for_coding_task`

1. Call `get_relevant_files` with the user's task.
2. Inspect returned files/chunks.
3. Make the smallest safe change.
4. Run checks.
5. Commit or record the write action.
6. Call `sync_source` with `mode=incremental`.
7. Check `get_sync_status` before the next task.

### `use_pheasant_for_document_research`

Use `search_context` first, prefer chunks with explicit provenance, avoid claims beyond retrieved evidence, and call `get_graph_neighbors` for related material.

### `use_pheasant_for_raw_retrieval`

For a harness that judges evidence itself: `describe_retrieval` once, then `search_context` (hybrid) with `expand=true` or `search_context_batch` for several facets — never `ask_knowledge_base`. Judge each hit from its text, provenance and graph block; follow neighbours with `get_graph_neighbors` or `get_graph_slice`; read whole files with `get_file_summary`; pin repeated runs with `snapshot_id`.

## Artifact-first knowledge

The memory viewpoint is deprecated. Use `record_artifact`,
`list_artifact_records`, `list_artifact_candidates`, `promote_artifact_candidate`,
`reject_artifact_candidate`, `consolidate_artifacts` and `synthesize_artifacts`.
Their legacy memory tools remain adapters with deprecation metadata. Search
and answering accept `artifact_policy`; `memory` is the compatibility spelling.
The resource `pheasant://knowledge-bases/{kb_id}/artifact-records` replaces the
memory resource. `list_artifacts` includes typed knowledge and durable run
outputs alongside saved reports, files and threads.

`save_retrieval_baseline` keeps a named base ranking for later bundle promotion.
`delete_evaluation_run` and `delete_tuning_experiment` remove terminal history
without changing promoted outputs. See [Artifact migration](how-to/artifact-migration.md)
for retention, evidence links and compatibility details.


### Search and ask a composition

`search_composition` and `ask_composition` (and HTTP `/compositions/search` and
`/compositions/ask`) accept either a saved `composition_id` or a draft
`expression`, plus an optional `target` intersection expression. `ask_composition`
returns an extractive answer with `citations`. Unsaved
draft asks return `run_id: null` and persist no durable receipt.

## Composed and task knowledge bases (`composition_v1`)

The tools for compositions, boards and tasks are listed
only when the region sets `PHEASANT_FLUID_PILOT=1`. Unset, Knowledge Builder's
web pages and HTTP routes work and those tools are left out, so the tool list
stays short; `0` turns off all of it.

Unless it is `0`, callers can opt into saved compositions and
leased task knowledge bases (`task--<id>`) without changing existing callers:

- `list_knowledge_bases(composition_v1=true)` appends the caller's saved
  compositions (`kind: "composed"`, `composition_mode: "reference"`) and active
  leased task knowledge bases (`kind: "task"`, `lifetime_mode: "leased"`,
  `lease_expires_at`).
- `search_context`, `search_context_batch`, and `ask_knowledge_base` accept
  optional `knowledge_bases` (a union of native, composed, or task IDs) and
  `composition_v1=true`.
- Composed and task knowledge bases are read-only; writes are refused with
  `READ_ONLY_COMPOSITION` and expired tasks return `TASK_EXPIRED` (HTTP 410).
- Restricted MCP endpoints (`/mcp/workspace?kb=...` and `/k/<kb>/mcp`) enforce
  their origin bounds against every composed KB's resolved origins.

### Every tool for composed knowledge bases, boards and private tasks

| Tool | What it does |
|---|---|
| `list_compositions`, `undo_composition` | Your compositions; restore one to how it was before your change. |
| `knowledge_builder_canvas` | Read a canvas, or save its layout with the revision you read. |
| `search_builder_concepts`, `summarize_builder_file` | Find files by name or text; summarize one. |
| `find_composition_evidence`, `get_composition_evidence` | Your receipts that used a document; read one. |
| `list_composition_history`, `get_composition_history`, `replay_composition_history`, `compare_composition_history` | Runs kept with their passages: list, read, replay without searching again, compare two. |
| `create_pilot_task`, `get_pilot_task`, `extend_pilot_task`, `end_pilot_task` | Freeze a set of documents for a short task; read, extend or end it. |
| `search_pilot_task`, `ask_pilot_task` | Search or ask inside it. |
| `get_pilot_task_evidence`, `list_pilot_task_history`, `get_pilot_task_history`, `compare_pilot_task_history` | What it read, while it is live. |
| `preview_pilot_task_promotion`, `apply_pilot_task_promotion` | Preview keeping its selection, then keep it. |
| `list_pilot_boards`, `create_pilot_board`, `get_pilot_board`, `operate_pilot_board`, `propose_canvas_changes` | Private boards: list, make, read, change, or suggest cards and connections. |
| `get_pilot_entity`, `plan_pilot_entity_change`, `apply_pilot_entity_change`, `undo_pilot_entity_change` | Read an entity; preview, apply or undo joining and splitting. |

## Tables, trail and other tools

| Tool | What it does |
|---|---|
| `describe_table`, `get_table_receipt` | Columns and types of a table; what a table answer read. See [Tables](how-to/table-pilot.md). |
| `list_trail`, `trail_note`, `remove_from_trail`, `forget_trail`, `trail_settings` | Your own trail (the `capture` extension): read it, report what an agent read, mark noise, delete, change collectors and retention. See [Trail](how-to/trail.md). |
| `run_previewed_sync` | Start a sync you previewed. Follow it with `list_activity`. |
| `get_retrieval_lineage`, `get_tuning_objective` | Every ranking configuration served; what "better" means to the tuner. |
