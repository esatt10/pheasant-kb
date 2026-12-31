# Interface matrix

pheasant exposes the same capabilities across several surfaces: the **CLI**, the
**HTTP API**, the **web UI**, **MCP** (for agents) and **A2A** (for
agents of any make: yours, and other people's). This page maps each
capability area to the concrete command, route, or tool on each surface so you
can pick whichever fits your workflow.

Every surface asks for the same sign-in and allows the same things: a Reader's
key is refused a change from a terminal exactly as it is in the web app.

- **CLI.** Every MCP tool is a command (`get_job` is `pheasant get-job`), and
  `pheasant api` sends any HTTP request, so nothing is missing from a terminal.
  A new tool is a command the day it ships. See
  [Use pheasant from a terminal](../how-to/terminal.md).
- **MCP.** `talk_to_agent` makes any change the web app can, in plain words,
  apart from the few a person must do themself. A few pages that only show
  figures have no tool; they are the — rows below.
- **A2A.** Your own agent's private address runs every MCP tool you may use, by
  its name, or takes plain words. The A2A column says which run at once and which
  wait for your approval: deleting, reaching other people and spending always
  wait. An Admin allows private addresses first; they are off. A published
  knowledge base only answers questions, with citations, and takes no changes.
  See [Agents over A2A](../how-to/agents-a2a.md).

Legend: — means "not offered on this surface"; use one of the others.

## Configuration

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Generate a config (wizard) | `pheasant setup [--advanced\|--accept-defaults\|--answers F]` | — | — | — | — |
| Validate config | `pheasant validate <file>` | — | Config editor (diff preview) | — | — |
| Show resolved config | `pheasant config show --effective` | `GET /config`, `GET /config/effective` | Config editor | — | — |
| Edit config | (edit YAML) or `pheasant api PUT config` | `PUT /config` | Config editor (form + raw YAML) | `admin_settings` (one setting at a time) | some with your approval |
| Environment doctor | `pheasant doctor` | `GET /health`, `GET /ready` | — | — | — |
| Outside addresses this configuration calls | `pheasant egress` | — | — | — | — |
| Generate compose env | `pheasant compose-env <file>` | — | — | — | — |
| Generate an MCP client config | `pheasant client-config vscode\|cursor\|claude-code` | — | Connect agent | — | — |

## Exploration (sources & sync)

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| List knowledge bases | `pheasant kbs` | `GET /knowledge-bases` | — | `list_knowledge_bases` | at once |
| List sources | `pheasant sources` | `GET /sources` | Sources page | `list_sources` | at once |
| Set up from one target (path/URL/glob) | `pheasant add` | `POST /sources/quick-add` | Sources → **+ Add source** | `add_source` | at once |
| List registerable source types (built-in + plugins) | `pheasant api GET sources/types` | `GET /sources/types` | Sources → Advanced… (type picker) | — | — |
| Register a source (full schema) | (edit YAML) or `pheasant register-source` | `POST /sources` | Sources → **Advanced…** | `register_source` (`sync_now`, `wait`) | at once |
| Add web pages | a `web_collection` in YAML | `POST /sources` (`type: web_collection`, `urls`) or `POST /sources/quick-add` | Sources → **+ Add source** (paste a URL), or **Advanced… → Web pages** | `register_source` (`source_type: web_collection`, `urls`; public addresses only unless `security.allow_agent_private_urls`) | at once |
| Update a source | (edit YAML) or `pheasant api PUT sources/{id}` | `PUT /sources/{id}` | Sources → edit | `register_source` (the same name again) | at once |
| Disable a source | (edit YAML) or `pheasant disable-source` | `POST /sources/{id}/disable` | Sources page | `disable_source` | at once |
| Remove a source | (edit YAML) or `pheasant remove-source` | `DELETE /sources/{id}` | Sources page | `remove_source` | with your approval |
| Promote runtime source to config | `pheasant promote-runtime-source-to-config` | `POST /sources/{id}/promote` | Sources → promote | `promote_runtime_source_to_config` | with your approval |
| Sync one source | `pheasant sync --source <name>` | `POST /sync/{id}` | Source manager | `sync_source` | at once |
| Sync all sources | `pheasant sync --all` | `POST /sync` | Source manager | `sync_all` | at once |
| Start/follow background sync | `pheasant sync --progress` | `POST /sync/{id}` (`wait=false`), `GET /jobs/{job_id}`, `GET /jobs/stream` | Source manager | `start_sync_source`, `get_job`, `list_jobs` | at once |
| Repair state | `pheasant repair`, `pheasant sync --mode repair` | `POST /sync` (mode) | — | `sync_source` (`mode: repair`) | at once |
| Sync status | `pheasant get-sync-status` | `GET /sync/status` | Source manager | `get_sync_status` | at once |
| Sync history | `pheasant get-sync-history` | `GET /sources/{id}/history` | — | `get_sync_history` | at once |

## Retrieval (search & graph)

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Search (text/graph/vector/hybrid) | `pheasant search` | `POST /search` | Search page | `search_context` | at once |
| Ask a question (grounded answer + citations + facts) | `pheasant ask` | `POST /assistant/chat` | Chat pane | `ask_knowledge_base` | at once |
| List answering workflows | `pheasant api GET assistant/workflows` | `GET /assistant/workflows` | Chat → **Workflow** | — | — |
| Supply an LLM key for a session | `pheasant api POST assistant/key --body -` | `POST /assistant/key` | Chat → answer settings → **Connect a model** | — | — |
| Relevant files for a task | `pheasant get-relevant-files` | `POST /relevant-files` | — | `get_relevant_files` | at once |
| File summary | `pheasant get-file-summary` | `GET /files/summary` | Node inspector | `get_file_summary` | at once |
| Repo map | `pheasant get-repo-map` | `GET /sources/{id}/repo-map` | — | `get_repo_map` | at once |
| Describe the knowledge base (sources, counts, file types) | `pheasant describe-knowledge-base` | `GET /knowledge-base/overview` | Chat: "list all sources", `@pheasant overview` | `describe_knowledge_base` | at once |
| List indexed documents | `pheasant list-documents` | `GET /documents` | Chat: "list all documents", `@pheasant pdfs in notes` | `list_documents` | at once |
| Describe one source | `pheasant describe-source` | `GET /sources/{name}/overview` | Chat: "tell me about the notes source", `@source notes` | `describe_source` | at once |
| Describe one document and its links | `pheasant describe-document` | `GET /documents/detail` | Chat: "what links to deploy.md", `@doc deploy.md` | `describe_document` | at once |
| List links between documents and sources | `pheasant list-document-links` | `GET /documents/links` | Chat: "links between notes and code", `@links` | `list_document_links` | at once |
| Node content | `pheasant api GET nodes/content` | `GET /nodes/content` | Node inspector | `explain_node`, `read_document` (`chunk_id`) | at once |
| Explain a node | `pheasant explain-node` | `GET /nodes/explain` | — | `explain_node` | at once |
| Graph neighbors | `pheasant get-graph-neighbors` | `GET /graph/neighbors` | Knowledge panel | `get_graph_neighbors` | at once |
| Browse filesystem | `pheasant api GET fs/list` | `GET /fs/list` | Sources → Advanced… | — | — |

## Pages, pictures, sound and video

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Find a page, a picture or a moment | `pheasant search`, `pheasant ask` | `POST /search`, `POST /assistant/chat` | **Ask**, search | `search_context`, `ask_knowledge_base` | at once |
| Read one page or a time range | `pheasant read --page N`, `pheasant read --start S --end S` | `GET /media/record`, `GET /documents/content` | A file's viewer | `read_document` | at once |
| See the page, slide or frame | `pheasant get-image --still NAME --out FILE` | `GET /media/still` | A file's viewer | `get_image` | at once |
| Play from that second | `pheasant api POST media/play-links` | `POST /media/play-links` | The player | — | — |
| Send files | `pheasant upload` | `POST /sources/upload` | Drop them on the page | `submit_documents` | at once |
| What a video or podcast link would do and cost | `pheasant check-media-link` | `POST /media/links/check` | **Add** | `check_media_link` | at once |
| Add it | `pheasant add` | `POST /media/links` | **Add** | `add_source` | at once |
| What waits, what it cost, approve it, read it again | `pheasant media` | `GET /media/status`, `POST /media/approve`, `POST /media/retry` | Sources, Admin | `manage_media` | some with your approval |
| Mark a sponsor part, put one back | `pheasant media mark_sponsor`, `pheasant media unmark_sponsor` | `POST /media/sponsors` | The player | `manage_media` | some with your approval |
| Timed notes on a video | `pheasant media note`, `pheasant media drop_note` | `POST /media/links/notes` | The video's card | `manage_media` | some with your approval |
| Videos found in web pages | `pheasant media found` | `GET`/`POST /media/found` | Sources | `manage_media` | some with your approval |
| Settings | `pheasant media settings`, `pheasant media change_settings` | `GET`/`PUT /media/settings` | Admin | `manage_media` | some with your approval |

## Talk to the agent, correct and share

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Ask or manage every knowledge base in plain words | `pheasant agent` | `POST /agent/talk` (`scope: workspace`), `POST /agent/actions` | **Agent** | `talk_to_agent` | at once |
| The same, kept to one knowledge base | `pheasant agent` | `POST /agent/talk` (`scope: knowledge_base`) | **Ask**, with `@agent` | `talk_to_agent` on `/k/<kb>/mcp` | at once |
| Sets of steps, and running them | `pheasant sets` | `/agent/sets`, `/agent/lists/{list_id}` | **Agent > Sets**, and **Agent** on every page | `action_sets` | some with your approval |
| What the agent did, its settings and undo | `pheasant agent-session` | `GET /agent/sessions`, `/agent/steps/{step_id}`, `/agent/session-settings` | **Agent** | `agent_session` | some with your approval |
| Correct an answer, and undo it | `pheasant correct-answer`, `pheasant list-corrections` | `POST /corrections`, `POST /corrections/{id}/undo` | Under an answer; Knowledge gaps → Corrections | `correct_answer`, `list_corrections` | at once |
| Mark an answer "not answered", and take it back | `pheasant mark-unanswered` | `POST /interactions/{id}/feedback`, `POST /feedback/undo` | Under an answer; Knowledge gaps | `mark_unanswered` | at once |
| How often sources are found, used and opened | `pheasant get-source-usage` | `GET /usage/sources` | Sources, a file's details | `get_source_usage` | at once |
| Briefs, findings and shared jobs | `pheasant get-brief`, `pheasant leave-findings`, `pheasant review-finding`, `pheasant open-job`, `pheasant claim-work` | `POST /briefs`, `/artifacts/findings`, `/agent-jobs` | **Agent**; Watches | `get_brief`, `leave_findings`, `review_finding`, `open_job`, `claim_work` | some with your approval |
| Tasks that run later or again | `pheasant create-schedule`, `pheasant list-schedules`, `pheasant run-schedule` | `/schedules` | **Scheduled** | `create_schedule`, `list_schedules`, `run_schedule` | at once |
| Work prepared for you | `pheasant agent`, `pheasant pause-agent` | `GET /prepared`, `POST /prepared/{id}` | **Agent**; Watches → Ready for you | `talk_to_agent`, `pause_agent` | at once |
| Hear text read aloud | `pheasant read-aloud`, `pheasant list-voices` | `POST /speech` | **Listen** | `read_aloud`, `list_voices` | at once |

## Many knowledge bases

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Create, copy, rename, archive, restore, remove | `pheasant manage-knowledge-base`, `pheasant create-knowledge-base` | `/knowledge-bases` | **Agent**; All knowledge bases | `manage_knowledge_base`, `create_knowledge_base` | some with your approval |
| Build one out of others | `pheasant manage-knowledge-base` | `/builder/*`, `/scope-plans` | Knowledge Builder | `manage_knowledge_base` | some with your approval |
| Send one as a file, open one, publish updates | `pheasant export-knowledge-base-pack`, `pheasant inspect-pack`, `pheasant open-pack` | `/knowledge-bases/{id}/packs`, `/knowledge-bases/packs/*` | All knowledge bases | `export_knowledge_base_pack`, `inspect_pack`, `open_pack` | some with your approval |
| Let another company ask one | `pheasant manage-knowledge-base` | `/knowledge-bases/{id}/grants` | All knowledge bases | `manage_knowledge_base` | some with your approval |

## Semantic search (embeddings)

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Inspect embeddings status + coverage | `pheasant api GET search/embeddings` | `GET /search/embeddings` | Settings → Semantic search | `list_models` | at once |
| Enable / configure embeddings | (edit YAML) or `pheasant api PUT search/embeddings` | `PUT /search/embeddings` | Settings → Semantic search | — | — |
| Embed already-indexed content | `pheasant sync --mode full` | `POST /search/embeddings/reindex` | **Build missing vectors** | `sync_source` (`mode: full`) | at once |

## Visualization

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Full graph (type / source filtered) | `pheasant api GET graph` | `GET /graph` | Knowledge panel + legend filter | — | — |
| Graph slice (around a node) | `pheasant get-graph-slice` | `GET /graph/slice` | Click a citation or node | `get_graph_slice` | at once |
| Export node-link JSON | `pheasant api GET graph/export/node-link-json` | `GET /graph/export/node-link-json` | — | — | — |
| Export Cytoscape JSON | `pheasant api GET graph/export/cytoscape-json` | `GET /graph/export/cytoscape-json` | — | — | — |

## Documents: quality, removal, export

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Files to clean up (unreadable, stale, little text) | `pheasant list-quality-issues` | `GET /quality` | Taxonomy view, file states | `list_quality_issues` | at once |
| Remove a document and keep it out of every sync | `pheasant archive-documents` | `POST /documents/archive` | Taxonomy → **Remove** | `archive_documents` | with your approval |
| List and reinstate removed documents | `pheasant list-archived-documents`, `pheasant reinstate-documents` | `GET /documents/archived`, `POST /documents/reinstate` | — | `list_archived_documents`, `reinstate_documents` | at once |
| Export a whole source (zip, JSONL, Parquet) | `pheasant export-source`, `pheasant start-source-export` | `GET /sources/{name}/export`, `POST /sources/{name}/exports` (job) | Taxonomy → **Export source** | `export_source`, `start_source_export` | at once |

## Artifacts and records

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Compose a new artifact from documented parts (job) | `pheasant compose`, `pheasant get-job` | `POST /assistant/chat` (`intent: compose`) | Chat: `@compose` | `compose_artifact`, `get_job` | at once |
| Save, list, view, export, delete artifacts | `pheasant save-artifact`, `pheasant list-artifacts`, `pheasant view-artifact`, `pheasant export-artifact`, `pheasant delete-artifact` | `POST /artifacts`, `GET /artifacts`, `GET /artifacts/{id}/view`, `GET /artifacts/{id}/export`, `DELETE /artifacts/{id}` | Artifacts page | `save_artifact`, `list_artifacts`, `view_artifact`, `export_artifact`, `delete_artifact` | some with your approval |
| Archive, restore and bulk-delete | `pheasant archive-artifacts`, `pheasant delete-artifacts` | `POST /artifacts/archive`, `POST /artifacts/restore`, `POST /artifacts/delete` | Artifacts page | `archive_artifacts`, `delete_artifacts` | with your approval |
| Keeping and retention settings | `pheasant get-artifact-settings`, `pheasant configure-artifacts` | `GET`/`PUT /artifacts/settings` | Artifacts → settings | `get_artifact_settings`, `configure_artifacts` | some with your approval |
| Record a scoped fact | `pheasant record-artifact` | `POST /artifacts/records` | Artifacts → Knowledge records | `record_artifact` | some with your approval |
| List records | `pheasant list-artifact-records` | `GET /artifacts/records` | Artifacts → Knowledge records | `list_artifact_records` | at once |
| Review proposed records | `pheasant list-artifact-candidates`, `pheasant promote-artifact-candidate`, `pheasant reject-artifact-candidate` | `GET /artifacts/candidates`, `POST /artifacts/candidates/{id}/promote\|reject` | Artifacts → Proposed records | `list_artifact_candidates`, `promote_artifact_candidate`, `reject_artifact_candidate` | some with your approval |
| Fold near-duplicates; synthesize | `pheasant consolidate-artifacts`, `pheasant synthesize-artifacts` | `POST /artifacts/consolidate`, `POST /artifacts/synthesize` | — | `consolidate_artifacts`, `synthesize_artifacts` | with your approval |

## Hosting a region

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Every setting, by name or common words | `pheasant admin-settings` | `GET`/`PUT /admin/settings`, `GET /admin/needs` | Admin → Find a setting | `admin_settings` | some with your approval |
| Who may use the region | `pheasant list-access`, `pheasant grant-access`, `pheasant revoke-access` | `GET /access`, `POST /access/grants`, `DELETE /access/grants/{id}` | Admin → People and access | `list_access`, `grant_access`, `revoke_access` | some with your approval |
| Offboarding: disabled people, session limits | `pheasant offboarding` | `GET`/`POST /access/disabled`, `DELETE /access/disabled/{person}`, `GET`/`PUT /access/sessions` | Admin → People and access | `offboarding` | some with your approval |
| Connect a customer's Entra tenant | `pheasant connect-organization`, `pheasant disconnect-organization` | `POST /access/organizations`, `DELETE /access/organizations/{tenant}` | Admin → People and access | `connect_organization`, `disconnect_organization` | with your approval |
| Connected accounts (Drive, SharePoint) | `pheasant list-connections`, `pheasant connect-service`, `pheasant start-service-sign-in`, `pheasant test-connection`, `pheasant remove-connection` | `GET`/`POST /connections`, `POST /connections/oauth/start`, `POST /connections/{name}/test` | Sources → connections | `list_connections`, `connect_service`, `start_service_sign_in`, `test_connection`, `remove_connection` | some with your approval |
| Model catalog, defaults, prices | `pheasant list-models`, `pheasant set-default-models`, `pheasant get-model-prices`, `pheasant set-model-prices` | `GET /models`, `PUT /models/defaults`, `GET`/`PUT /models/prices` | Admin → Answers and models | `list_models`, `set_default_models`, `get_model_prices`, `set_model_prices` | some with your approval |
| Switch the embedding model | `pheasant select-embedding-model` | `PUT /models/embedding` | Admin → Answers and models | `select_embedding_model` | with your approval |
| Usage, cost and traces | `pheasant get-usage`, `pheasant list-usage-sessions`, `pheasant get-usage-session`, `pheasant export-usage`, `pheasant export-usage-traces` | `GET /usage`, `GET /usage/sessions[/{id}]`, `GET /usage/export` | Admin → Spending and records | `get_usage`, `list_usage_sessions`, `get_usage_session`, `export_usage`, `export_usage_traces` | at once |
| Kill switch and monthly spend limit | `pheasant get-region-controls`, `pheasant set-region-controls` | `GET`/`PUT /region/controls` | Admin → System, and Spending and records → Limits | `get_region_controls`, `set_region_controls` | some with your approval |
| Telemetry: destinations, signals, each extension's | `pheasant get-telemetry-status`, `pheasant test-telemetry-destination` | `GET /telemetry`, `POST /telemetry/test` | Admin → Spending and records → Telemetry | `get_telemetry_status`, `test_telemetry_destination` | at once |
| GTM research telemetry | `pheasant gtm-telemetry` | `GET /gtm/telemetry` | Admin → Apps → GTM | `gtm_telemetry` | at once |
| Health, tidying, held items | `pheasant doctor [--host]` | `GET /region/status`, `GET /region/upkeep`, `POST /region/upkeep/run`, `POST /region/upkeep/holds/{id}/restore` | Admin → System → Health | `get_region_status`, `region_upkeep` | some with your approval |
| Waking from zero | `pheasant get-region-status` | `GET /region/status` | Banner | `get_region_status` | at once |
| Fleet directory: slots and capacity requests | `pheasant list-fleet`, `pheasant create-knowledge-base`, `pheasant request-capacity`, `pheasant resolve-capacity-request` | `GET /fleet`, `POST /fleet/knowledge-bases`, `POST /fleet/requests` | Admin → Knowledge bases | `list_fleet`, `create_knowledge_base`, `request_capacity`, `resolve_capacity_request` | some with your approval |

## Knowledge effectiveness (evaluation plane)

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Record typed interaction proof | `pheasant eval proof` | `POST /evaluation/evidence` | — | `record_evidence` | at once |
| List the evidence taxonomy | `pheasant eval taxonomy` | `GET /evaluation/taxonomy` | — | `pheasant://evaluation/taxonomy` | — |
| Run an evaluation batch | `pheasant eval run` | `POST /evaluation/run` (background job) | Effectiveness → **Run evaluation** | `start_evaluation` | at once |
| Watch a batch in flight | `pheasant eval status [--watch]` | `GET /evaluation/status` | Effectiveness (live progress) | `get_evaluation_status` | at once |
| Read the latest report | `pheasant eval report` | `GET /evaluation/report` | Effectiveness | `get_evaluation_report` | at once |
| List past runs | `pheasant api GET evaluation/runs` | `GET /evaluation/runs` | — | — | — |
| Inspect the cohorts a run used | `pheasant api GET evaluation/cohorts` | `GET /evaluation/cohorts` | Effectiveness → Cohorts | — | — |
| Resolve an aggregate to its per-query rows | `pheasant api GET evaluation/metrics` | `GET /evaluation/metrics` | Effectiveness → click a tile | — | — |
| One metric's trend | `pheasant eval trend` | `GET /evaluation/trend` | Effectiveness → Trend | — | — |
| De-identified eval case set | `pheasant eval bootstrap` | — | — | — | — |

Starting a batch is available everywhere, and it is safe to ask twice: a run
takes the region's evaluation lease and is content-addressed, so a second
request joins the batch already in flight rather than starting a competing one.

Progress is the same row on every surface. It lives in `/state`, not in the
process running the batch, which is what makes a browser talking to a replica
that did not start the run — or a reader coming back after a restart — see the
same thing.

## Stress-test readiness

| Capability | CLI | HTTP | Web UI | MCP | A2A |
|---|---|---|---|---|---|
| Capability contract | `pheasant readiness contract [--json]` | `GET /readiness/contract` | — | `get_readiness_contract` | at once |
| Go/no-go check | `pheasant readiness check [--gate-set X] [--out F]` | `POST /readiness/check` | — | `run_readiness_check` | at once |
| Submit documents with a receipt | `pheasant submit-documents` | `POST /ingest/submit` | — | `submit_documents` | at once |
| Receipt status | `pheasant get-ingest-status` | `GET /ingest/status` | — | `get_ingest_status` | at once |
| Cross the index barrier | `pheasant acknowledge-ingest` | `POST /ingest/acknowledge` | — | `acknowledge_ingest` | at once |
| Index queue (pre-claim) | `pheasant queue status` | `GET /queue` | Activity, Sources | `get_index_queue` | at once |
| Indexing timings (per stage) | `pheasant get-indexing-timings` | `GET /indexing/timings` | Activity | `get_indexing_timings` | at once |
| Activity (every action, waiting to done) | `pheasant list-activity` | `GET /activity`, `GET /activity/stream` | Activity | `list_activity` | at once |
| Reconcile submissions | `pheasant reconcile-ingest` | `GET /ingest/reconcile` | — | `reconcile_ingest` | at once |
| Seal a snapshot | `pheasant seal-snapshot` | `POST /snapshots/seal` | — | `seal_snapshot` | at once |
| Resolve a snapshot | `pheasant get-snapshot` | `GET /snapshots/{id}` | — | `get_snapshot` | at once |
| List snapshots | `pheasant list-snapshots` | `GET /snapshots` | — | `list_snapshots` | at once |

`pheasant readiness check` exits `0` only on a `GO` verdict — `INCOMPLETE`
counts as a no-go, because an unchecked box and a failed one are equally
disqualifying for a result somebody will publish. See
[Stress-test readiness](../stress-test-readiness.md).

## Server & MCP lifecycle

| Capability | CLI |
|---|---|
| Serve a role (container entrypoint) | `pheasant serve --role all\|api\|graph\|indexer\|logger` |
| Preparation worker | `pheasant worker --transport grpc` |
| Start HTTP API + MCP on a layered config | `pheasant start` |
| MCP server on its own (stdio clients) | `pheasant mcp --transport stdio\|streamable-http\|sse` |
| Index queue | `pheasant queue status\|drain\|requeue-dead` |
| Plan a corpus split | `pheasant shard plan [--emit DIR]` |
| Project RAM, disk and time | `pheasant scan` |
| Back up and restore pheasant-kb | `docker compose run --rm backup` / `restore <name> [--force]` |
| Export state as Parquet | `pheasant export parquet [--table NAME]` |
| Query an export | `pheasant export query "<SQL>"` |
| List exportable tables | `pheasant export tables` |
| Show the export schema | `pheasant export tables --schema [--json]` |

See [HTTP API](http-api.md) for the full route list and
[MCP tools & resources](../mcp_tools.md) for the full tool/resource list.
Parquet exports are CLI-only by design — they read state and write files, so
there is nothing for a server route or an agent tool to add. See
[Export a corpus as Parquet](../how-to/parquet-exports.md), and
[Parquet export schema](export-schema.md) for what an outside reader gets.
