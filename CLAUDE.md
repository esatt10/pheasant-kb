# CLAUDE.md — pheasant

Context hand-off for any agent working on this repository. Read it first; it is
intentionally dense. It describes the system **as it is now**. Anything not
here should be derivable from the code, `docs/`, or a single grep — and where
docs and code disagree, **the code is authoritative**.

---

## 1. What this project is

**pheasant** is a **knowledge harness** for people and their agents: it turns
sources (git repositories, folders, single files, web collections, Google
Drive, OneDrive/SharePoint, APIs, live MCP servers) into searchable, cited
knowledge bases over a graph, and lets people and agents ask, correct, manage
and share them from the web app, MCP, HTTP, A2A, Slack and Teams.

Design pillars — these are product guarantees, not preferences:

1. **Idempotent indexing** — re-syncing unchanged content produces the same
   state (content sha256 + stable IDs).
2. **Incremental by default** — connector checkpoints and manifests skip
   unchanged artifacts. A second sync of an untouched corpus does no work.
3. **Deterministic parsing** — the core indexer transforms source bytes
   reproducibly. The embedder, captioner and transcriber keep stub/offline
   paths. The optional GTM extension may prepare cited descriptions from its
   extracted evidence before handing the indexer a source artifact. It
   checkpoints successful descriptions and has a deterministic fallback.
4. **Persistence split** — PostgreSQL and `/state` (operational truth: rows,
   the graph's rows, vectors, manifests, media) and `/exports` (regenerable
   payloads). Both are **user data**.

### 1.1 What 2.0 removed

2.0 is the enterprise cleanup. Gone, and not to be reintroduced without a
decision: the SQLite state store (PostgreSQL only), the database-backed
`local` queue (NATS JetStream only), the `node_link_json` graph file (rows
only, a 1.x file is imported once and parked), Synapse federation and the
vendored contract, Helm and the Kubernetes manifests, the MkDocs site, the
UI's nginx sidecar image, the single-container compose files and the
`pheasant up` / `init` / `host` / `mount` / `migrate` / `backup` / `restore`
commands, and the `/memory` routes and `memory_*` MCP tools (records are
`/artifacts/records` and `record_artifact`). `config/loader.REMOVED_SETTINGS`
and `config/retired.py` make an old config fail or load with a reason rather
than silently.

---

## 2. Repository layout

```
pheasant-kb/
├── CLAUDE.md · AGENTS.md      ← agent hand-off (this file is canonical)
├── README.md                  ← product front door
├── pyproject.toml             ← extras: mcp, vector, agent, wasm, grpc,
│                                analytics, otel, tuning, dev (pg8000, SQLAlchemy's
│                                pool and nats-py are core)
├── pheasant.example.yaml      ← reference config, every section
├── compose.yaml               ← pheasant-kb, THE default deployment (§5 below):
│                                `docker compose up -d` from the root
├── .env.example               ← pheasant-kb's .env: OPENAI_API_KEY + size knobs
├── Dockerfile                 ← one image for every tier, UI baked in, port 8765
├── deploy/                    ← postgres/ (the database image),
│                                compose/ (pheasant-kb.yaml + its answers,
│                                init-secrets.sh, backup/restore, the generic
│                                fleet and worker configs, the public,
│                                self-hosted, web-search and GTM overlays,
│                                offline-install.sh, foundry/, ci/),
│                                terraform/ (azure-storage, -observability)
├── docs/                      ← GitHub-rendered Markdown; index.md is the hub,
│                                pheasant-kb/ the primary guide
├── examples/                  ← gtm-research, vscode MCP config
├── extensions/                ← optional Pheasant packages and UI contributions (gtm,
│                                workplace: Slack and Teams, capture: pages,
│                                trail, AI history, always-on: prepared work).
│                                The published image is built without them
├── scripts/                   ← release_version, sync_version, offline_bundle,
│                                screenshot_ui, benchmark_*, calibrate_decisions
├── src/pheasant/
│   ├── cli.py                 ← setup/start/serve/worker/sync/scan/queue/
│   │                            shard/export/eval/tune/readiness/mcp/…
│   ├── terminal/              ← the `pheasant` command as a client of a running
│   │                            region: every MCP tool is a command built from
│   │                            the live tools/list (flags), shortcuts, `upload`
│   │                            and `api` (commands), stdlib HTTP that guards the
│   │                            key (wire). A word cli.py does not know goes here.
│   ├── setup_wizard.py        ← `pheasant setup`, defaults read off the schema
│   ├── capacity.py            ← the one home for sizing coefficients
│   ├── request_budget.py      ← monotonic end-to-end deadlines for answers
│   ├── cancel_scope.py        ← the stop signal a sync carries into one item
│   ├── analytics.py           ← Parquet exports + the DuckDB query surface
│   ├── evalset.py             ← de-identified eval cases from the ledger
│   ├── evaluation/            ← the evaluation plane: contracts, snapshots,
│   │                            proof, cohorts, variants, replay, metrics,
│   │                            gates, report, candidates, runner, store,
│   │                            benchmark (the capacity measurement), public/
│   │                            (scores on public sets in throwaway regions)
│   ├── tuning/                ← the tuning plane: stages (which retrieval
│   │                            step lost the document), space, refusion,
│   │                            strategy, executor, gates, bundle, tracking,
│   │                            store, runner, objective (what "better"
│   │                            means), glossary (what every measure means),
│   │                            health (live stage rates)
│   ├── readiness/             ← the readiness plane: contract (what this
│   │                            build supports, derived), probes (executable
│   │                            demonstrations), gates (the four go/no-go
│   │                            sets), runner (the verdict)
│   ├── sharding.py            ← `pheasant shard plan`
│   ├── decision.py            ← the gate vocabulary both planes share: a
│   │                            GateSet that cannot be constructed empty
│   ├── jobs.py                ← per-source progress: phase, rate, ETA, stalled
│   ├── config/                ← schema.py (dataclasses), loader, profiles,
│   │                            model (ModelMixin), assistant_decisions
│   ├── sync/                  ← engine, connectors, vanished (deleted files
│   │                            leave on any sync), archived (removed
│   │                            documents are never read), web_connector (listed
│   │                            URLs, per-page revalidation), cancellation
│   │                            (stop a sync from any process: between
│   │                            items, inside one, or by ending its worker),
│   │                            request_ledger (a queued sync as a row: what
│   │                            a cancel and a redelivery are checked against),
│   │                            supervision (ending a sync child that will not
│   │                            stop, and healing what that leaves),
│   │                            enrich_passes (the graph-linking
│   │                            passes after indexing, each timed),
│   │                            graph_history (the interval-gated
│   │                            snapshot), watcher,
│   │                            scheduler, background_jobs (startup
│   │                            syncs and beats as watchable jobs), locks,
│   │                            queue, log_queue, graph_events (commit
│   │                            announcements), saturation (the commit-
│   │                            authority ceiling), preparation (what a
│   │                            file worker hands the writer), worker_pool,
│   │                            worker_transport, grpc, pdf_split (one
│   │                            long PDF's pages read by the fleet)
│   ├── a2a/                   ← A2A protocol, cards and signing
│   ├── drafts/                ← grounded drafts and their six exports
│   ├── packs/                 ← knowledge packs: the signed file, versions
│   ├── registry/              ← sources, knowledge base names, owners,
│   │                            placement
│   ├── upkeep/                ← the one caretaker: rules, holds, repairs
│   ├── extensions.py          ← the extension contract
│   ├── connectors/            ← first-party SDK plugins: gdrive,
│   │                            sharepoint, exa_webset
│   ├── federation/            ← live sources: the client, read policy, the
│   │                            fourth arm, telemetry, the call audit, keep
│   ├── connections/           ← accounts connected while the region runs:
│   │                            vault (AES-GCM rows, the key kept elsewhere),
│   │                            providers (what can be connected, and each
│   │                            one's check), google (Drive sign-in, refresh,
│   │                            service accounts), resolve (how any process
│   │                            reads a secret: environment, then connection)
│   ├── ingestion/             ← pipeline, chunking, chunk_plan (the per-
│   │                            file planner), packing (units to chunks),
│   │                            content_types, taxonomy, pdf_pages,
│   │                            extractor (7 doc formats), notebook
│   │                            (.ipynb as its cells), okf (OKF
│   │                            frontmatter, per file), captioner,
│   │                            transcriber, office, msdoc, docx_text,
│   │                            media (image bytes, content-addressed
│   │                            under /state), pdf_pages (PDFium, the
│   │                            native reader), pdf_write (test/benchmark
│   │                            PDFs); equations as LaTeX:
│   │                            omml (Word math), pdf_objects + pdf_glyphs
│   │                            (the builtin reader's glyphs), pdf_math +
│   │                            pdf_regions (what on a page is math),
│   │                            math_layout (geometry to TeX), tex_symbols
│   ├── graph/                 ← model, simple (the indexer's working set),
│   │                            retraction (what re-indexing a file takes
│   │                            back: stale chunks, embeds, imports, calls,
│   │                            symbols),
│   │                            code_analysis + code_scan + code_imports
│   │                            (symbols/imports/calls for 22 non-Python
│   │                            languages, and import -> file resolution),
│   │                            sql (the serving read surface), builder,
│   │                            enrichment, capacity, traversal,
│   │                            media_links (documents -> images they show),
│   │                            okf (OKF bundle detection + its graph),
│   │                            figures (what an answer can show)
│   ├── search/                ← text_store (pg_textsearch BM25 / tsvector),
│   │                            pg_textsearch (the BM25-extension lexical
│   │                            query), graph_search, hybrid, fusion (the one RRF
│   │                            loop, two entry points), explain (the stage
│   │                            block's declared shape), criteria, vector,
│   │                            vector_indexer (embed-on-sync, off the
│   │                            commit loop), ranking (the tunable
│   │                            parameters, fleet-scoped), corpus_shape
│   │                            (the facts a plan reads, held off the
│   │                            question path), keep_warm
│   ├── artifacts/             ← typed records, policy, projection, formation,
│   │                            reinforcement, synthesis, versions/publications
│   ├── persistence/           ← time_travel + document_history (past
│   │                            versions, and the views `as_of` reads),
│   │                            state_store, backends (PostgreSQL only),
│   │                            pg_driver (pg8000 + the pool: DSNs, TLS,
│   │                            round trips, errors), pg_liveness,
│   │                            schema, lexical_index (the pg_textsearch
│   │                            index and its migration), graph_store
│   │                            (file|rows), graph_rows
│   │                            (the delta write), graph_frontier (a
│   │                            walk's out-edges, bounded ones read in
│   │                            key order), derived_indexes (indexes
│   │                            added after their tables, once per
│   │                            region), graph_codec (rows to
│   │                            attributes, and the XOR generation fold),
│   │                            receipts (what happened to what a caller
│   │                            submitted), prewarm (the search path's
│   │                            tables read into cache at wake), manifest,
│   │                            migrate, paths
│   ├── services/              ← the application layer: one implementation per
│   │                            operation, two transports. errors (refusals
│   │                            both surfaces spell the same, with a stable
│   │                            code and a retryable flag), retrieval,
│   │                            graph, assistant, ingestion (submission and
│   │                            receipts), snapshots (seal and the drift
│   │                            refusal), media (image bytes by node),
│   │                            index_queue (the pre-claim interval: what
│   │                            a published sync is doing before an
│   │                            indexer claims it), inventory (what the
│   │                            knowledge base holds: overview, documents),
│   │                            quality (each file's health and data
│   │                            quality, flags with reasons; + the
│   │                            cleanup list),
│   │                            inventory_detail (one source, one document,
│   │                            the links between documents), source_browser
│   │                            (a source as folders and files, one file
│   │                            read for a viewer), source_export (a whole
│   │                            source as one zip, JSONL or Parquet file,
│   │                            paged by size), web_pages (a fetched
│   │                            page's HTML as indexed), scope (a folder, a
│   │                            file, minus excluded documents; @current
│   │                            and @dir resolved), archive (remove a
│   │                            document, keep it out of every sync,
│   │                            reinstate it; + @remove), source_urls
│   │                            (a web collection's pages: add, remove),
│   │                            sync_control (cancel a source's running
│   │                            sync), voice (the composer's dictation:
│   │                            a live transcription session, HTTP only),
│   │                            artifacts + artifact_render (composed
│   │                            files and saved reports, kept until
│   │                            deleted; one pheasant-styled renderer),
│   │                            answer_resume (a streamed answer kept an
│   │                            hour for a reader whose stream dropped),
│   │                            region_status (what is still waking or
│   │                            warming after a scale-to-zero wake),
│   │                            connections (connect, check, sign in, remove),
│   │                            access (who may use the region, granted by
│   │                            its users; customer organizations) +
│   │                            identity_delegation (a grant as a role on a
│   │                            request), models (the catalog: pick per
│   │                            question, switch the embedding model),
│   │                            usage (tokens, activity, latency and cost for
│   │                            the operator), telemetry_status (the Admin
│   │                            Telemetry tab: destinations, signals, each
│   │                            extension's), fleet (claim a slot for a new
│   │                            knowledge base, capacity requests),
│   │                            quick_add (one field to sources, for the UI's
│   │                            Add box and MCP add_source)
│   ├── mcp_server/            ← server.py (MCPServer), tools.py (PheasantTools),
│   │                            assistant_tools (answer, visuals, images),
│   │                            compose_tools (compose_artifact as a job),
│   │                            apps/knowledge_view.html (the MCP App view)
│   ├── api/app.py             ← the HTTP surface (+ per-plane routers:
│   │                            assistant_routes, readiness_routes, …)
│   ├── assistant/             ← grounded answering + workflows: answering
│   │                            (around every workflow), routing (depth,
│   │                            visual, shape), inventory (questions about
│   │                            the knowledge base itself, + @pheasant),
│   │                            inventory_focus (one source / document /
│   │                            links, + paging), inventory_browse
│   │                            (@taxonomy), inventory_scope (@current /
│   │                            @dir / @exclude on a lookup), keywords (first-word
│   │                            @table, @doc, @search …), search_answer,
│   │                            conversation, longform, compose_review
│   │                            (a composed artifact checked identifier
│   │                            by identifier), decisions (the
│   │                            Decisions API client), workflows/
│   │                            decision_gates (the loop's judgements;
│   │                            decision_questions, what they ask),
│   │                            compose (the compose shape's breadth,
│   │                            window and review), agentic_prompts,
│   │                            visuals, visual_specs (the shape grammar),
│   │                            visual_uml (class/activity/state/use case),
│   │                            visual_export (Mermaid / Markdown)
│   ├── web/                   ← web research's two outside calls: search
│   │                            (SearXNG) and reader (one public page, read
│   │                            carefully)
│   ├── speech/                ← Listen: the speech wires, and Markdown
│   │                            to sentences
│   ├── sandbox/               ← WASM runtime, sandboxed connector, accel/
│   ├── deployment/            ← roles, serving durability, mounts,
│   │                            wake_gate (the api's port while its
│   │                            database wakes), database (`wait` and
│   │                            `ensure` for deployment startup commands)
│   ├── security/              ← path_policy (what may be read),
│   │                            corpus_policy (what may never be indexed),
│   │                            acl, idp
│   └── telemetry/             ← metrics.py (Prometheus exposition),
│                                interactions.py (the observation plane),
│                                destinations.py (where telemetry goes:
│                                OTLP, Application Insights, a test span)
├── ui/                        ← React + Vite workspace (baked into the image)
└── tests/                     ← 497 pytest modules, on PostgreSQL + NATS, no network
```

Key entities: **knowledge base** (`kb_id` = `pheasant.name`) → **sources** →
**artifacts** (stable ID `file:{source}:{relpath}:branch={b}`) → **chunks**
(+ full-text index) and graph nodes (symbol / entity / heading / memory_record /
external_reference) with edges (contains / has_chunk / has_heading / mentions /
references / imports / calls / similar_to / supersedes / about). Full grammar:
`docs/graph_model.md`.

---

## 3. Canonical commands

```bash
echo "OPENAI_API_KEY=sk-..." > .env && docker compose up -d           # pheasant-kb
docker compose exec api sh -c 'cat /run/pheasant/secrets/api-token'  # UI/MCP token
docker compose run --rm backup | restore <name> [--force]             # pheasant-kb backups

pip install -e ".[dev,mcp]"
docker run -d --name pheasant-test-pg -p 127.0.0.1:55432:5432 -e POSTGRES_USER=pheasant \
  -e POSTGRES_PASSWORD=test ghcr.io/esatt10/pheasant-postgres:$(cat deploy/postgres/TAG)
docker run -d --name pheasant-nats -p 127.0.0.1:14222:4222 nats:2.10-alpine -js
PHEASANT_TEST_POSTGRES_DSN=postgresql://pheasant:test@127.0.0.1:55432/pheasant pytest -q
ruff check src tests && ruff format --check src tests

pheasant setup [--advanced|--accept-defaults|--answers F]
pheasant scan                              # project RAM/disk/time before indexing
pheasant validate && pheasant doctor
pheasant sync --source <name> --mode incremental|full|validate_only|repair
pheasant serve --role all|api|indexer|graph|worker|logger  # worker refuses: use `pheasant worker`
pheasant worker --transport grpc           # stateless preparation worker
pheasant queue status|drain|requeue-dead
pheasant shard plan [--emit DIR]           # split a corpus across regions;
                                           # --emit writes each region's files
pheasant export parquet [--table NAME]      # /exports/parquet/<kb_id>/*.parquet
pheasant export query "SELECT …"            # SQL over an export directory
pheasant export tables [--schema]           # what is exportable; --schema for columns
pheasant eval bootstrap                     # de-identified eval cases from real traffic
pheasant eval taxonomy                     # the evidence taxonomy: what each event licenses
pheasant eval proof --query … --target … --event explicit_accept
pheasant eval run [--mode current_state|historical --as-of T]
pheasant eval report [--run ID] [--json]
pheasant eval trend --metric known_positive_reciprocal_rank
pheasant eval status [--watch]             # a batch's live phase/progress, from /state
pheasant tune diagnose                     # which retrieval stage is losing documents
pheasant tune run [--apply]                # diagnose, search the blamed stages, gate a winner
pheasant tune show [--yaml]                # the parameters in force, and where they came from
pheasant tune bundles|apply <id>|rollback [--to] # the fleet's retrieval overlay
pheasant tune lineage                      # every configuration ever served
pheasant tune explain [term]               # what a measure means, and does not
pheasant tune status [--watch] | report
python -m pheasant.evaluation.benchmark    # measure a batch against the capacity model
pheasant eval bench pr [--out F]           # score this checkout on public sets, no paid model
pheasant readiness contract                 # what this build supports, and what it does not
pheasant readiness check [--gate-set core]  # probe the region; exit 0 only on GO
pheasant egress [--allow HOST] [--json]    # outside addresses this config calls; exit 1 if any
pheasant mcp --transport stdio
pheasant client-config claude-code|cursor|vscode
pheasant config show                       # resolved config after profile+YAML+--set

docker compose --env-file .env -f deploy/compose/docker-compose.scale.yml up --scale indexer=1 --scale worker=4  # generic fleet (CI)
```

For deployment/configuration work, load
`.agents/skills/pheasant-deploy/SKILL.md` before changing files or containers.
Agents *querying* a region (raw hybrid search + graph traversal, judged by
their own harness) use `.agents/skills/pheasant-retrieval/SKILL.md`; agents
*offloading a composition* (a new artifact built from documented parts, as a
job: MCP `compose_artifact` + `get_job`) use `.agents/skills/pheasant-compose/SKILL.md`.
Agents *adding* content (register a source, edit a web collection's pages,
submit documents) and then relying on it use
`.agents/skills/pheasant-ingest/SKILL.md`: on a fleet a write only publishes a
sync, and its job reads `succeeded` before anything is indexed. Agents that
only have a shell use `.agents/skills/pheasant-terminal/SKILL.md`.

---

## 4. Rules

1. **Keep the core indexer deterministic.** Model calls that prepare optional
   GTM descriptions belong in the extension's source preparation, which must
   preserve the deterministic evidence and support model-free publication.
   The optional embedder, captioner and transcriber must each keep a stub path
   so the suite stays network-free.
2. **Treat `/state` as user data.** Schema/layout changes ship a one-shot
   idempotent migration that preserves originals (`*.migrated` rename, never
   delete). New tables arrive via `CREATE TABLE IF NOT EXISTS` in `SCHEMA`.
3. **Stable IDs are contracts.** Changing the ID grammar in
   `docs/graph_model.md` breaks every persisted graph — it needs a migration
   and an explicit decision note.
4. **Idempotency tests are the spine.** `tests/test_sync_idempotency.py` must
   stay green; any sync change adds cases there.
5. **Keep house style:** argparse CLI, dataclass config schema, ruff
   format + lint, pytest, Python ≥ 3.11, type hints. **Code carries no
   comments and no docstrings** (`tests/test_no_comments.py`,
   `ui/tests/no-comments.test.mjs`): the one exception is a tool directive
   (`# noqa`, `# type:`, `# pragma`, `// @ts-expect-error`, `// eslint-disable`
   and the like). Rationale lives in `docs/`, in this file, in the commit
   message and in tests that fail when it is broken. Text a program reads at
   runtime (MCP tool, resource and prompt descriptions, FastAPI route
   descriptions, pydantic schema descriptions, argparse help) is an explicit
   string (`mcp_server/descriptions.py` and its extension twins, `description=`
   on a route, `json_schema_extra`), never a docstring.
   `tests/test_mcp_surface_snapshot.py` holds the MCP surface.
   **Agents are never sent the whole tool list** (`mcp_server/front_door.py`,
   `tool_finder.py`): `/mcp` and `/mcp/agent` list `EVERYDAY` in short form plus
   `find_tools`, `use_read_tool` and `use_tool`, about 5 KB against 200+;
   `<address>/all` lists every one (the terminal reads it). The doors go through
   the outermost `call_tool`, so permission, knowledge base, telemetry and the
   direct call by name are the tool's own. A new tool needs nothing here unless
   people ask for it in words its text lacks (`ALSO_SAID`,
   `tests/fixtures/tool_requests.json`). In process, `list_tools()` with no
   address is still the full list. `tests/test_mcp_front_door.py`.
   The comments and docstrings were removed in one commit (the strip; its
   parent, `95cfd69c`, is the last tree that has them). To recover why a line
   is the way it is: `git show 95cfd69c:<path>`, or `git log -S<text>`.
6. **PostgreSQL and NATS are the only state store and queue.** Do not add a
   second backend behind a switch: every one this repo had (SQLite, the
   database `local` queue, the graph file) doubled the test surface and hid
   defects on the side CI ran less. A `storage.backend` or queue backend other
   than the supported one is a startup refusal.
7. **The defaults are pheasant-kb's; standalone stays one switch away.**
   An unset key takes pheasant-kb's value (`config/flagship.py`, pinned to
   `deploy/compose/pheasant-kb.yaml`): the queue, the role split, the graph
   service, gRPC workers, OpenAI models. The values written in `schema.py`
   are the **standalone** table (the same PostgreSQL state store, no queue,
   `--role all`, offline stubs, no key), selected by `pheasant.defaults:
   standalone` or `PHEASANT_DEFAULTS=standalone`, and every change must leave
   it fully functional and model-free: the suite runs on it (`conftest.py`),
   each seam owes a test asserting that path is unchanged, and the image's
   first-boot config builds on it. Every config this repo ships names its
   table (`tests/test_flagship_defaults.py` fails one that does not), because
   a partial config that names none silently becomes a pheasant-kb config.
   `PheasantConfig()` is always standalone (a dataclass constructor cannot
   consult a table); "the default" is `model_validate` or
   `flagship.default_config()`, and a caller that edits a default dump and
   builds again takes `default_config_data()`, which leaves the storage paths
   derived from `state_path` unset.
8. **The MCP tool surface is public API.** Renaming or removing a tool breaks
   deployed agents — additive evolution only, deprecate before remove. One
   sanctioned exception to date: `export_obsidian_notes` was removed outright
   when the exporter behind it was deleted, because there was nothing left for
   the tool to do. Builder's five question tools went the same way in 2.10
   (`list_question_companions`, `get_question_companion`,
   `list_builder_questions`, `start_question_companion_job`,
   `find_question_packages`). That is a precedent for "the feature is
   gone", not for renames.
9. **Some things stay local.** The Azure kit and case study under
   `examples/compose-ai-platform/` are never pushed, and irreversible
   operations (state migrations on a live region, production applies,
   package deletes) are run by the owner, not by an agent.
10. **Verify against the real thing.** Postgres, NATS, wasmtime and a real
    container have each caught bugs a mock could not. When a change touches a
    backend, run that backend. When it touches the image, build the image.
    The suite itself runs on PostgreSQL and NATS: every CI test job starts
    `deploy/postgres` (built by `.github/actions/pheasant-postgres`) with
    `PHEASANT_REQUIRE_PG_TEXTSEARCH=1` and a JetStream broker, and
    `tests/conftest.py` clones a migrated template database per test (a
    module-scoped fixture shares its module's) and gives each test its own
    stream, subject and durable. Locally it is
    `PHEASANT_TEST_POSTGRES_DSN=… pytest -q` against a Postgres 17 that
    preloads pg_textsearch (the conftest exits with the `docker run` line if
    the variable is unset), with NATS at `PHEASANT_TEST_NATS_URL` (default
    `nats://127.0.0.1:14222`; a queue test fails, never skips, without it). Neither replaces running the thing you changed. The same holds for the `agent` extra the image ships: CI's 3.12
    leg installs it with `PHEASANT_REQUIRE_AGENT=1` (a skipped agentic test is
    a failure there) and the 3.11 leg does not, so both sides of
    `workflow: auto` run on every PR — `tests/test_workflow_coverage.py` holds
    both. Locally, `pip install -e ".[agent]"` or those tests skip.
11. **Config-schema changes owe the config surface an update.** Adding a
    *top-level* section to `src/pheasant/config/schema.py` needs three things:
    a mention in `docs/configuration.md`, a `Section` in
    `src/pheasant/setup_wizard.py`, and an entry in `LIVE_APPLICABLE_SECTIONS`
    (`api/app.py`) saying whether a running server can pick the change up.
    `tests/test_config_surface_freshness.py` fails CI on all three,
    mechanically. **Individual field defaults need no second edit** — the
    wizard reads them off the live dataclasses — and neither does **nesting**:
    `model_validate` derives it from the annotations, so a nested section is
    constructed because its type says it is one. That last edit used to be a
    fourth, hand-written branch that the freshness test did *not* cover, so a
    section added without it loaded silently as defaults.
12. **DuckDB is read-side only.** `src/pheasant/analytics.py` uses it as a
    Parquet writer and a query engine over `/exports`; it must never become a
    `storage.backend` or appear on the sync path. Three reasons, each measured
    or documented: the write path is single-row OLTP (per-artifact `DELETE` +
    re-`INSERT`, conditional-`UPDATE` lease claims, `UPDATE … RETURNING` queue
    claims), which is a bulk-columnar engine's worst case; DuckDB's FTS index
    is rebuilt wholesale rather than maintained, which would break pillar 2;
    and its exclusive *file* lock blocks other processes from opening the
    database at all, where every tier of a region reads the state store at
    once. The export
    takes no lease and issues nothing but `SELECT`, which is what makes it safe
    to run during a sync.
13. **One operation, one implementation.** An operation both surfaces expose
    lives in `src/pheasant/services/` and nowhere else; `api/app.py` and
    `mcp_server/tools.py` parse a request, call it, and marshal the answer.
    Layering is transport → services → domain → persistence with no upward
    edges, and both halves are tests, not conventions
    (`tests/test_surface_conformance.py`, `tests/test_service_layering.py`).
    Adding an operation to one surface only is how the last four divergences
    started; if it genuinely belongs to one transport, say so in the adapter,
    where a reader can see it.
14. **Check dependency licenses before adding or upgrading them.** Prefer
    permissive application dependencies (MIT, BSD, Apache-2.0, PostgreSQL
    License). Read the upstream license and any commercial-use clauses for
    the exact version being selected; do not rely on memory, a package badge,
    or the top-level package's license alone. Check transitive dependencies,
    optional extras, bundled native libraries, and deployment images too.
    Do not introduce terms that prohibit or limit commercial use, restrict
    hosted/service offerings, or require payment or a separate commercial
    license for Pheasant's intended proprietary distribution or hosted use.
    This includes dual-licensed dependencies when the available free terms
    cannot support that use without a commercial exception. Copyleft is not
    itself a commercial-use prohibition: assess its actual source-sharing
    and redistribution obligations and prefer a permissive replacement.
    Optional paid support or a commercial offering alongside a sufficient
    permissive license is not a reason to reject a package.
    Record the selected version, applicable license, upstream source URL and
    relevant transitive findings in the change/PR notes. If terms are missing
    or unclear, do not add the dependency; select a verified alternative or
    report the unresolved requirement. PyMuPDF/MuPDF (AGPL or commercial),
    Psycopg and its pool (LGPL) and the TimescaleDB image (Timescale terms)
    were removed for this rule and replaced by PDFium (`pypdfium2`,
    BSD-3/Apache-2.0), pg8000 + SQLAlchemy's pool (BSD-3, MIT) and
    `deploy/postgres` (PostgreSQL + pg_textsearch, PostgreSQL License); do not
    reintroduce them (`tests/test_pg_driver.py` and
    `tests/test_workflow_coverage.py` fail if they return), and keep
    `pg_textsearch`. This rule governs third-party dependencies, not
    Pheasant's own licensing.
15. **A feature is an agent action first.** Whatever changes something is an
    `act(...)` in `services/agent_*.py` (or an extension's `chat_actions`)
    whose `covers` names its routes and tools, with its right, level, undo,
    cost and one example ask; or it has a written reason in
    `services/agent_parity.py` why it stays with the person. A delete shows
    exact items and holds them. A setting is an `Item` in
    `services/setting_catalog.py`. Every action has a row in
    `tests/test_agent_actions.py`, which says its example, presses the card
    and reads the record. An extension with an undeclared change stops the
    start. The ten rules are in `docs/how-to/agent-actions.md`, the steps in
    `.agents/skills/pheasant-add-action/`.

---

## 5. How the system works now

### Surfaces and layering

**transport → services → domain → persistence, no upward edges.** pheasant has
two public APIs — HTTP (whose largest consumer is the bundled UI) and MCP
(whose consumers are agents) — and they are one implementation exposed twice.
That is now true; it used to be documentation. `api/app.py` referenced
`PheasantTools` once, for introspection, and four of the five shared
operations had already drifted apart, including `relevant_files` applying the
memory policy over HTTP and not over MCP — an agent could be served a record
the region *knew* had been corrected.

An operation lives in `services/` once and owns retrieval criteria, the
over-fetch, the memory policy, metrics and **its refusal text**. The two
transports are adapters: parse a request, call one function, marshal the
answer. A behaviour that differs between the surfaces has to be a difference
in an adapter — a thing a reader can see — rather than a difference between
two implementations, which is a thing nobody sees until it is reported.

Refusals are `ServiceError(ValueError)` subclasses carrying a `status` hint, so
the MCP server's existing `ValueError`/`KeyError` → `ToolError` translation and
HTTP's 400 both keep working, and each adapter can be taught the richer mapping
independently.

Two tests hold it. `tests/test_surface_conformance.py` drives the same
operations through both surfaces against one corpus and asserts identical
results *and* identical refusal text — it is what found the `graph_generation`
bug below. `tests/test_service_layering.py` is an import-graph test: no module
imports a layer above its own, `services/` imports no transport, and every
package declares its layer, with `cli.py` and the benchmarks named as
composition roots because building a transport is their job.

### Ingestion

A connector lists items and reads their bytes; the engine skips anything whose
sha256 is unchanged **before** reading it, which is what makes a re-sync free.
Text is parsed by content type, chunked, and written to the state store and the
full-text index; the graph builder adds nodes and edges; enrichment resolves
cross-source references.

**Seven document formats** extract real text: `.pdf`, `.docx`, `.pptx`,
`.xlsx`, `.doc`, `.rtf`, `.epub`. Providers are `auto` (default), `native`,
`builtin` (stdlib only) and `sandboxed` (the PDF tokenizer inside a WASM guest
with no host imports). `DOCUMENT_EXTENSIONS` and `EXTRACTED_EXTENSIONS` are
asserted set-equal — that drift is exactly how a format gets accepted and then
silently indexed as nothing.

**Code in 23 languages becomes graph structure.** Python is read with `ast`;
every other language in `content_types.CODE_LANGUAGES` by deterministic
patterns over text whose comments and strings are masked first
(`graph/code_scan.py`), so a commented-out import draws no edge. Imports
resolve to files per language (`graph/code_imports.py`): relative specifiers
against the importer, qualified names by path suffix, and packages, the
standard library and namespaces to nothing. That last case is the important
one, because an edge to a guessed file is indistinguishable from a real one.
The WASM resolver knows only Python imports and links, so
`accel/cross_source.py` hands every other reference type to the Python
resolver rather than dropping it. Non-Python call targets carry their
language in the ID; Python's is unchanged. `tests/test_code_analysis.py`
pins one file per language, including a ghost hidden in a comment or string.

**Equations become LaTeX** when `ingestion.extractor.math: latex` (default
`off`, which is byte-identical to before). Word math (OMML) converts element
by element (`ingestion/omml.py`), the same walker under the builtin and
python-docx readers (`docx_text.py`). A PDF has no math markup, so equations
are rebuilt from glyph *layout*: math fonts and math characters seed regions,
which grow by touching rules, fraction bars and radicals (`pdf_regions.py`),
and each region is parsed geometrically (`math_layout.py`: fractions,
radicals, limits, tall delimiters as matrices/`cases`, scripts). TeX's
OML/OMS/OMX fonts are decoded by code, including matplotlib's BaKoMa shift
(`tex_symbols.py`). It runs under every provider: `native` reads PDFium's
characters (codes for unmapped glyphs, in content-stream order) and paths,
with each advance from the builtin reader's `/Widths` (`pdf_pages.py`), `builtin` and
`sandboxed` interpret the content stream themselves (`pdf_objects.py`,
`pdf_glyphs.py`), and the sandbox's lexer is the Rust `pdf_lex` export,
asserted byte-identical to `lex_pdf`. A page with no math is the old text,
the setting enters the source fingerprint only when on, and
`pdf_reader_version(math)` carries `+math` so a fleet worker that cannot read
equations has its page range read locally. Pictures of equations, outlined
glyphs and scans are not read; a variable set in the body font's italic is
prose. `tests/test_document_math.py`, `tests/test_math_reading.py`.

**Images and audio** are captioned/transcribed into indexable text that flows
through the normal path. Both default to a deterministic offline stub, and an
authored `<file>.caption.txt` / `.transcript.txt` sidecar always wins.

**Pages, pictures and recordings are read outside the sync** (`media/`,
`sync/media_pass.py`, `services/media_*.py`, `ingestion.media`, off by default;
`/media/*`, MCP `manage_media` / `check_media_link` / `search_videos`). A sync
only opens a `media_jobs` row; a background reader measures the file, prices it
(over `ask_above_dollars` an Admin says yes) and reads it, keeping each paid
step in `media_parts` keyed by content, so a stop or a rebuild never pays
twice; the next sync applies the record as ordinary chunks plus `chunk_places`
(page and boxes, or start and end). FFmpeg and libheif live only in
`media-worker/` (its own image, no network, one job at a time; bump
`media-worker/TAG` when `media/opener.py` or its Dockerfile changes), reached
over a socket. Picture vectors are their own search arm (`picture`). A `place`
rides every hit and citation. A `sure` sponsor part is left out by
`search/media_hits.py` in search *and* in whole-document reads
(`document_assembly.document_descriptors`) unless `include_sponsors` or the
question asks. YouTube is never downloaded.
`docs/how-to/pages-pictures-video.md`.

**Structural taxonomy** (`ingestion/taxonomy.py`) is opt-in per source. Six
rules detect headings across mixed conventions, ordinals are parsed and
reconciled so a document's two spellings of "four" are one number, and chunks
are cut at section boundaries so one chunk is one section.

**Chunking is planned per file** when `chunking.strategy` is `auto`
(`ingestion/chunk_plan.py`): the source type and extension pick a profile for
free (code by top-level block, config by blank-line block, Markdown by heading,
memory one record per chunk, Slack by message, spreadsheets by row with the
header repeated), and everything else gets a bounded structural scan -- 32 KB
plus 48 windows of 4 KB, ~3 ms on 41M characters -- that turns on only the
heading rules a document uses and sizes chunks to its sections.
`ingestion/packing.py` then merges a document's own units up to the target,
splits only what exceeds the ceiling, and overlaps only inside a split.
`fixed` (alias `semantic`, the default) is byte-identical to before; the
other strategies put `PLANNER_VERSION` in the source fingerprint and record
the plan on the artifact node as `chunk_plan`. Every shipped fleet profile
(`deploy/compose/pheasant-kb.yaml`, `deploy/compose/fleet.yaml` and their answer files)
sets `sync.source_processing.chunk_strategy: auto`; single-container profiles
stay `fixed` (rule 7), and `tests/test_flagship_defaults.py` and
`tests/test_compose_fleet.py` hold both.

**Open Knowledge Format bundles are detected, not registered**
(`ingestion/okf.py` per file, `graph/okf.py` per source). A concept's
frontmatter rides its artifact node as `okf`; once a source is indexed,
`graph.okf.apply_source` decides which directories are bundles (an OKF
`index.md`, `okf_version`, or a conformant tree corroborated by an
OKF-only key; `type:` alone is Hugo too) and draws types, tags, links,
provenance, computation contracts, listings and log history as a **diff**
owned by `enrichment_pass: "okf"`. It walks the source rather than the graph
and retracts per edge, so a `references` edge sharing a pair survives.
Staleness is not stored because it is a function of the clock.
`docs/how-to/okf-bundles.md`. **Detection** (`graph/okf_detect.py`) measures
an indexed directory's concept share over what its `index.md` lists, so a
repository that *is* a bundle is not split by the developer docs beside it,
and hidden folders (`.github/`) count either way. **Every bundle document's
nearest index** is one `indexed_by` edge (`graph/okf_index.py`: whether that
index lists it, by file or folder, and the entry's words read by a
deterministic `classify` as superseded / deprecated / stale / draft / current
/ a stated date; boilerplate gets none). At retrieval `okf_index.annotate`
follows it one hop for every `.md` hit (`services.retrieval._search` and the
answer retriever; one `remote_okf_index` call on a fleet) and gives the hit an
`okf` block whose verdict puts the index first, says when it and the document
disagree, and reads `stale_after` against the clock; `chat.build_prompt` adds
it under the passage. **Uploads keep their folders**
(`landing.safe_relative_path` in `store_upload`; the drop zone walks dropped
folders and has a folder picker), so a bundle uploaded as files is detected
like a folder or an archive. **Archives are ZIP or tar** (`sync/zip_archive.py`:
`.tar`, `.tar.gz`/`.tgz`, `.tar.bz2`, `.tar.xz`, nesting across formats,
one adapter per format behind one set of safety rules); the outermost tar is
indexed once per process, a compressed one decompressed once into a bounded
temporary file, so members are read by seeking rather than by decompressing
again each time. `tests/test_okf_index.py`, `tests/test_tar_archives.py`.

**A passage knows where it sits** (`graph/provenance.py`, since 2026-11-21).
`next_chunk` chains a document's chunks, `section_has_chunk` links a heading
to every chunk holding its own text, `next_heading` orders the sections, and
`chunk_index`/`order` and pages (`page_start`/`page_end` on chunks and their
rows, `page` on headings) say it as numbers. Pages come from PDFium's page
texts: `extractor.paged_text` finds each page's tidied text in the tidied
whole, so the text, chunk ids and every index are byte-identical, and a
document it cannot align gets no pages rather than wrong ones (`PagedText`, a
str dropped by the pipeline at once). The builder prefetches every node and
pair a document touches (`_prefetch_structure`) so the fleet writer's working
set reads a document in a few statements. **Nothing that ranks reads any of
it**: relationship search and the row store's `candidate_edges` skip the edge
types, node search and the node index skip the attributes, facts call them
structural, answer expansion does not root at chunks or headings, and a
search's `expand` excludes them by default. `tests/test_chunk_provenance.py`
compares every one with the structure stripped, and
each guard was seen failing without it. Re-indexing also removes sections a
document no longer has. A region adopts it with a `full` sync.

**A listed `llms-full.txt` is indexed as its pages** (`sync/web_bundles.py`),
each at `<host>/.../llms-full.txt/<page path>.md` with the page's own URL, so an
edit rewrites one page instead of the whole site. Page starts are read from the
four real formats (front matter with `url:`, `# Title` then `Source:`, and, with
neither, `---` before a `# Title` outside a code fence); only the bundle's own
host counts, no byte is dropped, and a file with fewer than two pages is read
whole. The checkpoint's `bundles` holds each page's sha256, so a 304 or a file
not yet due lists its pages without a request and the engine skips them unread.
A failed, HTML or less-than-half-size answer keeps every page and is reported
unreadable (a `full` sync accepts a real shrink); a stopped pass records nothing
for that file. An edit's cost follows the edit, not the region: a link is
resolved through `enrichment.PathIndex` (paths by their last two parts) and
`SimpleMultiDiGraph._in` finds a removed node's edges, where both used to scan
everything held (145 edited pages of 7,348 went from 266 s to 49 s).
`tests/test_web_bundles.py`, `tests/test_graph_scaling.py`.

**Deletions are synced, not just additions.** An incremental sync removes
what a complete listing no longer contains (`sync/vanished.py`, opt-in per
connector through `complete_listing`), and re-indexing an edited file retracts
the imports, calls and symbols its new text dropped (`graph/retraction.py`).
After either, incremental equals a full sync of what is there now.

**Every source has a sync pipeline, and the Syncs page is where it is
adjusted** (`sync/pipeline.py`, `services/sync_pipelines.py`; `/sync/pipelines*`,
MCP `list_sync_pipelines` / `describe_sync_pipeline` / `configure_sync_pipeline`
/ `delete_sync_pipeline` / `list_pipeline_documents`; `ui/src/pages/SyncsPage.tsx`).
Adding a source stays one field: the pipeline is derived from it, and its
settings are `sources[].sync` (`schedule` auto|manual, `paused`, `pipeline`,
and for web collections `max_items_per_run`, `min_request_interval_seconds`,
`respect_robots`). `runs_automatically` is the one test every automatic
trigger asks (beat, startup via `startup_sources`, watcher, git), so a paused
or manual pipeline cannot be started by a path that forgot; a deleted one is
also refused when asked (`PIPELINE_DELETED`, 409). The document ledger is
per document: last read, last changed, next check, the server's answer, and
`file_quality` (`services/sync_ledger.py`), built once per version of the
source -- the taxonomy snapshot's key plus the checkpoint's write time, which
a recheck moves -- and kept in `quality.cached_view`, so a page of a large
source is a filter over numbers rather than a rebuild of every row. **A web collection is paced per host** (`sync/web_pacing.py`):
robots.txt `Crawl-delay`, cached a day in the cursor, is one slot schedule
shared across the prepare threads, and a paced host gets a per-run budget
(~55 minutes of its delay, or `max_items_per_run`) planned at listing time
over the due pages sorted most-waited first -- so a first sync of a large
paced site is a series of short runs, never a 13-hour one holding the
indexer. **Each sync is an OpenTelemetry-shaped trace** (`telemetry/sync_trace.py`):
a `pheasant.sync` span and one `pheasant.sync.<phase>` child per progress
phase, written as one `{"type":"otel.span",...}` JSON line to stdout (which
is what Container Apps ships to Log Analytics) and exported over OTLP when an
SDK provider is configured. `resource["pheasant.role"]` names the tier
(`PHEASANT_ROLE`: `serve` sets its role, `pheasant sync` defaults to `cli`,
and a sync child inherits it). It joins the caller's ambient trace; a sync child
process returns its spans in `details.otel_spans` and the parent emits them,
and a child that dies gets an error span from the parent. The `trace_id` is
on the sync event, so the Syncs page's runs name the trace to search for.
`tests/test_sync_pipelines.py`.

**The indexer's queue runs in lanes, one source per lane** (`sync/lanes.py`,
`sync/writer.py`'s slots; `sync.concurrency.index_lanes` 4 and `live_lanes` 1
on pheasant-kb, 1 on standalone, which is the old serial drain). The elected
indexer is still the one commit authority; what changed is that a full sync of
one source no longer holds the queue. A task is `live` (an edit, a save, a
person's sync) or `bulk` (`payload.priority: "bulk"`: the beat, startup syncs,
GTM catalog refreshes), a source has at most one task running, live work is
claimed first and `live_lanes` lanes are kept for it, and bulk work rotates
across knowledge bases. Startup and the beat *publish* one bulk task per
source (`lanes.publish_sources`, task id `idx-{sha256(kb, source, mode)}`, so
a repeat folds) instead of draining in the writer child. The test that holds
it is `tests/test_index_lanes.py`'s real-engine one: an edit in source A
commits while a slowed full sync of B runs, and with `index_lanes: 1` it
fails. **Lanes share one commit mutex and one graph write lock, so no hold
may be long** (`sync/graph_flush.py`). A full sync's clear finds the source's
nodes by its index (`RowWorkingSet.source_node_ids`), never by walking the
knowledge base, and its removal and its rebuilt delta reach the rows
`BATCH` (500) keys at a time, each captured, written and cleared under one
hold, with the mutex released between them (`graph_delta(limit=)`); the
checkpoint and finalize flush outside the per-item hold, and entity linking
reads in batches (`entity_registry._warm`: 1,612 statements per full pass
became 12). The node search index is flushed the same way: past
`_INDEX_REBUILD_THRESHOLD` pending, a full sync's flush rebuilt the whole
knowledge base's index under the mutex (137 s on the hosted region). Each
batch is followed by `YIELD_SECONDS`, because a lock is not fair on Linux: a
loop that releases and retakes it starved a waiting commit for the whole
flush (48 s on prod; 2.99 s for 100 bare batches in a container, one batch
with the pause). Vector pruning runs outside the mutex (the store has its own
lock). On the hosted region an edit beside a full sync waited 124 s
before this. `tests/test_row_writer.py` (every limited save at depth 1, same
graph as the resident writer) and `tests/test_entity_registry.py` (statements
flat in the mention count) each fail without their half.

**Pasted media bytes are not prose.** `text_tidy.without_inline_data` cuts a
`data:...;base64,` payload to its media type before chunking (one hosted source
had 20% of its passages, and most of its entities, made of them), and
`node_index` caps an entry at `BODY_BYTES`: PostgreSQL refuses a tsvector over
1 MB, and one such node failed its whole batch on every sync.

**A populated node index is only ever written by its delta, and the last save
is batched too.** Linking a large source touched more than
`_INDEX_REBUILD_THRESHOLD` nodes, so its final save rebuilt the index of every
knowledge base in the region (about 500k rows, over ten minutes on prod) under
the commit mutex, and the other sources' syncs read as stalled. The threshold
now applies only to an empty index, and `_finalize_index_state` releases the
mutex after linking and drains through `flush_source` before the last commit.

**Rows go in as arrays, and embeddings never hold a commit.**
`persistence/batches.bulk` writes passages, graph rows, terms and the node
index as one `INSERT ... SELECT FROM unnest(...)` per 1,000 rows, and edges are
deleted by a join on their pairs: a 4 MB document went from 48 s to 27 s
(no embeddings; 142 MB over four sources, 111,883
passages, took 19.4 minutes on a laptop, about 8 s per MB). The BM25 index is the floor,
about 1.4 ms a passage and only 1.6x faster over parallel connections.
`VectorIndexer` drains its queue on its own thread, so a throttled provider
delays the end of a sync, not each document (`WAITING_ROWS` bounds it).

**Documents are saved in groups** (`sync/page_batches.py`,
`persistence/document_writes.py`): up to 32 documents, 500 chunks or 1 s, and at
once when the next one is slow to prepare (`settled`). A group is one rows
transaction, one graph pass with its nodes and pairs prefetched together
(`document_structure.prefetch_documents`), one enrichment transaction, then the
manifest. A stop drops the held group and takes it out of `processed`. A crash
mid-group is safe because `pending_keys` orders documents before what they own
and `graph_delta(only=)` saves an owned node with its document's edge, without
which an edit after the crash orphaned the old chunk. 2,449 round trips for 95
pages became 421; 142 MB went from 25.8 to 16.6 minutes.
`tests/test_page_batches.py`.

**A document is not one hold either** (`sync/graph_flush.add_artifact`,
`GraphBuilder.artifact_steps`). An `llms-full.txt` of 12-72 MB is one document
of tens of thousands of chunks, and on the hosted region four of them held
the commit mutex for minutes each, reported nothing while they did, and were
ended by the 30-minute inactivity limit, which also retired the writer the
other lanes shared. Chunk rows are written before the mutex is taken, the
graph side runs `STEP` (1,000) operations a hold and flushes between them, and
the artifact's node is saved first so an interrupted document is re-read as a
known one. Nodes and pairs are prefetched per step, and a document with no
node yet reads nothing (`RowWorkingSet.assume_new`): 5,856 statements for a
3 MB file became 532, and the longest silence 47 s became 7 s.
`sync_trace.beat()` repeats the last progress line at most every 5 s from real
work only (a flushed batch, a linked entity), and a sync waiting for the mutex
beats only while its holder moves, so a stuck writer still times out. A
timeout names what the sync was doing, never another source's warnings.

**Every committed document has stage timings** (`persistence/document_timings.py`,
`sync/doc_timing.py`, table `document_timings`, 14 days; `GET
/indexing/timings`, MCP `get_indexing_timings`, Activity → Indexing times).
`enqueued_at` is stamped on publish, `claimed_at`/`started_at` by the drain,
`prepared_at`/`committed_at` around the commit mutex and legacy `visible_at`
on sync exit, including interrupted runs. Use `wait_for_visible` for reader
confirmation. Per-source and per-stage p50/p95/p99 come from
`percentile_cont`. Written after the sync, best-effort, never on the commit
path. An answer carries `freshness` (`services/indexing_timings.freshness`:
the newest `visible_at` among the documents it cited, else
`artifacts.last_indexed_at`), which the UI's trust line shows as "Indexed 12 s
ago". `tests/test_indexing_timings.py`.

**Index work is 256 partitions, each owned and fenced** (`sync/partitions.py`,
`sync/partitioned_queue.py`, `persistence/commit_fence.py`; tables
`indexer_members`, `partition_epoch`, `source_watermark`). A task's partition
is FNV-1a of (kb, source), computed by the publisher (0-239; 240-255 held for
a large source's document-scoped work, which nothing publishes yet), on
`<subject>.p.NNN` with a consumer each. Indexers heartbeat (5 s) and split the
partitions by rendezvous hashing; taking one bumps its epoch, and a run's
manifest, graph delta and watermark commit in one transaction that checks the
epoch it claimed under, so a paused or replaced indexer cannot commit after its
successor (`tests/test_indexer_failover.py`). On NATS 2.11+ each consumer is a
`pinned_client` group and `close()` unpins what it pulled -- without that, a
`pheasant queue drain` after another drainer waited out the 30 s pin and
claimed nothing, found by running the suite on 2.11. The shipped stacks run
2.11; CI and the test commands stay on 2.10, where the fence alone holds.
Log-tier batches are keyed apart from index tasks. Prod runs one indexer.

**Words, meaning and links finish separately** (`services/coverage.py`,
`sync/meaning.py`, `sync/failures.py`, `services/address_check.py`). A sync
commits text and owes its embeddings as a `reconcile_outbox` row of kind
`meaning`, paid by the writer's `Catcher` one workspace at a time, so an
embedding outage or spend cap never holds words. `coverage` and `waiting_for`
ride activity items, the ingest monitor and both waits (`until`); searches and
answers carry `loading` only while a searched source is unfinished. Three
identical failures pause a source; first loads run smallest first with 120 s
ageing (`sync/lanes.py`). Addresses are checked before they are added; one
that does not answer in time is `unchecked`, never refused. The embedding
client spreads indexing over the provider's `x-ratelimit-*` allowance, and a
question never waits for it. The UI has one `LoadCard` for Sources, Activity
and Ask. `tests/test_load_coverage.py`, `tests/test_meaning_catchup.py`,
`tests/test_sync_failures.py`.

**A write is "Received" until a reader confirms publication**
(`services/visibility.py`; MCP `wait_for_visible`, `GET
/visibility/wait`, `search_context`'s `visible_after`). Every write that
starts a sync returns `visibility: {source_id, seq, token}`, `seq` from one
Postgres sequence (pheasant_write_seq, not a metric) taken after the bytes land and before the
publish; a claim reads the sequence, so a pass claimed earlier cannot pass a
later token. For a sync token, the source watermark must cover the sequence,
the source must be outside a full rebuild and this replica's resident vectors
must cover the commit's Lance version. Fleet report receipts also check the
actor and the individual operation (`services/artifact_receipts.py`). Report
removal ends in `removed` with `visible: false`. Cross-source links are owed
as a `reconcile_outbox` row (`sync/reconcile.py`) after the source's own
documents are visible, reported as `links.catching_up` and a "catching up"
pill. On multi-lane indexers, `PHEASANT_INDEPENDENT_LINKS=1` lets a
separate writer consume fenced link work in a spare bulk lane. This is
opt-in. Another source's commit during a pass no longer discards it:
`persistence/link_input.py` checks, under the write lock, only the rows the
new links depend on and whether another pass finished meanwhile, and marks
the pass done in the transaction that saves it (`mark_done`, never
`complete`: leaving a nested `with state.conn` commits the outer
transaction). `tests/test_link_progress.py`. See `docs/how-to/worker-fleet.md` for recovery and rollback.
The UI's receipts (`ui/src/activity/receipt.ts`, `state/receipts.ts`,
`components/WriteReceipts.tsx`) move to searchable only on a `visible` answer
for that exact token, never on a job's state; `tests/test_receipt_browser.py`
lies to the UI in Chromium and fails a rule that trusts `visible` alone.
Lance writes from the background embedder commit in groups
(`search/vector_group_commit.py`: 2,048 rows or 250 ms), with backpressure at
50,000 rows behind an ANN index and none without one.

**Entities are a registry beside the mentions** (`graph/entity_registry.py`,
`services/entities.py`; MCP `get_entity`, `GET /entities`). A
`canonical_entity` node joins mention nodes by `refers_to`; both are in
`UNRANKED_EDGE_TYPES` / `UNSEARCHED_NODE_TYPES`, and the graph arm skips them
(`search/graph_search.py`: on `SqlGraph` they scored until it did). Extensions
seed canonical names (`entity_seeds`; GTM's companies). A card lists only
documents the caller may read, and an entity with none is 404
`UNKNOWN_ENTITY`, as an unknown one is. A source the registry has not linked
at its `REVISION` links every mention on its next commit, then only what
each commit changes (`owes_whole`, recorded in `sync_fingerprints` after the
graph is saved): prod's sources predated it, and an incremental pass left
their cards empty. A mention with no `refers_to` yet opens the entity of its
label. An answer carries `entities` (`services/answer_entities.py`, set in
`answer_extras.finish`, so HTTP, the stream and MCP alike): canonical
entities a cited document mentions whose spelling the answer's text uses, in
text order, read from those documents' mentions and never the canonical
label (which a withheld document may have spelled). The UI draws them as
chips under the answer that open the card in place.
`tests/fixtures/entity/pairs.json` is author-labelled;
`tests/test_entity_registry.py`.

**The ingest monitor says what each source is doing and how to fix what did
not read** (`services/ingest_monitor.py`; MCP `get_ingest_monitor`, `GET
/ingest/monitor`, Activity -> Ingest). Per source: lane (partition, owner),
the update mechanism beside the last day's sync times, links catching up,
and unreadable items with the fixes that apply. `target_for` reports the
configured connector schedule when known. A polling interval does not
guarantee freshness. The available fixes include
`retry_now` and `retry_tonight` (`recheck_documents` `when`, 02:00 UTC, web
only, starts nothing), `use_rendered` (`sources[].sync.fetch: rendered`, which
re-reads a script shell through `Extension.page_renderer`; GTM's renderer,
same host, public, robots honoured) and `upload_as_files`.
`tests/test_ingest_monitor.py`; `docs/how-to/index-partitions.md`.

**Site furniture is not an entity** (`graph/boilerplate.py`, `RULES_REVISION`).
"Your Privacy Choices", cookie banners and footer lines were the top entities
of a web source's guide. Per document and deterministic (so incremental still
equals full): a web page's entities are read from its content lines only, and
a furniture phrase is never an entity; source guides drop them too and key
their generation on the revision. A region adopts it with a `full` sync of
each web source. `tests/test_boilerplate_entities.py`.

**An answer's chrome is one line, one chip, one row** (`ui/src/chat/trustModel.ts`,
`AnswerChrome.tsx`). Above every answer a trust line (evidence "5 passages ·
4 sources", verified-by, disagreements, freshness; at most 4 chips on a
phone, a gap chip only when retrieval reported one); under the composer one
settings chip whose label is the settings in force (length · scope · web ·
model), a popover on a desktop and a sheet on a phone; below the answer one
action row (Watch, Save as report, Draw a diagram, Not answered) and "How
this was answered" folded. Text is never under 12px, targets 24px (44px on
touch). `ui/tests/answer-chrome.test.mjs`.

**Pages share one cache, and floating icons are the controls over content**
(`ui/src/api/cache.ts`, `polling.ts`, `ambientSignal.ts`; `ui/src/shell/Floating.tsx`,
`BottomSheet.tsx`). The cache is one person's in one knowledge base and a change
of either empties it, so nothing else resets queries. Every query's request is
aborted when nobody watches it, except the first load of the lists in
`FINISH_FIRST_LOAD`. Poll through `pollWhile` / `pollEvery`: they slow with the
answer's own time and with an idle person. The Graph page has no canvas view.
`shell/PageJump.tsx` is the one control for crossing a long page: it finds whatever
scrolls in `#main` by itself, so a page adds nothing (a chat marks its turns with
`data-jump`). A failed response is worded by `api/failure.ts`, never a bare status.

**Knowledge Builder is one modelling canvas** (`ui/src/builder/`; `model.ts` is
the pure half: picks per knowledge base where the nearest decision wins, turned
into the server's ordered rules and back). Workspace view, one view per knowledge
base, a file explorer with wildcard and vector search, and a folder walk on a
phone. A built one is edited in place at its revision (`GET /builder/models`) and
deleted (`services/builder_models.py`, which also refuses a name `KB_ID` would
hide). `fromExpression` returns null for what it cannot draw exactly; never
guess. Boards and tasks have no page any more, only their routes and MCP tools.
On unless `PHEASANT_FLUID_PILOT=0`; its tables are made at boot (`persistence/fluid_schema.py`) because a request
runs as a role that may not create one. `tests/test_builder_canvas_browser.py`,
`tests/test_builder_models.py`, `ui/tests/builder-model.test.mjs`.

**A running sync can be stopped from any process** (`sync/cancellation.py`,
`services/sync_control.py`, table `sync_runs`; MCP `cancel_sync`, `POST
/sources/{name}/cancel`). The run holds a heartbeated row per source, a cancel
is one `UPDATE … RETURNING` against a fresh one (so with nothing running it is
`SYNC_NOT_RUNNING`, never a request stored for the next sync), and the engine
reads it between items. A cancelled pass keeps everything it committed and
records nothing that claims completeness — no source fingerprint, no vanished
pruning, no `healthy` — so the next incremental finishes it and equals a full
sync. A connector keeps its checkpoint only if it can build one true of a
partial pass (`partial_checkpoint_from_items`; the web connector does, for the
pages it finished and never for ones it merely read ahead).

**Ending a sync is layered, because no one layer survives every failure**
(`sync/cancellation.py`, whose module docstring laid the layers out, is in
`git show 95cfd69c:src/pheasant/sync/cancellation.py`; `tests/test_sync_cancel_fault_tolerance.py`).
*Queued:* JetStream can count a message but neither list it nor take it back,
so every published sync is a `sync_requests` row (`sync/request_ledger.py`,
opened by `NatsQueue.publish`, closed by `ack`/`nack`), and every delivery is
admitted against it (`SyncEngine._admit_index_task`): a cancelled request is
acknowledged unread -- on the redelivery after an indexer died too -- and a
finished one whose ack was lost is not run twice. A claim also folds every
other request for the same task id still queued into its run
(`request_ledger.fold`), so seventeen refreshes of one GTM catalog are one
sync, not one and sixteen no-ops in line. The ledger is also how
`/queue` lists a NATS queue (`listing: "ledger"`). *Inside an item:* the run's
watch thread (the heartbeat's own connection, every second) sets a
`cancel_scope.StopSignal`; pacing slots, the worker pool's backoff, PDF page
ranges and PDFium's page loop wait on it, and no fallback re-reads what was
stopped. Whatever an item computed after the signal is never committed,
because the commit loop reads the same signal first -- the invariant, not the
item's own code, is what keeps a broad `except` from committing a stopped
item. *Stuck:* the supervisor of a single-source child (`writer.Session`,
`worker.run_sync`) holds a `supervision.CancelWatch` and ends the child
`cancel_grace_seconds` (60) after it first sees the request, unless the child
reported `cancelling`/`saving`; it finds the run by a token in the child's
environment, not a pid (a Windows venv's `python.exe` is a launcher), and
`record_forced_stop` expires the run's heartbeat but keeps its row, so the
next run's `predecessor_died` reconciles the node index and re-embeds chunks
committed without vectors (`supervision.heal_vectors`). A sync-all child is
never ended for one source's cancel.

**A sync's end can be waited for, and a partial one says so**
(`services/sync_wait.py`; MCP `wait_for_sync`, `GET /sources/{name}/wait`).
On a fleet a write only publishes a sync and its job reads `succeeded` at
once, so an agent composed over content not yet indexed. The wait is built
from state alone -- the queue, the `sync_runs` heartbeat, the source row --
bounded at 55 s a call, and answers `finished` / `running` / `queued` /
`not_started` against a caller's `since`. A sync that read some items and not
others is scored, not condemned (`sync/health.py`): `health.percent` is the
readable share (documents held over those plus the still-unreadable, rounded
down so a failure never shows 100%), and the status is `degraded` only at or
below 50% -- not a failed status either way, so its job still succeeds and
nothing retries it in a loop. The score is computed when read, from the last
event's full list of failures (path and URL) less every URL since removed and
every document archived, so dropping an item moves it before the next sync;
`list_sources`, `describe_source`, the overview and `wait_for_sync` all carry
it, and `describe_source` has `last_sync`, the latest `sync_events` row with
its unreadable items and their errors. **Each file has a state too**
(`sync/health.file_quality`, `services/quality.py`): `ok`, `warning` or
`error`, one flag per problem with a code and a reason -- `unreadable` (never
read; error), `stale` (served from an earlier read), `script_shell`,
`no_text`, `little_text` (under `LOW_TEXT_TOKENS`) -- read off the same
failures, the connector's checkpoint and the chunk rows, so it needs no
column and no model, and a dropped item leaves it at once.
`describe_document` carries `document.quality`, `describe_source` the counts,
MCP `list_quality_issues` / `GET /quality` the files to clean up, and the
taxonomy (`browse_source` / `GET /documents/tree`) each file's state and each
folder's health over everything beneath it, a never-read file shown in its
folder. The source listing summarizes a checkpoint's per-item collections to
their length (`summarized_checkpoint`): one validator per page was 6.9 MB of
an 8.9 MB `GET /sources` the UI polls every second during a sync. The
indexer repeats a successful sync child's stderr into its own log, which it
used to read only on failure. The MCP server's `instructions` and
`.agents/skills/pheasant-ingest/` tell every agent to wait.

**Agents share what they learn, and a person decides what is shared**
(`services/briefs.py`, `findings.py`, `job_spaces.py`, `changes.py`;
`api/work_routes.py`, `mcp_server/work_tools.py`, `/mcp/work`;
`docs/how-to/agents-share-knowledge.md`). A finding is a `memory_candidates`
row with rule `agent-finding-v1` and cited pages; confirming one writes an
ordinary record, and an org record with no evidence, or by an agent, starts
as one (`artifact_records.submit`; `write` stays direct for internal callers).
A finding is hidden from anyone who cannot open every page it cites.
`/mcp/work` lists nine tools under 16 KB (`tests/test_mcp_catalog_budget.py`);
an extension's `work` profile is answered there and never listed. Every tool
carries a read-only or change mark (`mcp_server/tool_marks.py`; a new one
without a mark stops the server). `change_events.settled` reads by
`(txid, seq)` below the snapshot's xmin, so a cursor never passes an unsaved
change. A text hit carries its document in `node_id`, not `artifact_id`,
unless access rules are enforced. `tests/test_agent_knowledge.py`.

**An agent prepares, and one person decides** (`services/prepared.py`,
`acting.py`, `draft_proposals.py`; `api/agent_work_routes.py`; the runner is
`extensions/always-on/`). An item is held for one person until they use exactly
what they read (`version` + `digest`, through `run_engine.approve`); a new kind
of action is an entry in `prepared.ACTIONS`, and its handler returns a save
rather than writing. `acting.as_person` binds the owner's identity as it is at
run time, and `AccessLost` pauses them. **Scheduled tasks**
(`schedule_rule.py`, `assistant/schedule_words.py`, `services/schedules.py`,
`schedule_runs.py`) are a rule read from words by patterns, by a model only
when those find none; code computes the dates and writes the sentence. A run
is one row per task and due time, offered to the same job queue. A post is a
prepared item asked for each time. `tests/test_always_on_agent.py`,
`tests/test_schedules.py`, `tests/test_schedule_rule.py`.

**Listen has one speech service** (`services/speech.py`, `speech_items.py`;
`speech/` holds the wire adapters and `script.py`, which turns Markdown into
sentences; `assistant.speech`; `ui/src/speech/`). A clip is one sentence, one
`speech_clips` row keyed by (kb, provider, model, voice, words): the first to
claim it pays and everyone else waits for it, and the maker's thread keeps it
even if the listener leaves. Characters are reserved against the person's day
(`spend_book`) and the price against the month (`spend_hold`). Items are read
through their own loaders, so a new `READERS` entry must refuse as the item's
page does. A later sentence is made inside `asked_as`, a copy of the caller's
context, because a streamed response runs after the request's bindings are gone.
Speech is the one destination a `listed` install does not refuse to start over
(`destinations.OPTIONAL`): Listen says why it is off instead.
`tests/test_speech.py` and `tests/test_speech_browser.py` run against
`tests/fake_speech.py`, never the real service.

**Every change is on one feed, and every use of a page is one row**
(`persistence/change_events.py`, `reliance.py`). Slack, Teams, `list_changes`
and MCP subscriptions read `change_events`; add a kind there rather than a
second reader, and record it in the change's own transaction.
`tests/test_reliance.py`.

**A document can be removed on purpose and stay removed**
(`services/archive.py`, `sync/archived.py`, table `archived_documents`). The
taxonomy view's Remove, `@remove`, MCP `archive_documents` and `POST
/documents/archive` take its rows, vectors and graph nodes out the way
`vanished.py` does, and every sync drops an archived path from the listing
before any executor sees it, so neither incremental nor full brings it back.
Reinstating deletes the row and runs an incremental sync, which reads the file
as new; because the checkpoint was built from the admitted listing too, a
connector that remembers "unchanged" (Drive, web validators) re-reads it. An
upload is `removed`, not `archived`: the indexer deletes its bytes from the
landing zone and drops the row, and reinstating it is refused. A name must
match one document (`AMBIGUOUS_DOCUMENT`). An api replica writes the row and
publishes a targeted `prune_documents` task; the indexer removes only the
affected rows and incident edges, without loading or enriching the corpus
(`ServiceContext.indexing` says which).

**Every read can be dated; the latest is the default** (`as_of`;
`persistence/time_travel.py`, `persistence/document_history.py`,
`services/history.py`, `services/web_history.py`, `sync/history_pass.py`;
`docs/how-to/time-travel.md`). `time_travel.bind(instant)` is a ContextVar;
while it is set `pg_driver` opens each transaction with
`search_path = pheasant_asof, public`, where views of the same names and
column layouts as `artifacts`, `chunks`, `chunks_fts`, `symbols` and
`artifact_terms` show the rows that covered that instant, so no reader knows
it is reading the past. **Anything that reads those tables in a dated request
is dated already; anything cached, resident or outside Postgres is not**, and
has to say what it does (`graph` is left out, vectors are kept only where the
passage still holds, the structure and corpus-shape caches key on the
instant). A view must keep its table's exact column order: `migrate` rebuilds
them after every boot's DDL. An edit copies the rows it replaces in the same
transaction; a full sync stages the source and `settle` drops what came back
unchanged. Only an edit and `vanished.py` keep a past; every deliberate
removal purges it, and the present ACL governs the past. A dated web question
goes to Exa alone (`snapshotAsOf`), and past pages from Exa are
`document_versions` rows with reason `exa_snapshot`.
`tests/test_document_history.py` compares random edit histories with an
oracle; `tests/test_time_travel_queries.py`, `tests/test_exa_snapshot.py`.

**A pasted target never replaces a different source**
(`registry/placement.py`). Quick add names a source after
what was pasted, so two things can derive one name: a web or API page *joins*
the collection named after its host, the same folder/checkout is re-added as
it stands, and anything else takes `name-2` (a repository with its own
checkout), decided before anything is fetched. `POST /sources` and MCP
`register_source` set a whole config and do replace; `edit_source_urls` /
`POST /sources/{name}/urls` change a collection's pages. A queued sync syncs a
source as registered now (`SourceRegistry.adopt`), and a publish digests the
registered config into the task id, so an indexer never syncs a stale copy.

**Connectors** resolve by `sources[].type` through entry points, so a
third-party plugin needs no dispatch code here. Two ship first-party: Google
Drive and **OneDrive/SharePoint** (Notion, Slack, Confluence and IMAP were
removed for the initial product, as were the `s3` and `obsidian_vault`
built-ins; `config/retired.py` keeps old configs loading).
`pheasant.testing.ConnectorConformance` is the public quality bar.
**OneDrive/SharePoint** (`type: sharepoint`, `connectors/sharepoint.py` over
`connectors/graph_client.py`; a `microsoft_365` connection,
`connections/microsoft.py`) is one source per site whose `urls` are any pasted
links (`connectors/sharepoint_urls.py` reads a link's shape without a request,
and names the source after the site so a second link joins it, like a web
collection's host): libraries and folders walked (shared folders from another
drive too), lists as one Markdown document per item with each attachment
beside it under `Lists/<list>/<id>-<title>/` and wiki-linked from it, modern
pages rendered from their canvas as HTML (a page snapshot, so the viewer shows
it). Attachments are SharePoint REST, a second audience: a sign-in's refresh
token redeemed for the host (`oauth.token_for_scopes`). A link that cannot be
read is an `_unreadable/` item and makes that pass not a complete listing, so
nothing is pruned; a 401 fails the source. `tests/test_sharepoint_connector.py`.

**A connector can read the index and ask for one more pass**
(`SourceConnector.region_searcher`, `follow_up`, `following_up`;
`SyncEngine.region_searcher`). The engine hands every connector the region's
text and vector search (one per engine, no graph arm, unobserved), and a
connector that sets `follow_up` during a pass gets exactly one incremental
pass more once it has committed, told so by `following_up`; the follow-up
never chains, and the result reports the first pass under
`details.follow_up`. GTM uses it to describe a company **from its indexed
pages** (`extensions/gtm/.../native_description.py`): each narrative field is
`services.assistant.answer` scoped by `path_prefix` to `<company>/pages`, with
ms-decision-1-1 (else ms-decision-1) judging, gpt-6-luna writing and gpt-6.1-terra as a capped
escalation (`target.enrichment`). Its first search is worded without the
company (`options.search_question`, a core answering option: the first
search's wording when there is no history rewrite), so one embedding per field
serves every company, kept in `gtm_query_vectors`.
A field answered thinly or rejected is asked once more with the research
planner (`native_description.RESEARCH_OPTIONS`: six planned queries,
follow-ups, 24 passages), and once a company's pages are indexed its NAICS
code is *answered from them* (`native_description.classify`, the judge
walking the NAICS tree a level at a time over the Census definitions,
`workflow.descend_naics`, 0.9 for the sector and 0.7 below it), so
Wikidata, Wikipedia and EDGAR are documents the answer weighs rather than
an override; GTM's answers share the api's answer slots through
`PHEASANT_GTM_ANSWER_SLOTS` (4). `tests/test_gtm_native_descriptions.py`, `tests/test_sync_idempotency.py`.
GTM's searches (name discovery, news, careers, filings, regulators, deep-mode
gaps) go through the region's web research search service
(`pheasant_gtm/web_search.py` over `pheasant.web.search`, SearXNG), gated by
the knowledge base's web research `mode` (`off` sends nothing and the run says
why); a result is only a lead, kept as a source when attributed, and a page
off the company's site is attributed only from a known or credible host
(`pheasant_gtm/credibility.py`: registries, operator pages and the site's own
`sameAs` profiles; government, education and established press), the credible
ones left out of a field's first ask (`native_description.secondary_pages`)
and read only by its research re-ask. Counted on
the run (`acquisition.web_search`) and in GTM's own counter, pheasant_gtm_web_searches_total;
There is no Brave fallback: no service connected means no search, said on the run.
`tests/test_gtm_web_search.py`.

**An extension can run beside the writer rather than inside it**
(`Extension.background`, started by `cli._serve_app` with a
`BackgroundContext` on every serving role; `indexes_locally` says whether
this process writes state). A catalog's research used to run in its sync's
`list_items`, and a fleet has one writer per knowledge base, so seventeen
companies crawled and described held every other source's commit for the
hour. With `PHEASANT_GTM_RESEARCH=service` the GTM extension's
`research_service.py` researches due companies under one
`__gtm_research__` lease (uuid owner), `catalog_workers()` at a time, and
publishes an incremental sync a few seconds after they finish; that sync
lists only what is ready (`research_service.handles`), so the indexer holds
the writer to commit. `full` and `repair` ask the service to research every
company (`catalog_store.request_all`) and re-index what is published. The
syncs it asks for give way to other sources (`_others_waiting`, the
scheduler's `content_busy` with every catalog excluded) for up to 15 minutes,
so a person's sync never waits behind a catalog's. The default is unchanged.
`tests/test_gtm_research_service.py`. A GTM host that answers 403 is read
*carefully* for the rest of its run (`workflow._after_read`: one page every
8-20 s with its linking page as Referer, the refused page once more after a
minute, the host left alone after two careful refusals; a short error page served with HTTP 200 is a 404, and a 403 when served as the home page or as what the home page was, `workflow._served_shell`), and robots.txt
`Crawl-delay` spaces every request; both are waits in the checkpointed run
(`host_not_before`), never sleeps inside `fetch`. A thin company is described
and labelled low confidence, and a NAICS sector below 0.55 is published
labelled `low` when an activity phrase matched (title-word overlap alone
publishes none). A host that refuses every read is identified through
Wikidata's official-website claim instead (`registries.identity_step`, with
`acquisition.registries`; `PHEASANT_GTM_REGISTRIES=on` turns that on for
every target), and a Wikidata item's English Wikipedia article is published
as an `external` page the descriptions read; its offerings (P1056), industry (P452) and official websites (P856) are statements in its reference document, and a listed site on another host of the company's domain is read (`workflow._listed_sites`). A busy registry (429, 5xx,
timeout) is asked again after a checkpointed wait, and at most two SPARQL
queries run per process (`registries._SPARQL_SLOTS`), because sixteen
parallel catalog companies lost their reference pages to refusals. The crosswalk keeps the item
named like the company among those sharing its site (`registries.chosen_items`:
microsoft.com is also Windows Mail's). A filer's industry is its EDGAR SIC
mapped to NAICS (`pheasant_gtm/sic.py`), else what Wikidata and the Wikipedia
lead say (`workflow.reference_classification`), ahead of the company's pages
(`tests/test_gtm_industry_codes.py`). An answer the judge accepted from evidence it called
insufficient is published labelled low confidence (`native_description._thin`); such an answer is stored
as degraded, so a re-ask for a new reading keys on `thin` as well as `accepted`. A page's revision is its
indexed text, not its HTML (`web_archive.admitted`), so a refresh re-indexes
only what changed; a source that owns no OKF output skips the per-document
OKF walk on the fleet writer (`okf-owned:` fingerprint, and with no node
carrying OKF frontmatter, `RowWorkingSet.source_carries`, no read of its
documents at all); and each enrichment
pass is a `pheasant.sync.enrich.*_seconds` measure on the sync's span. Each researching company records its stage, step, pages and web searches
(`catalog_activity.py`, tables `gtm_catalog_activity` / `gtm_catalog_passes`);
`get_gtm_catalog_activity` / `GET /gtm/catalogs/{name}/activity` read the pass
and the GTM page's panel shows it, and `stop_gtm_catalog_research` skips what
waits and ends what runs at its next step, checkpoint kept
(`tests/test_gtm_catalog_activity.py`). A catalog's next sync is held while its last one runs, so
another source's sync published meanwhile is claimed first.
`tests/test_gtm_crawl.py`.

### Where the graph lives

The graph is **rows** (`graph_nodes`, `graph_edges`; `storage.graph_format`
accepts only `rows`). In 1.x it was one zstd node-link file that every commit
re-serialized whole and every process answering a graph query held resident. Measured with
`python -m pheasant.graph.capacity` at 100k files (630k nodes / 630k edges):

| | file | rows |
|---|---|---|
| commit after a one-file change | 6.15 s, growing with the graph | **1.1 ms, flat** |
| load before a replica can serve | 4.9 s | none |
| resident bytes to answer a query | 1.65 GB | none |
| 3-hop bounded walk | in-RAM | 0.12 ms |
| stored bytes | 17.9 MB | 1,033 MB |

The commit number is the point, and not because six seconds is slow: it was
**O(total graph)** for an O(one file) change, on the sole commit authority,
under the sync mutex — so corpus size, not write rate, was what saturated the
commit stream, and the only documented way past it was to shard. The trade is
disk, roughly 55×, stated as `capacity.GRAPH_ROW_BYTES_PER_NODE` (measured
1,637 at 20k files and 1,639 at 100k) and reported by `pheasant scan`.

- **Two objects, two jobs.** `SimpleMultiDiGraph` is the *indexer's working
  set* — the builder mutates it, the whole-graph enrichment passes walk it, and
  it belongs in RAM because that is what those passes need.
  `graph/sql.SqlGraph` is the *serving read surface*, and it holds nothing.
  `SyncEngine.serving_graph()` picks: a process that builds the graph serves
  its own copy, a process that only serves gets the store. So the residency
  the `graph` role exists to stop every replica paying is now paid by whoever
  writes, and by nobody else — which also makes that role optional rather than
  the only way out.
- **The delta, not the graph.** `SimpleMultiDiGraph` tracks dirty and removed
  nodes and endpoint *pairs* (a pair, because parallel edges have no identity
  of their own — `add_edge` keys them by arrival). `graph_delta()` reads and
  `clear_graph_delta()` forgets, deliberately split where `take_index_delta`
  claims on read: the search index is a cache and a lost flush costs a
  rebuild, while a lost graph delta is a node that reaches no disk and that
  nothing believes is dirty any more.
- **The generation id survives the move.** Still content-addressed, still
  clock-free, still identical on two replicas holding the same rows. Every row
  carries its own digest and the published id folds them with **XOR**, which
  is its own inverse — so a commit folds each changed row's old digest out and
  its new one in, in O(changed). `recompute_folds` re-derives both with a full
  scan, because an incrementally maintained aggregate nothing checks is one
  that drifts.
- **A serving replica cannot be stale.** Staleness is a property of *copies*.
  A row-backed api replica reads the rows the indexer committed, so `/ready`
  publishes `loaded == published` by construction and the refresher finds
  nothing to do.
- **Snapshots stay files.** History is read whole or not at all and is
  interval-gated rather than per-commit. A row-backed fleet writer requests
  history on a separate publisher (`sync/history_publisher.py`), streamed from
  one read-only transaction (`persistence/snapshot_stream.py`; repeatable-read
  on PostgreSQL). It cannot block task completion or publish a partial file.
  Interval zero writes history inline.
- **What did not change.** Artifacts and chunks were already rows and are
  untouched; they are the model this followed. Vectors stay in LanceDB, which
  is columnar and append-incremental and never had the whole-file-rewrite
  problem — they remain outside the graph's transaction, so repair is still
  what reconciles them. What *did* improve for free: the graph and the chunks
  it describes now commit in **one transaction** instead of a database write
  followed by a separate file rename.
- **Migration.** A 1.x region imports its existing file once at boot and
  parks it as `*.migrated` (rule 2). `GraphStore` without a state store reads
  and writes snapshot files only.
- **The indexer still holds one, and that is now the only place residency is
  required.** The builder mutates it and the enrichment passes walk it. Those
  passes were written when "walk the whole graph" was free — because the whole
  graph was already a dict in front of them — and three of them were doing it
  for data they never read. Measured at 100k files and fixed:
  `add_cross_source_edges` copied `dict(attrs)` for **every** node to hand the
  resolver a list it immediately narrowed to 15% (2.95s and +160MB → 319ms and
  +24MB); `_bridge_inputs` built `{node_id: type}` for every node to answer one
  question about a handful of edge targets; and `remove_source_content` /
  `remove_artifact_nodes` called `nodes(data=True)`, materializing the whole
  graph before the filter looked at the first entry (1.16s, an order of
  magnitude more than the removal it was preparing for).
  `tests/test_graph_working_set.py` bounds what each pass may touch.
- **What is left, and what it would cost.** `remove_nodes_from` is still
  O(total edges) — an edge goes when *either* endpoint does and only the
  outgoing half is indexed. Two fixes were measured and neither ships: taking
  the outgoing half off `_out` came out at 122.5ms against 126.0ms, inside the
  noise, because the scan is what costs rather than the test inside it; and an
  in-adjacency index removes the scan properly for ~215 bytes per node, 15% of
  the working set, to save ~120ms on a call that fires once per full sync and
  on a memory-maintenance beat. The shape is O(total) and the constant is
  small, so the answer is to stop holding the graph rather than to index it
  further — see the next bullet for what that needs.
- **Measured against the pre-35.10 baseline, end to end.** An 8,000-file
  corpus (24,443 nodes / 72,441 edges), same corpus both sides, `834452b`
  against now:

  | | baseline | now | |
  |---|---|---|---|
  | graph publish per commit | 0.82 s | **0.0007 s** | 1,231× |
  | incremental sync, 1 file changed | 4.36 s | **3.32 s** | 1.3× |
  | RSS for a replica that answers | 142 MB | **29 MB** | 4.9× |
  | text search p50 | 49.6 ms | 47.4 ms | — |
  | graph arm p50 | 34.7 ms | 55.9 ms | 1.6× *slower* |
  | 3-hop walk, ordinary node | 0.24 ms | 1.7 ms | 7× *slower* |
  | 3-hop walk, hub (8,040 edges) | 12.6 ms | 46 ms | 3.7× *slower* |
  | full index | 25.9 s | 27.7 s | 1.1× *slower* |
  | `/state` on disk | 115 MB | 177 MB | 1.5× *larger* |

  It is **not uniformly faster**, and the shape of the trade is the point: the
  axes it was built for — commit cost and residency — moved by three orders of
  magnitude and five times; graph *read* latency got worse, because reading a
  graph you do not hold means reconstructing what you read. Text search and
  the unchanged re-sync are untouched, which is the check that nothing leaked
  sideways.
- **And measured again on the fleet's own shape: Postgres, five sources.**
  The table above is one 1.x SQLite region with one source. The fleet is
  PostgreSQL with several repositories in one region, so that was run too — five repositories
  of 1,600 files each (40,122 nodes / 112,111 edges / 88,000 cross-repo
  reference edges), same corpus and same Postgres both sides:

  | | baseline | now | |
  |---|---|---|---|
  | graph publish per commit | 1.32 s | **0.005 s** | 270× |
  | incremental sync, 1 file changed | 5.02 s | **3.55 s** | 1.4× |
  | boot before a replica can answer | 1.08 s | **0.07 s** | 17× |
  | RSS for a replica that answers | 131 MB | **~0** | — |
  | hybrid p95 | 173.3 ms | **77.0 ms** | 2.3× |
  | hybrid throughput, 4 threads | 18.6 qps | **20.8 qps** | 1.12× |
  | hybrid p50 | 60.4 ms | 61.5 ms | — |
  | text search p50 | 46.4 ms | 47.5 ms | — |
  | cross-source resolution | 2.75 s | 2.75 s | — |
  | graph arm p50 | 45.7 ms | 59.9 ms | 1.31× *slower* |
  | 3-hop walk off a 1,620-edge hub | 2.3 ms | 7.6 ms | 3.3× *slower* |
  | bounded slice | 4.8 ms | 9.8 ms | 2.0× *slower* |
  | five full indexes | 65.4 s | 69.7 s | 1.07× *slower* |
  | stored bytes (db + `/state`) | 141 MB | 240 MB | 1.7× *larger* |

  Same shape as the SQLite run, which is the point of running it: nothing
  about the trade was a SQLite artifact. Two things only the fleet shape shows.
  **Cross-source resolution did not get more expensive** — 88,000 reference
  edges across five repositories resolve in the same 2.75s, so narrowing that
  pass to `external_reference` + artifacts held up on a corpus where it has
  real work. And the **p50/p95 split reverses**: the median hybrid query is a
  wash and the tail is 2.3× better, because the baseline's tail *is* the graph
  it is holding. A serving replica wants that direction.

  The first version of this table was much worse — graph arm 82ms, walk 14.2ms,
  slice 17.1ms, and throughput at 0.64× of baseline across four threads. Four
  changes closed it, and the shape of all four is the same: **work that was
  free while the graph was a dict in front of you, and is not free behind a
  store.** One statement instead of seven for the arm's candidates; a
  materializing decoder for readers that want every attribute; one token pass
  per field instead of two generator expressions; and the walk's budget
  reaching the fetch. None of them changes an answer.
- **Threads scale now, and replicas are still the axis.** Hybrid search across
  1, 4 and 8 *threads* in one process: baseline 13.3 → 18.6 → 17.7 qps, now
  **15.3 → 20.8 → 19.4** — ahead at every count, where before these changes it
  was 12.0 → 11.6 → 10.2 and behind at every count. It scales because most of
  what the arm now does is wait on one statement rather than run Python under
  the GIL. As independent *processes* on a 4-core box both trees stop where
  the cores do: baseline 13.3 → 26.0 → 36.0 → 36.4 at 1/2/4/8, now 13.1 →
  25.6 → 32.1 → 32.0 — parity at one and two, ~11% behind at four (it was
  ~31%), with a better p95 throughout. Which is the fleet reading: **the same
  throughput per core, and no graph residency per replica.** Four file-backed
  replicas hold four copies of the graph — 524 MB here, 6.6 GB at 100k files —
  to serve 36 qps; four row-backed ones hold none to serve 32.
- **The fleet writer no longer needs the resident corpus.** Its supervised
  interpreter uses `graph/working_set.py`: lazy node and pair reads, a tracked
  delta, and clean-cache release between tasks. `graph/reference_catalog.py`
  retains compact path/spec metadata and resolves only affected referrers
  against the full path set; adding a late target still repairs earlier links.
  `graph/row_enrichment.py` reads memory bridge inputs from rows. An external
  generation invalidates these caches; a failed result discards the child.
  A one-process engine (`--role all`) keeps the resident path. Batching still
  matters: the measured PostgreSQL point-read cost was 456µs versus 46.5µs
  batched, so resolved pairs are fetched together.

### Retrieval

Three arms — text (BM25 from pg_textsearch, or `tsvector`), vector (LanceDB),
and graph — fused by **reciprocal rank fusion**, because the arms score on
incomparable scales and raw-score merging silently degraded to text-only.

**The lexical arm is BM25 from the pg_textsearch extension**
(`storage.lexical_index`, default `pg_textsearch`; Postgres 17+ with the
extension preloaded, which is why every shipped Postgres and every CI job runs
`deploy/postgres`: the official PostgreSQL 17 image plus pg_textsearch and
nothing else). One expression index over a per-chunk
document in which each column is repeated by its weight, which is 1.x FTS5's
weighting (weight as term frequency, then saturation), and one Block-Max WAND
top-k scan per search: 3.6 ms against `tsvector`'s 75.5 ms at 20k chunks, 4.7
against 330.7 at 102k. The weights live
in the index, so column weights must be integers and a bundle that
moves one is served by `tsvector` until the config matches. The scan runs in a
subquery over `chunks_fts` alone (the source filter inside it) and every
filter needing a join is applied outside, widened while too few rows pass and
handed to an unfenced statement past 8,192; a join beside `ORDER BY <@>` let
the planner drop the index (see the traps). `pheasant_retrieval_lexical_total
{index,path}` says which mechanism answered each search. The index is built
(or dropped, under `tsvector`) at boot, and costs ~1.3-1.5x on chunk writes. A
server without the extension is a startup refusal; `tsvector` is the stock-
Postgres way out. `docs/configuration.md`,
`persistence/lexical_index.py`, `search/pg_textsearch.py`.

Ranking carries deliberate structure: `chunks_fts.title` holds the file's
**basename** with BM25 column weights `8/3/2/1`, and structural priors divide
by path depth and by tests/samples membership. Query expansion drops framing
stopwords. Criteria (`source_name`, `source_names`, `exclude_sources`,
`node_types`, `min_score`, `section`, `path_prefix`, `exclude_documents`,
`principal`) are available identically on MCP and HTTP. `source_names` is the
UI rail's multi-select: one name is folded into `source_name`
(`search.criteria.scoped_sources`, so it still filters inside the index), two
or more a post-filter with the shared over-fetch that the answering retriever
also re-applies to graph neighbours and cached hits. `exclude_documents` names documents to
leave out (a file name, path, `source/path` or id), resolved once per request
under the inventory ACL by `services/scope.py` into an `Exclusion` of artifact
ids (`NOT IN` in the text arm's SQL; a hit's own node or its `artifact_id`
elsewhere) and (source, path) pairs (the other arms); a name matching nothing is refused over the API and a note in a
question. `path_prefix` (one file, or everything under one folder) is
the taxonomy view's "search only here": like `section` it is pushed into the
text arm's SQL and applied to vector and graph hits with the shared over-fetch,
spelled `substr(...) = ?` (case-sensitive, as a path is); the answering retriever holds it for every search and evidence read.

**The vector arm has two opt-in speed paths**, both measured on the
pheasant-kb stack (60k x 1536-d, the api tier's one core, where LanceDB's
exact scan was the floor of every hybrid search at ~280 ms).
`search.vector_store.resident` holds the table as one unit-norm matrix and
answers by a matrix-vector product: the *same* top-k, the vector arm 61 ms
instead of ~290, at 4 bytes x dimensions per vector in every serving process
(`search/vector_resident.py`, capped by `resident_max_mb`).
`search.vector_store.ann_index` is an HNSW or PQ index the writer reconciles
at the end of a sync and `none` bypasses at once (`search/vector_ann.py`); it
trades recall, so `python -m pheasant.search.vector_ann_benchmark` measures a
region's own first. The disk query is always projected, so hits no longer
carry their vectors into Python.

**A page access control cut short is fetched again, further**
(`search/widening.py`, up to 4,000 candidates and three rounds, text and vector
arms). The ACL is applied after the fetch, so a person who may open 10% of a
company's documents got 29% of their true top ten and at 1% got 4%; both are
full now (`docs/scale-report.md`). The vector arm checks access on ids before
it reads any text. Fullness is judged at half the reach, because vectors left
by deleted documents hydrate to nothing. `tests/test_narrow_access_search.py`.

**One over-fetch.** When a post-filter will drop rows the arms fetch further,
so `max_results` keeps meaning "give me this many" — and that is
`ranking.filter_overfetch`, computed in `RankingParameters.overfetch` and
nowhere else. It governs the ACL, section, memory *and* criteria filters; each
surface used to carry its own `× 4` for the last of those, so the tunable
parameter half-governed the stage the glossary attributed it to.
`tests/test_ranking_parameters.py` fails if a second multiplier appears.

**Raw retrieval carries its graph** (`expand`, off by default). `search_context`
/ `POST /search` are retrieval with no model in the path; `ask_knowledge_base`
is the opinionated answerer on top. A harness doing its own evaluation wants
the first plus structure, so `expand` walks each hit's `node_id` with the one
`graph.traversal.neighbors` walk (`traversal.expand`, once per distinct seed,
≤25 seeds, ≤3 hops, ≤50 neighbours) and attaches a compact `graph` block.
It runs after truncation and lineage, so hits and `query_id` are unchanged;
a batch expands its merged results once. Under ACL enforcement
`services.graph.neighbor_filter` applies the hits' rule to neighbours
(chunk nodes carry text) and drops anything reached *through* a withheld
node, since `via` would name it. That rule is `security.acl.acl_subject`: a
chunk, heading or symbol definition is judged by the file that owns it, and a
shared entity or reference -- whose `artifact_id` is only its last writer --
is withheld. `include_graph_neighbors` was
accepted and never read; it stays inert (turning it on would change every
caller passing its `True` default) and `expand` is the switch. The standalone
walk tools (`get_graph_neighbors`, `get_graph_slice`, `/graph/*`) still apply
no ACL — the canvas depends on directory nodes a node-level rule would hide.

Concept extraction was **retired**: it was 87% of nodes and 98.6% of edges and
failed every test set for it. `graph.enrichment._add_concept` is a no-op; the
measurements were in its docstring (`git show 95cfd69c:src/pheasant/graph/enrichment.py`).

### Artifact records (memory, before 2.0)

Memory records are **source content** — one frontmatter Markdown file per
record, indexed by the ordinary pipeline. Recall *is* search. On top of that:

- **Validity** — a correction supersedes rather than overwrites, and validity
  is filtered at query time. `as_of` deliberately brings the old record back.
- **Policy** — one `MemoryPolicy` (`mode`, `scopes`, `subject`, `current_only`,
  `as_of`, `max_results`, `include_rules`) spelled identically on MCP and HTTP,
  with `sql_predicate` and `admits` as two encodings of one rule.
- **Steering** — `alias`, `preference` and `exclusion` records change ranking
  for queries that return no memory at all. Steering records are excluded from
  result lists by default: an agent asking for code should not get a line of
  rule syntax dressed as retrieved knowledge.
- **Isolation** — `normalize_acl` keys on scope: `org` is shared, `user` and
  `session` are readable only by their writer.
- **Graph** — records get `memory_record` nodes, `supersedes` edges, and
  `about` edges via a precedence ladder (reference → symbol → heading →
  entity), capped at three targets.
- **Observation** (`observability.interactions`, off) — every API/MCP call
  becomes a **row with a retention policy**: never a file, never chunked,
  never indexed, never returned by a search. A UI session's chat does not
  become knowledge because it was observed. The only path from here into
  memory is a candidate that something *admits*, and admission goes through
  `MemoryStore.append` like every other write, so invariant 1 never bends.
  Dimensioned by identity / session / modality (`ui|mcp|a2a|cli`) / criteria.
  Trace and timestamp are guaranteed, not best-effort: `NOT NULL` in the
  schema, rejected-and-counted before the insert if absent, `duration_ms`
  always set and taken from a **monotonic** clock while `started_at` is wall
  clock. The trace is ambient for the call and injected into every hop
  pheasant makes of its own — the graph-query call, remote preparation, and
  the index task's payload (attached *after* the id digest, or the content-
  addressed dedup that makes two replicas enqueue one task would break).
  `docs/observation-and-formation.md`.
- **Reviewing proposals** is `services/proposals.py` for HTTP, MCP, a gap's
  `accept_alias` and the web app (Artifacts → Proposed records). Accepting
  claims the row, then writes through `artifact_records.write`, so an api
  replica hands the file to the indexer and a failed write leaves it waiting.
  They belong to the configured knowledge base; another one lists none.
  `tests/test_proposals.py`.
- **Formation** (`artifacts.learning.formation`, off) — deterministic rules read the
  observation plane and produce memory. `session-digest-v1` is the first:
  one record per `(session, principal)`, refined by **superseding itself**,
  so `current_only` returns exactly one and `as_of` reads the session's
  history. Written automatically rather than proposed, and only because of
  scope: `session` scope + `written_by` means only its own writer can read
  it and it decays with `session_ttl_days` — it never becomes shared
  knowledge, which still takes an explicit promotion. Two guards keep a
  repeat pass free: a text short-circuit (cheap) and the store's own id
  dedup (sound, because `supersedes` is deliberately absent from the id
  digest). Three further rules **propose** rather than write:
  `alias-cooccurrence-v1` (a query word absent from everything it retrieved,
  guarded against inflections — `coordination -> check` was a real false
  positive), `path-affinity-v1` (prefix cut at a directory boundary) and
  `retrieval-gap-v1` (a gap is *no results*, never a score threshold: fused
  RRF scores have no absolute scale). A candidate crosses into memory only
  through `MemoryStore.append`; a rejection is permanent, because
  re-suggesting what someone declined makes a review queue worth ignoring.

### AI history

`extensions/capture/.../ai_history/`: a person's conversations with coding
agents and chat products as rows in their private knowledge base
(`docs/how-to/ai-history.md`). `views.py` is the one reader behind HTTP, MCP and
the owner's A2A address (`tests/test_ai_history_surfaces.py` compares 50
requests); `edits.py` changes names and grouping and never a turn, passage or
vector. A product is one reader under `readers/` plus one test file. The core
knows none of it: it gives an extension `SearchFilter`, `passage_labels`,
`ChatCommand.private`/`redirect` and `owner_agent`, and keeps a private
question's text out of the ledger (`services/private_text.py`).
`assistant/attribution.py` rewrites a sentence only an assistant's line
supports. Forgetting must reach every copy: a new place that stores a line's
text owes `forget.py` an entry. Never test with real transcripts: `agents.py`
and `disk.py` read the real home folder unless the test redirects it.

### Evaluation

`evaluation.*`, off by default and read-only when on. A **third plane**:
observations are evidence, records are memory, and *measurements are neither* —
nothing the `evaluation_*` tables hold is a file, is chunked, is indexed, or is
returned by a search. A region must not answer a question with its own report.

- **Typed proof, or none.** Served/considered/included are **unknown**, weight
  zero; only a caller can say `cited`/`selected`/`explicit_accept`/
  `explicit_reject`/`downstream_*`/`deterministic_validation_*`. `not_selected`
  is unknown too — the reader may have found the answer at rank one, and
  treating silence as a negative manufactures negatives at exactly the rate the
  region serves results. Weight is a product of four **reported** multipliers.
  Positive and negative sums never cancel: `P`, `N`, `Net` and a conflict rate
  are all published.
- **Snapshot manifests** digest every input that can change retrieval (content,
  sources, graph, lexical/vector index, encoding, chunking, fusion, arm limits,
  memory, steering, ACL, evaluation policy). Computed identically on any
  replica, so two pods agree on a snapshot id without coordinating. **No clock
  in either id**: a snapshot addresses state and a run addresses
  `(state, config, mode, described instant)`, so two runs over an unchanged
  region are one run and one trend point. The clock-seeded version made runs a
  second apart two rows and runs *within* a second collapse into one.
- **Six cohorts.** anchor (frozen, the trend line), rolling, **learned**
  (queries that created the memory — *recall of learned experience*, never
  reported as generalization), **temporal holdout** (later, independent
  queries), control (no steering rule can fire), synthetic invariants.
  `generalization_gap = learned − holdout` is the memorization detector.
- **Paired ablations** `B0`–`B6`. `B0` (corpus-only) is not removable: every
  attribution number is a difference against it. `B2`–`B4` hold memory
  *content* off so a retrieved record cannot be counted as a rule's doing.
- **Every metric carries its denominator, formula, substituted calculation,
  operands, proof ids, exclusions and one limitation** — `MetricResult.validate()`
  withholds one that cannot. A missing input yields `insufficient_evidence`
  with `value: None`, never `0.0`.
- **Gates are not metrics.** ACL leak, stale-current leak, `as_of` correctness,
  abstention, known-positive exclusion, control regression and negative-exposure
  increase are evaluated *before* aggregation so a good score cannot offset them.
- **Candidates are shadowed.** A proposed steering rule is passed into the
  search call for the length of one query via `extra_steering_records` — the
  real `parse_rule`/`admits` path, nothing written. A proposed *fact* is
  `not_shadow_replayable` (its text is in no index; scoring it would measure
  string similarity). Promotion needs every gate, independent queries, and a
  holdout result: `allow_originating_query_only_promotion` is off, which is
  what keeps the self-rewarding loop closed.
- **Fleet-safe.** A run claims the `__evaluation__` lease in `source_leases`
  (N replicas → one run), **never** takes `sync_lock`, and the replay searcher
  is built with `usage_tracking=False` so evaluation cannot inflate the salience
  of the records it measures. Auto-trigger fires only where the scheduler runs.
- **Progress is a row, not a process.** `phase`, unit counters and a heartbeat
  live on `evaluation_runs`, so the UI, the CLI (`pheasant eval status
  [--watch]`), HTTP (`/evaluation/status`) and MCP (`get_evaluation_status`)
  all watch a batch none of them started — across a restart. A run whose
  heartbeat expires is reclaimed as **`interrupted`** (at API boot and on the
  beat), never left spinning.
- **A batch resumes rather than restarting.** Each (cohort, variant) replay is
  checkpointed to `evaluation_replays` as it finishes; the content-addressed
  run id makes a re-run load them and replay only what is missing. Checkpoints
  clear only *after* the report commits, and a resumed run computes numbers
  identical to an uninterrupted one — asserted by killing one of two identical
  regions mid-batch and diffing health vectors.
- **Sized, not guessed.** `capacity.project_evaluation` is the one home for
  evaluation coefficients; `pheasant scan` prints run time, steady-state and
  *peak* volume separately (the peak is checkpoints in flight, the number that
  decides whether a PVC fills mid-run). `python -m pheasant.evaluation.benchmark`
  measures a real batch against the model and CI publishes the comparison —
  the first two coefficients shipped were out by 2x and 3x, found exactly that
  way. `docs/knowledge-effectiveness.md`.

### Tuning

`tuning.*`, off by default and read-only when on. Where evaluation says *how
well* retrieval is doing, this says **which step is failing** — and after the
merge a lexical miss, a filtered-out document, a fusion demotion and a
truncation all look identical, because they all produce an absent result. Six
causes, one symptom.

- **A stage model, attributed to the first stage that lost the document.**
  `search_context(explain=True)` reports each arm's candidates, what each
  filter removed, and the fused order before truncation; `tuning.stages`
  attributes every miss. Not to *every* stage that could be blamed — a
  document the lexical arm never saw is not also a fusion failure, and counting
  it as both makes the totals exceed the misses and every stage look guilty.
  Arms are reconciled first: a target the vector arm missed and the text arm
  returned is not a failure at all.
- **Three refusals.** Absence from the corpus is never *inferred* from "no arm
  returned it" — that needs a lookup, and without one it reports
  `candidates_missing`. A query with no known positive is excluded from the
  denominator rather than counted as served. And no stage is ever blamed on a
  score threshold: fused RRF scores have no absolute scale.
- **It declines.** When the misses are in stages no parameter reaches, the
  batch proposes nothing and says why. That is the most valuable thing it
  produces; searching anyway and shipping the highest number is the failure
  mode the design exists to prevent.
- **Most trials cost no retrieval.** The fusion family acts *after* the arms
  produce candidates, so it is recomputed from cached candidate lists — a
  thousand points for one replay. That is a re-implementation of the merge, so
  `verify_equivalence` re-fuses at the parameters that actually ran and
  compares id for id before any cheap trial is trusted, and a degraded capture
  falls back to a real search rather than approximating.
- **Nothing is promoted by its own evidence.** A winner selected on one cohort
  must confirm on a holdout it never saw, with a control that must not regress.
  Gates sit outside the score, and an empty gate list is a failure — `all([])`
  is `True`, which the evaluation plane learned the expensive way.
- **The objective is configured, not assumed.** `tuning.objective` picks
  between reciprocal rank, recall@5/10, hit rate, a balanced composite, or
  custom weights, and every one publishes what it *trades away*: a region
  whose agents read one result and one whose agents read a page want opposite
  things, and a plane that silently assumed the first would make the second
  worse while reporting an improvement. A composite scores `None` rather than
  zero when a component is missing — a point that could not be measured is not
  one that measured badly.
- **Every measure carries its own explanation** (`tuning.glossary`): what it
  means with its denominator, what to do if it moves, and — the field that
  prevents the wrong action — the misreading it invites. Served over HTTP and
  MCP and rendered inline in the UI, because documentation a reader has to go
  and find arrives after the mistake. `tests/test_tuning_objective.py` fails
  when a stage, gate or parameter the plane emits has no entry.
- **The demo and CI benchmark on SciFact**, not on a fixture. One of the BEIR
  tasks; `scripts/fetch_benchmark_corpus.py` materializes 395 abstracts (a
  quarter as real PDFs) with 66 **expert relevance judgements**, fetched at
  benchmark time and never vendored. The point is the judgements: a fixture
  whose known-positives were written by the seeding script produces evaluation
  and tuning numbers that measure the seeding script. The subset rule is in the
  manifest so it cannot be quietly tuned until the charts look good.
- **Each mechanism is measured on its own.** The diagnosis ablates the arms —
  text, vector, graph alone against the merge — by re-fusing captured
  candidates with the others weighted to zero, so it costs no retrieval.
  "Hybrid is better" is an assumption most regions never test and is
  frequently false; when an arm alone beats the merge the report says so in
  words. Reported, never acted on.
- **Base, overlay, lineage.** The base is `search.ranking` in the mounted
  config (compose-settable, version-controlled); the overlay is one row; the
  active point is base + overlay, and all three are reported separately
  because "what would a rollback give me" is asked when nobody can go and look
  it up. `lineage` records what each promotion replaced, and rollback targets
  the base (default) or a named earlier bundle.
- **Fleet-scoped, and applying is a separate act.** A bundle is one row in
  `/state` and every replica resolves it on a 30s TTL. There is no per-request
  and no per-principal override, and nowhere in the schema for one. Producing a
  bundle changes nothing; `pheasant tune apply` changes what the fleet serves,
  and rollback restores what the bundle recorded that it replaced.
- **It yields.** One executor slot, the `__tuning__` lease, never `sync_lock`,
  and it stands down *between units* while the index queue has work — indexing
  is somebody waiting, and this is a measurement. Standing down is resumable,
  not a failure.
- **Hot/cold.** `/state` holds experiments, trial scores, decisions and
  bundles; per-query per-trial rankings go to `/exports/tuning` as zstd JSONL,
  because they are derivable and an operational database is not where 80,000
  ranked lists belong. MLflow is an optional mirror of `/state`, never
  load-bearing, defaulting to a local file store.
  `docs/retrieval-tuning.md`.

### Readiness

`readiness.*`, off by default. Where evaluation says *how well* retrieval is
doing and tuning says *which step is failing*, this says whether an outside
harness may trust either answer — whether every submitted write reconciles,
whether a result names the exact place it came from, whether an isolation
boundary holds, and whether the region will say so in a form a machine can read
**before** an experiment starts rather than after it has produced numbers
nobody can defend. `decision.py` predicted a third plane in its module
docstring (`git show 95cfd69c:src/pheasant/decision.py`); this is it, and it uses `GateSet` rather than shipping a fourth copy of the `all([])`
guard.

- **The contract is derived, not written down.** Every capability names live
  symbols, MCP tools and probes, and `capability_status` resolves them; a row
  naming something absent reports `unsupported` with the reason.
  `tests/test_readiness_contract.py` fails when a name goes stale. Three wrong
  symbol names shipped in the first version and were caught by *running* a
  check — a hand-maintained list says what somebody believed when they last
  edited it.
- **`supported` and `proven` are different claims.** The implementation
  existing has never been evidence that it works in the deployment about to be
  measured. A capability is `proven` only once a probe demonstrated it here,
  against this corpus; with no probe run at all it is `declared_untested`.
- **`unsupported` is a first-class answer**, and two rows use it. Corpus-level
  `as_of`, because this region holds one version of its corpus. And
  claim-to-claim evidence stance, because evidence is typed at the record and
  proof levels and there is no stance edge in the graph — inventing one on a
  rule-based footing is how concept extraction was already retired. A harness
  needs to tell "this region cannot" from "this region did not mention it".
- **A sealed snapshot's guarantee is a refusal, not time travel.** A search
  pinned to a snapshot is answered from that state or it is not answered:
  `require_current` re-derives the manifest and raises `SNAPSHOT_DRIFTED`
  naming the sections that moved. Weaker than "ingestion cannot change a sealed
  snapshot's results", and sufficient for what a scored experiment needs — that
  two runs claiming one snapshot cannot silently have seen different corpora.
  Said in the module rather than smoothed over: a reader who assumes time
  travel will ingest during a run and call the result reproducible.
- **A receipt answers what `artifacts` cannot.** A row's absence is the same
  answer for "never submitted", "rejected" and "lost". One receipt per item
  keyed by the caller's idempotency key, with `accepted` and `indexed` as
  separate dispositions because they are separate facts; `reconcile` reports
  `silent_loss` as receipts claiming an artifact the region does not hold,
  never as a difference between two totals — two totals can agree while one
  item was lost and another double-written.
- **Contamination is refused at every door.** `readiness.corpus_denylist` is
  enforcement, not detection: a check that benchmark artifacts are absent can
  only run once they have been indexed, and by then they have been retrievable.
  The rule is `security/corpus_policy.py` (layer 1, because `sync/` cannot
  import `services/`) and both write paths call it — the submission path
  raises `CORPUS_DENYLISTED`, the sync path refuses the item *before reading
  it* and counts it in the report. Empty by default, one truth test per item.
  The gate goes further and scans `artifacts`, because enforcement stops new
  arrivals and says nothing about what was indexed before the denylist existed.
- **A skipped probe is not a pass, and neither is a partly-skipped gate set.**
  A verdict is tri-state: `True` only when every gate in the set was evaluated
  *and* passed. The demo region caught the first version reporting memory as
  PASS with three of four gates unevaluated — the `all([])` shape one level up,
  where the empty set is not the gate list but the part nobody could run.
- **A check writes, and only to a scratch source it owns.** It submits
  documents to `__readiness__probe`, indexes them, seals snapshots and runs
  searches; it never touches a configured source, never takes `sync_lock` and
  never writes memory. `POST /readiness/check` is gated on `readiness.enabled`
  for that reason; the *contract* is not, because a 404 there is
  indistinguishable from an old build that has none.
  `docs/stress-test-readiness.md`.

**Live sources are a fourth arm, asked at question time** (`federation/`,
`services/live_sources.py`, `config/live_sources.py`, tables `live_calls`,
`live_kept_items`; `/live-sources*`, MCP `live_sources` (one tool, an `action`), the
Sources page's Live sources and the chat's **use live sources**). A source of
type `live` is an MCP server or a `{query}` HTTP endpoint; `search.hybrid` fuses
its hits by the same RRF (`origin: "live"`, `stored: false`). Registration
probes the server and makes an `@key` from the name (a keyword or another
source's key is `LIVE_KEY_TAKEN`); a leading `@key` scopes a search or answer
on every surface and overrides `live: "exclude"` and a folder scope.
`live` (`include` / `exclude` / `only`) and `search.live.enabled` (runtime, in
`region_settings`, `LIVE_SOURCES_OFF` when named while off) are the switches;
`plan` returns `None` and adds no key when no live source exists, so every
payload is byte-identical then. A write tool is never called
(`federation/policy.py`, by name and `destructiveHint`). Each call is a
`pheasant.live.call` span, `pheasant_live_calls_total{source,outcome}` /
`_call_seconds`, and a `live_calls` row with its trace and span ids, written by
a background buffer off the request path. A kept result is a row the
`LiveConnector` lists (`empty_listing_is_true`, so forgetting the last one
empties the source, `sync/vanished.py`). A live source that pages (a cursor
in its answer) is asked again inside one answer while the answer's depth
allows: it stops when the source says it is complete, a turn brings no new
evidence, the turns or seconds run out, or a page fails, and the same words go
to a source once per answer. `tests/test_live_sources.py` drives a
real in-process MCP server (`federation.client.register_in_process`).

### Answering: length, conversations, visuals, figures

`services.assistant.answer` is one operation behind `POST /assistant/chat`, its
stream, and MCP `ask_knowledge_base` — they had drifted (HTTP refused when
`assistant.enabled` was off and MCP answered; the stream dropped `memory`).
Around whichever workflow runs, `assistant.answering` applies the parts every
workflow must get, a plugin included. `docs/how-to/conversations-and-visuals.md`.

- **Three axes, none costs a call to decide.** Intent (existing), **depth**
  (`short` — the unchanged default, so baselines stay comparable — `medium`,
  `long`) and **visual** (`none`, `diagram`, `image`), read by rules
  (`assistant.routing`, with a labelled set in `tests/test_intent_routing.py`)
  and overruled by the planner's existing JSON only when unpinned. "Show me
  the X diagram" is `image` (a picture the corpus holds) and "draw a diagram
  of X" is `diagram`; the verb and the article are the difference.
- **A question about the knowledge base itself is not searched.** "List all
  sources", "how many PDFs", "sync status": `assistant.inventory` reads it
  (narrow, whole-question rules, or `@pheasant` anywhere, which always routes)
  *before* the history rewrite, and `assistant.inventory_answer` answers from
  `services.inventory`, the operation behind `describe_knowledge_base` /
  `list_documents` and `GET /knowledge-base/overview` / `GET /documents`. No
  search, no model call, `route.intent: "inventory"`, the tool's result in
  `inventory`. A qualifier the rules cannot resolve ("files in the auth
  module") falls through to retrieval, a near miss gets `inventory_hint`, and a
  failed lookup is answered by the workflow. `assistant.inventory.mode:
  keyword|off` narrows it. `tests/test_assistant_inventory.py` holds a
  labelled set with both sides.
- **One source, one document, and the links between them** come the same way
  (`assistant.inventory_focus` reads, `services.inventory_detail` answers; MCP
  `describe_source` / `describe_document` / `list_document_links`, HTTP
  `/sources/{name}/overview`, `/documents/detail`, `/documents/links`). A link
  is a graph edge with an indexed document at both ends, never structure.
  Incoming edges are `in_edges_batch` (a seek on `idx_graph_edges_target` for
  `SqlGraph`, one pass over the edge keys for the resident graph, a scan
  through the graph service), and `tests/test_inventory_relations.py` holds
  the backends equal. Without `@pheasant` a document must look like a file and
  a miss is searched; with it a miss is said. A listing is a page: `page N`
  reads back, `inventory.page` names the next question and the HTTP endpoint
  the UI pages in place with, and `@pheasant more` continues from `history`.
- **A first word can say what kind of answer is wanted** (`assistant.keywords`):
  `@table` `@list` `@steps` `@compare` `@quotes` `@brief` add one FORMAT
  instruction to `system_prompt_for` (grounding unchanged), `@overview`
  `@detailed` pin depth, `@diagram` `@image` and any shape pin visual,
  `@search` lists the ranked hits with no model, and `@source` `@doc` `@docs`
  `@links` `@taxonomy` `@more` are `@pheasant` shorthands. First word only (several may
  lead), removed before the question is searched, wins over the request's pin,
  reported in `keywords`; `@pheasant` alone counts anywhere.
  `tests/test_answer_keywords.py`. The UI's quick reference
  (`ui/src/chat/KeywordReference.tsx`, **@ keywords** / Ctrl+/) is a non-modal
  card docked beside the chat column, never over it; its
  `PHEASANT_PHRASES` are held to the reader by a test that fills their slots.
- **A source browses like a file collection** (`services.source_browser`; MCP
  `browse_source` / `read_document`, HTTP `GET /documents/tree`,
  `/documents/content`, and `/documents/raw`, which is HTTP only because it
  serves bytes to a browser's own PDF/image/audio viewer). The tree is read
  from the artifact rows, one level at a time with breadcrumbs back up, under
  the inventory scope and ACL rule, so it is the same on a replica with no
  mount. A read is the indexed file only while its sha256 still matches,
  otherwise the chunks reassembled with their overlap removed; a workbook is
  re-extracted from its original (the indexed text loses its tabs). A
  fetched web page has no file, so the indexer keeps the HTML its text was
  extracted from in the media store under the artifact's sha256
  (`ingestion.media.stored_suffix`); `read_document` reports it as `page`,
  `GET /documents/page` serves it (`services/web_pages.py`, HTTP only, sent
  `attachment` with `CSP: sandbox` because it is foreign markup on this
  origin), and the viewer draws it as **Page** beside **Text** in a frame that
  runs no scripts — which is also what the extractor saw. A page indexed
  before this has none until it changes or a `full` sync re-reads it;
  `tests/test_web_page_snapshot.py`. The web
  UI's taxonomy view (`ui/src/browser/`, lazy-loaded) is a tab of the
  right-hand panel, beside Node and open by default. Its first level is the
  sources (`SourceLevel.tsx`, `SourceCard.tsx`; there is no sources rail): a
  tick adds a source to the question's scope without opening it
  (`state/sourceScope.ts`), a folder scope shows as a partial tick, and each
  card syncs its source and reads the state off Activity
  (`browser/sourceSync.ts`). Every Notebook
  section is a tile (`ui/src/components/Tiles.tsx`): dragged by its grip (or
  arrow keys) to any column, folded to its header anywhere, and portalled so
  a move never remounts it (a streaming answer keeps streaming). The panel
  is a tile holding a tab group: a tab dragged off its bar (or popped out
  with ⧉) becomes a tile of its own, and a tile dropped on the bar (or ⇲)
  docks again -- `state/session.tsx` keeps a tab in `docked` or in a column,
  never both. The taxonomy view sizes itself by container query (under
  640px: the list or the open file). Below 860px the Notebook is one tile at
  a time (chat or taxonomy), switched by floating buttons
  (`ui/src/shell/Floating.tsx`): on a phone the messages fill the page, the
  composer is one row and every answer setting is in one sheet;
  `tests/test_sources_browser.py` holds messages at 65% of `#main` at 390x664.
  Placement is
  deliberately not persisted, so a reload restores the default. A cited passage opened in
  the viewer is highlighted in every rendering with text, not only the source
  view (`browser/passage.ts`: letters-and-digits matching with anchor voting,
  drawn with the CSS Custom Highlight API so no view's DOM is rewritten) — a
  PDF through pdf.js's text layer (`browser/views/PdfView.tsx`, the browser's
  own viewer one click away). Selecting a citation while the browser is open,
  or an answer citing the open document, re-aims the viewer at the passage; `@taxonomy [source] [folder]` answers the
  listing from the index and opens the view there, honouring the chat's
  source scope. A "Search this folder/file" toggle (`browser/ScopeToggle.tsx`)
  sets `pathScope`, sent as `path_prefix` with every question; at a source's
  root it asks that source alone. **Omit from answers**
  (`browser/OmitToggle.tsx`) keeps a session list sent as `exclude_documents`.
  `@current`, `@dir` and `@exclude <names>` say the same in a message, count
  anywhere, and narrow `@pheasant` lookups too (`assistant/inventory_scope.py`);
  the first two read `current_document` / `current_directory`, which the
  caller sends because the region keeps no UI state, and with nothing open
  the answer says so rather than searching everything.
  `tests/test_source_browser.py`.
- **A whole source exports as one file** (`services/source_export.py`; MCP
  `export_source`, `GET /sources/{name}/export`). An agent that wanted a
  source's 2,600 documents made 2,600 `read_document` calls and carried every
  one through its context. `zip` (originals while still the indexed bytes,
  else the indexed text, plus a manifest), `jsonl` or `parquet` (DuckDB as a
  writer, rule 12). The text is `source_browser._content`, the one choice
  `read_document` makes too, and the documents are the listing's scope and
  ACL. Paged by size (`MAX_PART_BYTES`), never empty, so a huge document
  still makes progress; HTTP's `download=true` is the adapter's own
  difference. `knowledge.use` on both surfaces, as reading a document is, so
  the UI control (`ui/src/browser/ExportButton.tsx`) carries no
  `data-permission`: **Export source** in the taxonomy header at a source's
  root, and an **export** row under the source on the Sources page (a panel
  floating in the table was clipped, and ran off a phone). Not the corpus
  export: `/exports` stays off HTTP because it flattens ACLs; this one is
  built per caller. `tests/test_source_export.py`.
- **An excerpted document is searched for the question inside itself**
  (`assistant/document_assembly.question_anchors`, `PheasantRetriever.documents(question=)`).
  Search cites one chunk per file, ranked corpus-wide, so on a page whose every
  chunk matches the question's common words it cites whichever chunk the page's
  vocabulary favours. Found on production: a HubSpot page on keywords (356 KB of
  HTML, so read as an excerpt) was cited by its keyword-difficulty chunk, the
  reader took that chunk's neighbourhood, and the answer said the page did not
  cover search intent -- three chunks before, under its own heading. When a file
  will be excerpted, term counts over its own chunks (SQL, no text transferred)
  rank them with the file as the collection: a term every chunk holds drops out,
  adjacent content words count as a phrase ("search intent"), and up to
  `QUESTION_ANCHORS` (2) chunks join the excerpt after the head and the cited
  chunks, before any neighbour. No question, or a file read whole, is byte-
  identical; the `read` step says how many passages the question found. Every
  hydration path passes it, the visual's included. `tests/test_question_anchors.py`.
- **Long answers are outlined, then written section by section** from only
  each section's passages under their *original* numbers (so `verify_node`
  still works), in parallel under a deadline; a failed or late section is
  written from its passages and the trace says so (`assistant.longform`).
- **A long answer someone chose is deep research** (`assistant/workflows/deep.py`;
  MCP `research_knowledge_base`, a job). `@detailed` / `@deep`, a pinned
  `depth: "long"` (or `"deep"`, `routing.DEPTH_ALIASES`) or the UI's Detailed
  length: `routing.deep_research(depth, depth_by)` is `long` *and* `pinned`, so
  a long read off the words or the planner is today's long, byte-identical.
  `DEEP_DEFAULTS` + `deep_options` over the depth profile, as compose's block
  (a config-set key pins against profiles); `PLANNER_DEEP_RULE` plans one
  query per aspect. It stops after a grade (`deep.stop_reason`, said as a
  `research` step) on no passages, no new evidence, or spend + projected
  write at 95% of the per-answer limit (`telemetry/answer_spend.py`: a
  ContextVar the meter adds every priced call to; `models.deep_answer_spend_limit`,
  5). A section not started at 100% is extractive (`longform.AnswerLimitReached`).
  `max_concurrent_deep_answers` (2) per process is a counter in
  `services.assistant.acquire` (`DEEP_RESEARCH_BUSY`, 429). Both limits are
  `region_controls` fields, operator admin only, on the Controls tab, `PUT
  /region/controls` and MCP `set_region_controls`. `tests/test_deep_research.py`.
- **A new artifact is composed, not looked up** (intent `compose`, read off a
  leading build verb plus an artifact noun, or the planner). "Write the
  configuration that…" asks for something no passage contains, and every other
  shape treated its absence as the answer: the procedural prompt declined, the
  sufficiency judge rated a corpus documenting all 18 requested components
  p=0.09, the long form wrote 5 disconnected 350-word sections, and the accept
  gate's rewrite deleted most of a correct artifact. Compose plans one query per
  component, judges sufficiency as "every component documented", writes in ONE
  call at full effort with values it was not given as placeholder variables,
  then `compose_review` checks it — every key looked up in its own component's
  evidence without a model, and one review call that confirms or clears those
  suspects, catches an identifier documented on a different component, and
  names requested components left out and components that would not do what
  the question says they are for — and corrects them in one edit of the draft
  (the rewrite is handed the draft; without it, "change nothing else" was a
  regeneration that dropped components), rechecked for undeclared references
  and required arguments with one more edit if it left any. Own pages are
  found by `page_name` (title, else path: hydrated `Document`s have no title,
  so until 1 Nov no real answer had one), read from the index when the window
  lacked them, and the compose planner is shown the document names in scope.
  The accept gate reports on an artifact but never rewrites it. Read
  off the words, pinned by `@compose` (`@build`, `@scaffold`) or by `intent`
  on MCP `ask_knowledge_base` / `POST /assistant/chat`. A document's share of
  the window is proportional to its size (`passages_per_document: auto`: a
  quarter of its chunks, floor 2, at most 75% of the window — 30 passages of a
  120-chunk PDF, 2 of a note), and `scale_document_chars` makes hydration read
  what the window kept: a fixed per-document cap read two passages of a long
  PDF, and a larger cap alone still read only `passage_chars` of it. Its knobs
  are `compose_options` over `COMPOSE_DEFAULTS`, applied for compose and nothing
  else. Measured on an 18-resource Terraform request: 0/18 → 18/18 resource
  types and `terraform validate` clean. `tests/test_compose_answers.py`.
- **The region keeps no chat state.** The caller sends `history`; a follow-up
  is rewritten into a standalone *search* question (model when connected,
  joined to the previous question otherwise), the previous question is
  **re-searched, never fetched by the ids a caller sends** (that would bypass
  ACL), and earlier answers reach the prompt with `[n]` stripped. No history
  is a byte-identical prompt, asserted.
- **A visual is grounded or declined, in any shape.** The model returns a
  spec in one of eighteen kinds (`assistant.visual_specs`: flow, sequence,
  hierarchy, mindmap, concept, cycle, timeline, swimlane, layers, groups,
  table, quadrant, chart, canvas, and UML class, activity, state and use case
  in `assistant.visual_uml`) whose every node, edge, lane and table cell
  `cites` passages — UML pseudo-nodes (start, end, fork/join, choice) are
  notation and exempt, in both directions; `validate_spec` drops unknown citations, marks uncited
  elements `inferred`, marks a chart value no cited passage states as
  unverified, and declines a mostly-inferred visual. The question names the
  shape (routing) or the model picks; `visual.redraw` lets a viewer redraw the
  same passages as another kind through `create_visual`. It reads the whole
  documents the answer read (`answering.visual_documents`), never 500-character
  previews. No model: the graph's own edges. Never markup from model output —
  each kind has a renderer in the view; Mermaid/Markdown are escaped exports.
- **A visual does not depend on the model drawing it.** Between the reply and
  `validate_spec` sit: a prompt stating the contract at both ends, the citable
  passage numbers and a worked example of the shape (`assistant.visual_prompt`,
  every example asserted valid); JSON mode where the wire has one; an 8,192-token
  floor (and `LLM.complete`'s reasoning headroom, below); a dialect reader
  (`assistant.visual_dialect`) that renames and restructures but never adds a
  claim; one repair turn for an *unreadable* reply and none for an
  *ungrounded* one; and, last, the graph's own edges with `fallback_from:
  "model"`. `pheasant_assistant_visual_model_total{provider,outcome}` is the
  signal a model switch moves. `tests/test_visual_robustness.py`.
- **A cap is for the reply; `LLM.complete` adds the room to think.** Every
  call site sizes `max_output_tokens` for the words it wants back (300 for a
  grade, 120 for a rewrite). On `OutputBudgetExhausted` the call is retried
  with `REASONING_HEADROOM` on top and the model is remembered per process,
  so later calls get the room up front and a model that does not think is
  sent exactly its cap. Structured calls share one reader
  (`assistant.replies`) and ask for JSON mode; a best-effort call that fell
  back names why in its step (`LLM.last_failure`). Do not "fix" a small cap
  at a call site. `tests/test_reasoning_models.py`.
- **Judgements are asked, not written** (`assistant.decisions`, default
  `beta`; `assistant/decisions.py` is the client, `workflows/decision_gates.py`
  the policy). With an OpenAI key the agentic loop's sufficiency grade, its
  follow-up choice and an answer-acceptance check go to the Decisions API
  (`POST /v1/decisions`, typed questions, probabilities back, input tokens
  only): 0.24 s p50 against 1.20 s for the same grade through chat. Nothing is
  written until evidence is judged sufficient, so a thin round costs a
  judgement, not a discarded answer; the answer is then written once at
  `draft_reasoning_effort` (`low`, zero reasoning tokens on `gpt-6-luna`) and
  a rejected draft is rewritten once at `repair_efforts` (`[low]`: 5.4 s mean
  against 13.9 s at full effort, same coverage; escalation measured and
  left off). The API writes nothing,
  so a follow-up query is *chosen* from candidates the evidence names, and
  "none" hands the round to the model planner. Any unusable judgement falls
  back to the model-written path and the step says so; a 401/403/404 opens a
  per-process circuit; a refusal is never read as "sufficient". `shadow` asks
  beside the old path and acts on nothing; `off` (config or per-request
  `options.decisions`) is the loop as it was. Thresholds come from SciFact's
  expert labels via `scripts/calibrate_decisions.py`, which asks the exact
  runtime questions. Lab A/B, same code: p50 8.71 → 5.70 s, p90 10.30 → 7.02 s,
  fact coverage unchanged. `prune` (per-passage relevance) exists and is off:
  it saved no time and, with the cheap draft, cost a detail.
  `tests/test_decisions_api.py`. **A judgement's input is fitted to the
  judge's context** (`assistant.decisions.context_tokens`, 32,768;
  `Decider.fit`: what fits its share is kept whole, the rest share the
  remainder, and the acceptance step says how much was cut). The compose
  shape's acceptance check read every document the writer read, unbounded, and
  every call was a 422 reported as "decisions unavailable"; an answer longer
  than the context alone is not sent.
- **Azure AI Foundry is a base URL, not a second client** (`foundry.py`).
  Any URL on a Foundry host is signed with `api-key` instead of Bearer and
  read as its `/openai/v1` surface, so embeddings, captions and transcripts
  reach Foundry as `openai-spec`; `assistant.provider: azure` is the OpenAI
  chat wire there (never chosen by `auto`: a key without a resource reaches
  nothing). Luna-only options key on `catalog.OPENAI_WIRE`, not on
  `"openai"`. Judgements reach a Foundry `gpt-6-luna` deployment's Decisions
  API or Microsoft-Decision-1's System One API (`assistant.decisions.api:
  systemone`, translated both ways by `assistant/systemone.py`), whose
  probabilities the shipped thresholds were not calibrated on. pheasant-kb
  stays on OpenAI; `deploy/compose/foundry/` is the opt-in overlay
  (`docs/pheasant-kb/foundry.md`). `tests/test_azure_foundry.py`.
- **The passages an answer reads are reranked** (`assistant.reranker`,
  `assistant/reranking.py`; `auto` on pheasant-kb, `off` on standalone, and
  inactive without `VOYAGE_API_KEY` or a Foundry address). `multi_search` shares
  `candidates` (20) between its modes, so text + vector fetch the 10 each they always did (50 each scored
  0.940 against 0.936 on SciFact and slowed every search),
  Voyage rerank-3-lite (or Cohere on Foundry) orders their whole chunk text per query, and the same
  number of passages as before goes on, wearing the pool's own sorted scores,
  so merging, carrying and expansion see one scale. Agentic answers only:
  plain search is never reranked, nor a fan-out over `max_queries` (compose)
  or the prior question. A late or failed call keeps the fused order; a
  401/403/404 opens a per-process circuit. `tests/test_reranker.py`.
- **Latency is bounded, not promised.** `assistant.latency` (all off by
  default) gives short/medium/long answers an end-to-end deadline that starts
  before history rewriting (`request_budget.py`) and a per-process cap on
  active answers shared by HTTP, SSE and MCP (pheasant-kb: 16); over it an
  answer waits up to `admission_wait_seconds` (15) for a slot, then the
  refusal is `ASSISTANT_BUSY` (429, retryable). The cap was 4 and refused at
  once, so a fifth person asking beside four answers on the hosted region got
  an error for an answer that would have started seconds later; an answer
  waits on models, not CPU, so the models' quota is the ceiling to raise
  first. The routes wait on the event loop (`acquire_waiting`), so a request
  that disconnects while waiting holds no slot. The cap is also an operator
  admin's region control (`max_concurrent_answers`, 1-256, the Controls tab's
  Answers at once), read through `spend.GUARD.controls()` per answer, so a
  replica follows a change within 5 s and a lowered figure cuts off nothing
  running. `staged_retrieval` runs one hybrid search
  before planning, `combine_grade_and_answer` grades and writes a short answer
  in one validated call, and `embeddings.query_*` give the vector arm a tighter
  failure budget than indexing. `multi_search` drops standalone vector/graph
  modes when hybrid is present, since hybrid already contains them. The stream
  carries provisional `draft` events that the verified `answer` replaces.
  `docs/configuration.md`, `scripts/benchmark_assistant_latency.py`.
- **A draft is a document whose every sentence says what stands behind it**
  (`drafts/`: the document, its forms, one theme and six builders, no IO;
  `assistant/draft_brief.py`, `draft_writer.py`, `claim_check.py`;
  `services/drafts.py` over `draft_store`, `draft_outline`, `draft_writing`,
  `draft_checks`, `draft_fixes`, `draft_exports`, `draft_recheck`; `/drafts*`,
  six MCP tools, `@draft`; the UI's `src/drafts/`, a tile beside Chat). It is a
  `saved_artifacts` row of kind `draft`, so scope, removal and archiving are the
  artifact's. A sentence's `origin` (`source`, `person`, `added`) is set when it
  is written and is separate from its `state`, which the check sets. How much
  may be added is data (`drafts/forms.json`): the levels, their caps and what
  each allows. Added sentences are never evidence: a draft's `README.md` is its
  only indexed file and leaves them out, and `sync/connectors.py` skips
  `formats/`. Exports are rebuilt from the JSON, byte for byte and without a
  model. Section writing goes through `longform.section_request`. Do not add a
  second claim checker or a second theme: `tests/test_draft_formats.py` compares
  `drafts/theme.json` with `ui/src/styles.css`.
  `docs/how-to/grounded-drafts.md`.
- **Artifacts are kept as knowledge, and look like pheasant everywhere**
  (`services/artifacts.py`, `services/artifact_render.py`, table
  `saved_artifacts`; `/artifacts*`, MCP `list_/get_/save_/view_/export_/
  delete_artifact`, `ui://pheasant/artifact-view.html`; the web UI's
  Artifacts tab). Every composed answer is saved as a `files` artifact in
  `services.assistant.answer`, so HTTP, the stream and MCP keep the same one;
  any answer the stream kept, or any content, is saved as a `report`. Each
  lands in the `artifacts` source (standalone uses `services.ingestion.submit`;
  a fleet commits `artifact_outbox` with the saved row and its reusable writer
  projects the files asynchronously). Saves do not wait for a sleeping indexer.
  Indexed fleet saves and removals return operation-bound visibility tokens.
  Preserve the entire token. `services/artifact_receipts.py` checks the actor,
  exact projected index page and reader version. A completed removal returns
  `state=removed` and `visible=false`. Failed and superseded operations also
  stop the wait. A later source watermark alone cannot certify a report.
  Row-backed removals use `sync/removal.py`'s targeted deltas and retrieval
  honors tombstones while cleanup is pending. The source is a
  landing-zone `document_folder`, registered like the drop zone's, at
  `<owner>/<yyyy>/<mm>/<title>--<id>/`: its files, a `README.md` whose Sources
  link every cited document by path -- the Markdown pass and cross-source
  resolution make those `references` edges, so the compose's evidence *is*
  the graph -- and `report.html` for a report with a diagram. So it is
  searched, browsed in the taxonomy view (artifact HTML runs its scripts
  there, sandboxed), walked in the graph, and removed like any document
  (`archive.forget_removed`: removing a `README.md` retires the artifact).
  The rows keep what the viewers render, so it shows before an indexer
  reaches it. Visible to everyone the region serves; the owner is the first
  folder, not an access rule. A reload -- which empties the chat, since the
  region keeps no chat state -- leaves them in the tab, the open one
  included. One renderer: highlighted code in the UI's
  syntax colours (pygments), Markdown with raw HTML off and `[n]` linked to
  the sources, a saved diagram drawn by the knowledge view itself (hosted in
  the page by a few lines of the MCP Apps host protocol), an HTML file run as
  its author wrote it. Every document begins with `DOCUMENT_POLICY` (inline
  scripts and styles, data: images, nothing fetched) and is shown in a
  `sandbox="allow-scripts"` frame; exports are `.zip`, `.html`, `.md`.
  **Keeping is opt-in; a save starts its sync, with a schedule behind it**
  (`services/artifact_settings.py`, `artifact_lifecycle.py`,
  `artifact_trace.py`; table `region_settings`): `auto_save` (off),
  `index_on_save` (on) and the rest are one row in `/state` over
  `config.artifacts`, set from the panel, `PUT /artifacts/settings` or MCP
  `configure_artifacts`, so every replica reads them. The schedule is the
  source's `sync.min_interval_seconds` + `yield_to_content`
  (`sync/pipeline.beat_sources`, general to any source). A save's sync still
  pays the indexer's whole-graph load: 123-195 s on Azure to commit 1-7 files.
  Folders are `<yyyy>/<mm>/<dd>/<owner>/<session>/`, listings day then person;
  older layouts are re-filed once (`file_legacy`). Each kept answer carries a
  `trace` (conversation, channel, ids, keywords, intent, `decisions`, steps);
  `kind: thread` keeps a whole conversation, **its evidence numbered once**
  (`artifact_trace.renumber`: one number per source, each turn's text
  rewritten in prose and never in code, its own numbers kept beside as
  `turn_index` / `citation_map`); a diagram drawn after the answer (the MCP
  App view's Save, Redraw as) is kept in its place. Retention archives (row
  kept, files out of the index, restorable) on the beat; bulk delete takes
  ids or a filter with a dry run; a whole folder goes with `folders` on
  `archive_documents` (the taxonomy view's Remove folder). Exported as
  `saved_artifacts.parquet`. `docs/how-to/artifacts.md`.
  Every source has a cadence (`sync.min_interval_seconds`, else
  `sync.scheduler.default_source_interval_seconds` or its `region_settings`
  override) the Syncs page picks from a list, and `startup_sync: false` keeps
  every boot path (`pipeline.startup_sources`) from syncing -- the Azure
  example sets hourly and no startup sync. `docs/how-to/sync-schedules.md`.
  Search and answers take `artifacts` (`include` | `exclude` | `only`), the
  `memory` switch for this source, on both surfaces and the UI's **use
  artifacts** box (`artifacts.scope`: an `exclude_sources` entry or the
  single-source scope, so every arm and the answer retriever honour it).
  An unnamed fenced block takes its language's extension (`block-1.html`),
  because whether a file is drawn is read off its name.
  `tests/test_artifacts.py`.
- **Every answer, search and agent step says where its time went, and checks
  run after the answer** (`stage_clock.py`, `services/speed.py`,
  `services/answer_late.py`, `services/evidence_state.py`; tables
  `stage_latency_daily`, `answer_checks`; `GET /speed`, MCP `get_speed`, Admin →
  Speed). `stage(name)` is a no-op with no clock bound; `timings` carries
  each stage and the unnamed remainder. A transport that can deliver a result
  later binds `after_answer.After`: `passages` come before the first words, and
  the disagreement check and the judgement of a last rewrite run beside the
  answer. A caller that binds none (A2A, Slack, watches) waits as before. A kept
  answer is served without a search only while `evidence_state.token` is
  unchanged. An extension hook works on a copy of the hits and is cut off at
  `Extension.budget_seconds`. `tests/test_stage_clock.py`.
- **When the sources fall short, an answer can read the web, and keeps only
  what it cited** (`services/web_research.py`, `web/search.py`,
  `web/reader.py`, `config/assistant_web.py`; `GET`/`PUT /research/settings`,
  MCP `configure_web_research`, `web` on `POST /assistant/chat` and
  `ask_knowledge_base`, the chat's `@web on|off|status` and `@web` / `@noweb`,
  the composer's **web** menu and Admin → Web research). `assistant.web.mode`
  is `off` in both tables, a `region_settings` row overrides it at runtime
  (`settings.manage`), and one question overrides that. `augment` runs after
  the knowledge base's answer is finished (`fallback`: only when it cited
  nothing): the question's own words go to a search service
  (a SearXNG instance at `PHEASANT_WEB_SEARCH_URL` or `assistant.web.search_url`,
  free and keyless, behind `web.search.FACTORIES`; Bing's API is retired and
  Google's closed to new customers; `docker-compose.web-search.yml` runs one; Exa
  is a second provider resolved by `services/search_providers.provider_chain`,
  not `FACTORIES`, because its key is per workspace (docs/how-to/exa.md);
  Webset tables use the table pilot (`table_answers._load_columns`); none is
  `NOT_CONNECTED` and fetches nothing, so the suite stays offline), up to
  `max_pages` public pages are read (every redirect re-checked, robots.txt
  honoured, HTML only, bounded), and the answer is rewritten with them as
  `type: "web_page"` citations numbered after the passages. `keep` registers
  only the pages `mark_used_citations` marks used, into one web collection
  (`keep_source`), as the region (`bind_identity(None)`): the operator's
  switch is the consent, so a Reader's question may add a public page it
  cited. Every failure leaves the knowledge base's answer as it was.
  `tests/test_web_research.py`, `tests/test_web_research_reading.py`.
- **A question can be watched, and a watched artifact is never lost quietly**
  (`services/watches.py`, `sync/change_feed.py`, `assistant/watch_answer.py`;
  tables `artifact_watchers`, `watch_changes`, `watch_notices`,
  `change_cursors`; `/watches*`, `/artifacts/{id}/watch`, MCP
  `watch_question` / `list_watches` / `update_watch` / `unwatch` /
  `list_watch_changes` / `list_watch_notices` / `mark_watch_notices_read`, the
  chat's `@watch` / `@unwatch`, the UI's Watches page). A watched question is a
  `saved_artifacts` row of kind `question`; its id is the watch id and each
  watcher is one row, so any artifact can be watched. The re-check is a
  consumer of the change feed over `sync_events` (`change_feed.Runner` under one
  `__watches__` lease), which any other "after a sync" feature should reuse
  rather than poll. Each consumer acknowledges each event by id
  (`change_acks`), never by time: a cursor on `(finished_at, id)` skipped an
  event stamped earlier and committed later. A failing consumer waits 1
  minute, then 5, then sets that event aside. A re-check saves only over the
  payload it read, so a person's edit wins (`watch_recheck.ChangedMeanwhile`). Its evidence is fingerprinted from the ordinary search run as the
  owner (documents, their sha256, chunks); an unchanged fingerprint calls no
  model, a changed one re-asks through `services.assistant.answer` (channel
  `watches`) and a different answer is the next version with a
  `watch_changes` row. At most `watch_reanswers_per_pass` re-asks a pass; the
  rest are marked and wait. Every path that deletes, archives or retires a
  saved artifact writes notices inside the same transaction
  (`watches.removing()` around it, `notify_removal`): archive, retention and
  lost access pause, the rest end, restore resumes, and the actor is not told.
  `@unwatch` asks no model and runs no search. `tests/test_watched_questions.py`.
- **An answer says when its sources disagree, and a repeat over unchanged
  evidence is not asked again** (`assistant/conflicts.py`,
  `services/conflicts.py`, `services/answer_reuse.py`, `services/answer_extras.py`;
  tables in `persistence/answer_tables.py`; `/conflicts*`,
  `/assistant/reuse*`, MCP `conflicts` / `configure_answer_reuse`, Admin →
  Answers). `assistant.conflicts: on` judges each pair of cited documents no
  earlier answer judged (`evidence_stances`, keyed by both chunks, whose ids carry their hashes) in
  one structured call and queues a disagreement with both sides and dates;
  `prefer` / `archive` / `dismiss` decide it. `assistant.reuse: auto` keeps
  each answer under the watch fingerprint of what its question finds, per
  person and scope, and serves it with no model call while that is unchanged;
  web, live, attachments, follow-ups and `explain` are always fresh, and GTM
  and the watch re-check pass `reuse: "off"`. Every answer carries a
  `receipt` (seconds, calls, tokens, cached share, operator cost). Both off
  on the standalone table, so its payloads are byte-identical.
  `tests/test_evidence_conflicts.py`, `tests/test_answer_reuse.py`.
- **The chat corrects, manages and undoes** (`services/corrections.py`,
  `persistence/corrections.py`, `assistant/corrected.py`; `services/manage_talk.py` with
  `assistant/manage_words.py`; `services/unanswered.py`; `services/document_uses.py`). A
  correction is a row in an append-only ledger (triggers refuse change), folded per subject
  and read at the request's `as_of`, so a question about a day before it gets the old answer.
  Search and answers carry it as evidence; an extension's `Corrector` (GTM's
  `pheasant_gtm/corrections.py`) also changes the field, and undo restores the override that
  was there. Reuse keys mix in the ledger's generation. Every change said in the chat is a
  card whose code digests the action, its later steps and the target's state (never counts,
  which move while a source is read);
  `POST /agent/actions` refuses a stale one, and an agent never confirms. Undoing an
  unanswered mark withdraws it from its gap and brings back the web pages it left out.
  Document uses are buffered off the request path into a one-year log and daily totals kept
  for good. `tests/test_corrections.py`, `test_gtm_corrections.py`, `test_manage_from_chat.py`,
  `test_unanswered_undo.py`, `test_source_usage_log.py`, `test_chat_corrections_browser.py`.
- **A plain request is read by a model, once a cheap judge says it is one**
  (`assistant/request_reader.py`, `services/request_plan.py`). Order in `agent_talk._request`:
  a sure correction, a single exact phrase (`manage_words`), then the Decisions judge
  (`WANTS_CHANGE`, 0.3; a word list when there is none), then one JSON plan over
  `OPERATIONS` plus each extension's `chat_actions` (GTM's companies). The plan names things;
  `manage_talk.settle` resolves them and refuses what is not there, so the model cannot act
  or invent. Several steps ride one card as `then`, bound by its code; `everything` stops at
  any step with a warning. An unusable reply falls back to the phrases, then to a question.
  `@agent` skips the judge. **Ask calls the agent only when told to** (`talkModel.toldToAgent`:
  `@agent`, or the reply to what the agent just asked; its other doors are the Agent window and a
  press): it used to send every message to `/agent/talk` first and wait for it, up to 75 s, before
  the answer began. A new operation needs an `OPERATIONS` row, `_FIELDS`, a card and
  a doer. `tests/test_plain_requests.py`.
- **Talking to the agent is one operation drawn per channel** (`services/agent_talk.py`,
  words in `assistant/agent_words.py`, text form `services/agent_talk_text.py`; `POST
  /agent/talk`, MCP `talk_to_agent`, the Ask chat through `ui/src/agent/`, Slack blocks and
  Teams cards in `extensions/workplace/.../cards.py`). A reply is typed parts plus the same
  as text. Whole phrases are read with no model; anything else is a question for
  `services.assistant.answer`. An agent may look, propose and pause, never decide. Buttons
  carry a version-bound code. A new part type needs an entry in `TEXTS`, a case in
  `ReplyParts.tsx`, and a look in `cards.py`. `tests/test_agent_talk.py`,
  `tests/test_chat_cards.py`.
- **Several steps are one card and one runner** (`services/step_cards.py`, `step_runner.py`,
  `step_follow.py`, `persistence/step_lists.py`; `/agent/lists*`; `ui/src/agent/ListCard.tsx`;
  `docs/how-to/action-sets.md`). A list is saved with what each step showed, claimed by one server
  at a time, and only `step_runner` moves it. `press_of` sorts steps into one press for what can be
  undone, a second for money and people (`agents.second_press`), and one for each delete. A step
  whose target changed is refused; one that may have run is `unsure` and never repeated.
  `tests/test_step_lists.py`, `tests/test_agent_popup_browser.py`.
- **The agent knows what is open** (`services/page_tabs.py`, `agent_page.py`; `Extension.page_tabs`;
  `ui/src/agent/pageStore.ts`, `OpenItem.tsx`, `AgentPopup.tsx`). A page sends kinds and ids, never
  contents; the server looks each up with the caller's rights, and one it cannot open is
  `PAGE_ITEM_NOT_FOUND` for the whole request. "This" is settled in code, not by the model. A new page
  registers its rows with `useOpenItem` / `PickItem` and its kinds as a `PageTab`. Keep the popup
  behind `lazy`: the entry chunk has a budget. `tests/test_agent_page.py`.
- **A set is steps with blanks** (`services/action_sets.py`, `step_blanks.py`,
  `persistence/action_sets.py`; `/agent/sets*`, MCP and CLI `sets`; `Extension.sets`). It runs
  through the same runner with the runner's own rights, and `sets.run` on a schedule is fixed when
  saved. `tests/test_action_sets.py`, `tests/test_action_set_doors.py`.
- **Timings and the two faster ways** (`services/agent_timing.py`, `request_plan.py`,
  `api/agent_stream.py`): each ask step keeps `took`. `agents.tab_actions_first` and
  `agents.first_step_early` are off by default; score them with `pheasant eval bench requests`
  (`benchmarks/agent-requests.jsonl`) before changing a default. `tests/test_agent_faster.py`.
- **What the agent does is one list, one gate and one record** (`services/agent_actions.py`,
  `agent_gate.py`, `agent_sessions.py`; `/agent/actions`, `/agent/sessions*`, `/agent/steps*`,
  `/agent/costs`, MCP `agent_session`; `docs/how-to/agent-sessions.md`). `agent_gate.step` writes
  the record *before* anything happens and refuses when it cannot (`RECORD_UNAVAILABLE`). A step
  holds who, right, level, approval, result, undo and cost; its words are apart, kept 90 days,
  and an Admin reads them only with a reason the person sees, never for a private knowledge
  base. Audit rows written inside a step name the agent, session, step, approval and run
  (`agent_session.provenance`). A finished step is one `pheasant.agent.step` span with the GenAI
  names of `telemetry/agent_spans.py`, never with the person or the words, and none for private
  work. An answer asked with a session's `conversation_id` is a step of it
  (`services/agent_answers.py`). Nobody bound means nobody's rights: background work runs under a
  name in `security/workers.py` with rights fixed in code. `tests/test_agent_sessions.py`,
  `tests/test_agent_contract.py`.
- **A session has settings, a workspace has defaults, an Admin has locks**
  (`services/session_settings.py`; `ui/src/session/`). Order: workspace, knowledge base, session;
  a lock beats all of them on every door (`SETTING_LOCKED`). Ask and Agent share the panel and
  never a session.
- **A card is an approval, and a delete is held** (`services/approvals.py`, `deleting.py`,
  `holding.py`; `/approvals*`, `/held*`; `docs/how-to/agent-approvals.md`). A card works once, for
  its own person, for 24 hours. A delete fixes its items and their versions when shown, drops what
  changed since, and holds the rest for 14 days. A key, an agent and a chat app may never press a
  delete; a linked Slack or Teams account may press levels below it, in a direct message.
- **The agent from outside** (`services/agent_runs.py`, `my_agent.py`, `api/approval_routes.py`,
  `mcp_server/my_agent_tools.py`). `POST /agent/runs`, `/mcp/me` (five tools, off until
  `agents.own_agent_tools`) and a private A2A address (off until `own_agent_addresses`) all call
  `agent_talk.reply` as an agent, so none can press a card: they return its link.
  `tests/test_agent_doors.py` puts one ask through all of them and compares steps and refusals.
  The A2A address also takes exact commands (`services/agent_commands.py`): the MCP tools run in
  this process (`mcp_server/in_process.py`, injected as `ServiceContext.commands`) under the
  caller's own channel, so usage and audit say `a2a`. `waits()` is deny by default: a tool or verb
  nobody listed waits as a `command.run` card, whatever `tools_delete_at_once` says. A new verb on
  a tool in `VERBS` waits until it is added there. A published knowledge base never reads them.
  `tests/test_agent_commands.py`.
- **Schedules act, for a person or for the workspace** (`schedule_events.py`,
  `services/schedule_steps.py`, `schedule_wakes.py`, `workspace_agent.py`;
  `docs/how-to/scheduled-tasks.md`). Steps are fixed when saved and replay with no planning model.
  An event schedule wakes from `change_events` and joins changes for two minutes; a cause deeper
  than two is ignored, so none loops. 15 a person and 30 a workspace are counted under a lock on
  save, resume, approve and change of owner. The Workspace agent has only the actions and
  knowledge bases an Admin ticked, nothing private, and pauses when nobody answers for it.
  Everything here is off until an Admin turns it on.
- **Each knowledge base keeps a wiki of itself** (`services/wiki*.py`,
  `assistant/wiki_writer.py`, `config/wiki.py`, `persistence/wiki_tables.py`; `/kb/{kb}/wiki*`,
  MCP `list_wiki_pages` / `read_wiki_page` / `manage_wiki`, `@wiki`; `docs/how-to/living-wiki.md`).
  Pages are saved artifacts of kind `wiki`, written by the drafts engine from cited passages only
  and re-read by its own worker from the change feed. The first build spends at most $1 and each
  month $10 per knowledge base; it counts towards no schedule limit. A company GTM tracks keeps
  GTM's page and gets no second one. A wiki covers the ten most relevant topics (`wiki_plan.ranked`:
  file names, questions, then mentions); the rest is `set_aside`, never deleted, and a pinned or
  edited page never is. `tests/test_living_wiki.py`, `tests/test_wiki_everywhere.py`.
- **The chat's agent stays in the open knowledge base; the Agent tab covers all of them**
  (`services/agent_scope.py`, `services/manage_hear.py`; `scope` on `/agent/talk`,
  `/agent/actions`, MCP `talk_to_agent`; `ui/src/pages/AgentPage.tsx`,
  `ui/src/agent/workspaceStore.ts`). `resolve` makes a `Scope`; in `knowledge_base` anything
  outside is handed over with a link that carries the words, and `manage_talk.run` refuses it
  even with a valid code. In `workspace` a unique source finds its knowledge base, anything
  ambiguous asks which, and parts carry `knowledge_base`. The UI aims a card's calls with
  `inBase` (`api/client.ts`), never by switching the open one. Inventory questions over several
  are `assistant/inventory_across.py`. `tests/test_agent_scope.py`,
  `tests/test_chat_agent_browser.py`.
- **Slack and Teams are an extension with public webhooks**
  (`extensions/workplace/`; `Extension.public_paths`). A public path skips
  the API token and the suspension check at the front door, so the handler
  verifies the platform's signature, answers only a person who linked their
  chat account (a one-use code claimed while signed in; identity kind
  `workplace_link`) *as that person*, and checks suspension itself. Channels
  are bound to sources (`unbound_channels: refuse` by default), `save` keeps a
  thread as a document through `services.ingestion.submit`, and watch and gap
  notices are delivered as messages from per-feed cursors, each notice sent
  once per platform (`claim_notice`). Surfaces `slack` / `teams` in usage.
  `tests/test_workplace.py`.
- **A file can be asked about before it is indexed** (`services/attachments.py`,
  `services/source_guides.py`, table `source_guides`; `POST
  /assistant/attachments`, `/assistant/attachments/confirm`, `attachments` on `/assistant/chat` and MCP
  `ask_knowledge_base`, the chat's +). Files land through
  `services.ingestion.submit` (receipts, denylist, a started sync); a question
  naming their receipt ids reads an unindexed one now with
  `pipeline.parse_file`, ranks its chunks with `question_anchors`, and cites
  them `origin: "attachment"`, only for the receipt's `submitted_by`. The
  answer's `confirmation` is `pending` until indexed, then a search in the
  attachments' sources confirms it with no model call or it is answered again.
  No new MCP tool: `submit_documents` + `ask_knowledge_base(attachments)`. Each
  source's **guide** (headings incl. Markdown `#` lines, `mentions` entities; no
  model) rides `describe_source`. Ready-made questions were removed in 2.10
  (chat starters, answer `suggestions`, Builder's question companions and
  their five MCP tools): do not bring them back. Their old tables are kept
  but unread, and `persistence/retired_tables.py` drops a deleted document's
  quotes from them. A guide is rebuilt when its generation
  (doc count, last index time) moves and by a change-feed consumer after a
  sync; under ACL enforcement it is per caller and never stored.
  `tests/test_ask_as_you_add.py`, `tests/test_source_guides.py`.
- **A dropped stream is not a lost answer** (`services/answer_resume.py`,
  table `answer_streams`; `GET /assistant/chat/answers/{id}`). The UI sends
  a random `answer_id` with each question and the region keeps that answer's
  steps, text, visual or refusal for an hour as it forms -- drafts excluded,
  they are hundreds of writes the verified text replaces. When the stream
  breaks, the page returns from the background (3 s hidden) or a discarded
  tab reloads (the question and id alone are in `sessionStorage`), the UI
  collects it instead of failing. Found by a phone that slept through a
  two-minute compose: the worker finished it, nobody could read it, and it
  was asked again. Read back only by the principal that asked; every write
  best-effort, so a store that cannot keep it costs the resume, not the
  answer. HTTP only. `tests/test_answer_resume.py` closes a real socket
  mid-answer.
- **Dictation is the browser's, the credential is the region's**
  (`services/voice.py`, `assistant.voice`, `ui/src/chat/dictation.ts`). The
  composer's microphone streams 24 kHz PCM16 straight to an OpenAI Realtime
  transcription session (`gpt-live-transcribe`); the region only mints its
  short-lived client secret (`POST /assistant/voice/session`, `no-store`), so
  its key never reaches a browser and no audio crosses it. Deltas are spliced
  in at the caret as they arrive; one dictation is capped at `max_seconds`
  (60) and turns itself off there, a stop releases the microphone at once
  while the session drains its last words, and a sent question cancels
  rather than drains. HTTP only, like `raw_document`: an agent has no
  microphone. No key, no microphone — the standalone default.
  `tests/test_voice_dictation.py` over a real socket,
  `tests/test_dictation_browser.py` in Chromium with a fake microphone
  against the built UI (CI's browser job builds it).
  **Foundry's dictation goes through the region** (`assistant.voice.transport`,
  `auto` relays a Foundry host; `services/voice_relay.py`, `WS
  /assistant/voice/relay`). Foundry's realtime socket takes a credential only
  as a header and a browser cannot set one on a WebSocket (measured: the
  subprotocol and a query parameter are 401, `Authorization: Bearer` opens).
  So the session call returns a one-use `auth_tokens` ticket instead of a
  provider secret. The relay redeems it (the HTTP bearer middleware does not
  run for WebSockets, so the ticket *is* the credential), opens the provider
  with the key or the managed identity's token, sends the region's own
  `session.update`, and forwards only audio-buffer events from the browser.
  Two traps it fell into: `_ui_api_prefix` is HTTP middleware, so the
  `/api/...` spelling is registered as a second WebSocket path; and the
  UI's static mount at `/` catches an unmatched WebSocket and asserts on it.
  `tests/test_voice_relay.py`.
- **Figures are graph edges.** `![](x.png)`, `![[x.png]]` and `<img>` resolve
  to `image` artifacts as `embeds` edges (`graph.media_links`, pure Python,
  kept off the WASM resolver's inputs); the indexer stores image bytes in a
  content-addressed media store so a replica with no source mount can show
  them; `[fig:n]` is verified like `[n]`.
- **Math is TeX, typeset in the UI** (`ui/src/util/math.ts`, KaTeX). It is
  tokenized *inside* `marked` (or `$a_1 * b_2$` is emphasis) into an empty
  `data-tex` placeholder, and typeset only *after* DOMPurify, because KaTeX
  needs the `style` attributes the document views forbid for file content;
  `trust: false` refuses `\href` and friends. Chat answers, the Markdown and
  notebook views and the node inspector share it. `chat.needs_math` (a TeX
  delimiter or command in a passage, or a question asking for an equation)
  has `build_prompt` put `MATH_RULE` before the question — the one place
  every answering path passes the evidence — and is otherwise absent, so
  every other prompt is byte-identical (the diagram prompt opts out); `replies` doubles a backslash JSON
  does not define, so `"\alpha"` in a combined reply is TeX, not a refusal.
  `tests/test_answer_math.py`.
- **MCP Apps.** The three assistant tools declare
  `ui://pheasant/knowledge-view.html` (`text/html;profile=mcp-app`); the web UI
  hosts the same file in `sandbox="allow-scripts"` and speaks the host half of
  the protocol, so one renderer serves agents and people. A view **expands**
  through `ui/request-display-mode` and only when the host lists `fullscreen` in
  `hostContext.availableDisplayModes`; expanded, the shapes whose nodes are free
  to move (twelve of eighteen — not sequence, timeline, 2×2, chart, table,
  groups) can be dragged and their edges follow. The layout is view state only:
  never sent to the host, never persisted. Every drawn view also zooms (+, −,
  Ctrl + wheel inline, any wheel expanded), pans (drag the background) and
  fits, by moving the SVG `viewBox` — the same view state, and the same rule.
  `tests/test_mcp_app_expand.py` drives it in a real browser against the real
  validator.

### Hosting a region for someone else

Off by default; `docs/how-to/hosted-regions.md`. Two halves, one idea: the
operator provisions, the users decide.

- **Where a document came from and who looks after it**
  (`sync/provenance.py`, `services/stewardship.py`; tables
  `document_stewardship`, `document_contributions` (append-only),
  `steward_suggestions`; `/sources/{name}/stewardship`,
  `/documents/stewardship`, `/stewardship/suggestions*`, MCP `stewardship`).
  A `post_sync` hook records who added each document and how, who last synced
  it, and its origin's owners, creator, editor, address and commit (Drive,
  SharePoint, web); contributions are ids digested from what they say, so a
  retry writes one row. Origin owners are suggested stewards an owner or
  Admin confirms; attribution grants nothing. Bounded (capture cap, batched
  timed flush, a healing pass), and a failure never fails a sync. Rows are
  kept under the knowledge base that owns the source (a pooled one's, not the
  region's); a queued sync carries who requested it, so `last_synced_by` is
  that person on a fleet too; a kept live result is `added_by` whoever kept
  it; and a deadline-bounded refill after each sync fills `added_by` /
  `last_synced_by` for rows written before they were recorded, once each.
  `tests/test_stewardship.py`.
- **Web search can run inside the answer's loop** (`assistant.web.mode:
  agentic`; `services/agentic_web.py`, `web/arm.py`, `federation/outside.py`,
  `security/egress.py`, `outbound.py`). Every search of the loop also asks the
  web and live sources, pages are read in parallel and cut to their answering
  passage, the answer is written once, and `research_plan` reports each step's
  time, calls, tokens and cost. Every outside call passes one egress check and
  one gate: a breaker and cap per destination, a call and time budget per
  answer, `options.outbound: "off"` for a private question. GTM searches the
  same service, with no Brave fallback. A plain search asks the web too when
  the caller says so (`web` on `search_context` / `POST /search`: `true` or
  `low` / `medium` / `high`; `agentic_web.for_search`), fusing pages read as
  `origin: "web"` hits that no source scope filters out, with a `web` block;
  unset, the payload is unchanged. `scripts/benchmark_assistant_latency.py`
  measures answers with web research on (`benchmarks/answer-web-arms.json`).
  `tests/test_agentic_web.py`.
- **Team ready: sharing, team spaces, verified answers, an audit trail**
  (`docs/how-to/team-ready.md`; `api/team_routes.py`, `mcp_server/team_tools.py`,
  tables in `persistence/team_schema.py`). Drive and SharePoint record each
  document's sharing as its ACL (people, groups, domain, link; `normalize_acl`),
  so `security.acl` withholds what the asker cannot open there and answers
  carry a `withheld` count, never names; `sync/permissions.py` re-reads sharing
  only and rewrites only rows whose sharing moved (`POST
  /sources/{name}/permissions/refresh`). Groups come from `security.idp`,
  cached per person keyed on the idp generation. A source has an owner
  (`registry/source_owners.py`, one statement in `list_sources`); a pooled
  knowledge base can be `visibility: members` (`services/kb_members.py`,
  members kept out of the region's access snapshot). Who can open what is one
  map and one change (`services/kb_access.py`; `GET /knowledge-bases/access`,
  `PUT /knowledge-bases/{id}/access`, MCP `list_knowledge_bases(access=true)`
  and `manage_knowledge_base` `access` / `set_access`, Admin -> Knowledge
  bases' *Who can open what*): visibility in words, owner, members and a
  warning where a setting opens a knowledge base to Admins alone; a change
  checks every part before writing any, and is audited. `tests/test_kb_access.py`.
  A watched question can be
  verified for 30/90/180 days or until its evidence changes
  (`services/verification.py`); the watch re-check lapses it to
  `needs_recheck` with a notice, and it is never an access rule. Every grant,
  member, owner, source, archive, model, price, control and setting change is
  one insert into `audit_events` (`services/audit.record`), append-only by
  trigger like `usage_daily`, read at `GET /audit` / MCP `list_audit_events`
  and exported capped at 50,000 rows. An https `security.entra.tenant_id` is a
  generic OIDC issuer read by discovery. `tests/test_team_ready.py`.
  **Offboarding** (`security/offboarding.py`, `services/offboarding.py`;
  `/access/disabled*`, `/access/sessions`, MCP `offboarding`, Admin → Access).
  A disabled person is an `access_grants` row of kind `disabled`: the request
  guard refuses them before any grant, sign-in refuses them, and every
  session, key and MCP token they held is revoked at once (re-enabling
  brings none back; the identity cache is cleared when the disabled set
  moves). Nobody disables themself, and only an operator admin disables a
  pinned admin. The SCIM sync withdraws users marked `active: false`
  (`idp.disable_inactive_users`) and restores only its own rows;
  `entra.account_check_minutes` asks Graph for `accountEnabled` (needs
  `User.Read.All`), and a failed read withdraws nobody. Sessions default to
  8 hours with a 60-minute idle limit; an Admin may only shorten them
  (`region_settings` section `session_policy`). A team space member may be
  `group:<name>`, admitted through the caller's groups.
  `tests/test_offboarding.py`.

- **A sensitive content guard sits on the one path into the index**
  (`security/content_guard.py`, `sync/content_guard_pass.py`,
  `services/content_guard.py`, tables in `persistence/guard_tables.py`;
  `/guard/*`, MCP `set_guard_policy` / `list_sensitive_findings` /
  `resolve_finding` / `scan_for_sensitive_content`, Admin -> Content guard;
  `docs/how-to/content-guard.md`). It runs in `SyncEngine._sync_source`
  after parse and before chunks, vectors and graph, so every door is
  covered and an unchanged file (skipped by sha256) is never rescanned.
  Secrets and identifiers are masked as `[masked:<detector>]` and can never
  be `allow`; contact and personal details are allowed and recorded; custom
  patterns hold. A finding stores a salted hash, never the value. A
  connector may declare `content_guard_exception = "business_contact"`
  (GTM does): company emails (not free-mail) and phones are kept there,
  recorded with the exception, and secrets are still masked. Policy is a
  per-KB setting scope (`content_guard`); every change is audited, a
  weakening twice. A masked document's file is never served (`read_document`
  gives the masked chunks, raw refused, exports masked). Off on the
  standalone table, on in pheasant-kb. Patterns open with the character
  they must start with and check the preceding one by lookbehind, which is
  2-9x faster than a leading lookbehind and matches the same text (~7 MB/s).
  `tests/test_content_guard.py`.
- **Building a virtual knowledge base needs Contributor**
  (`security.authorization.require_builder`, called by
  `services.fluid.building_context`, `builder_models.remove` and task
  promotion, so HTTP, MCP and the agent agree). The local account's own
  sign-in (`local_session`) is the one exception; a key it makes is not. A
  route must let `PermissionDenied` through: it is a `ValueError`, and
  catching it as one reported a 403 as a 400. The UI's `knowledge.build` is
  derived in `state/permissions.tsx`, never a server permission.
  `tests/test_builder_models.py`.
- **Access is granted inside the region** (`security.entra.delegated_access`;
  `services/access.py`, `persistence/access_grants.py`, table `access_grants`;
  `/access*`, MCP `list_access` / `grant_access` / `revoke_access` /
  `connect_organization` / `disconnect_organization`). An Admin grants any
  role, a Contributor grants Contributor or Reader in their own organization, a
  Reader grants nothing and sees nothing; nobody changes their own access, and
  changing a grant counts as removing the old one. The ceiling is read off the
  caller's *permissions* (`security.manage` / `settings.manage`), not a new
  permission string: adding one would have mislabelled every credential issued
  before it. `IdentityService._current_grant` takes the higher of
  `role_assignments` (the operator's admins, not changeable at runtime) and the
  grant, from a per-process snapshot re-read at most every 15 s, so a warm
  request reads no table (`tests/test_delegated_access.py` holds that). A grant
  by sign-in name binds to the object id that first proves it. Token role
  claims are not consulted in this mode.
- **Several sign-in providers are several homes** (`security.entra.other_providers`,
  `EntraSettings.home_tenants` / `pinned`; `identity_delegation.sign_in_options`).
  Compare against `home_tenants()`, never `entra.tenant_id`, for "is this one of
  ours", and look a pinned role up by (tenant, subject). An address means nothing
  without its provider. `tests/test_sign_in_providers.py`.
- **A customer's Entra tenant is connected, not configured.** A row of kind
  `org`; its tokens are verified against *its* keys and issuer
  (`identity_delegation._verifier_for`), a sign-in names it
  (`/auth/login?org=`, else `/auth/choose`, which MCP's authorize also gets),
  and a sign-in sent to one tenant accepts that tenant's identity token only.
  The app registration must be multi-tenant; a tenant nobody connected is
  refused whatever its token says.
- **Models are a catalog** (`config/models.py`, `services/models.py`; `GET
  /models`, MCP `list_models`). `model` / `decision_model` on a question pick
  from `models.chat` / `models.decisions`; `models.config_for` returns a
  shallow copy of the config with `assistant` replaced, so no workflow knows a
  model was picked, and settings tuned for the configured model
  (`reasoning_effort`, `grader_model`) are not carried to another. Each entry
  is a wire and an address: Claude on Foundry is `provider: anthropic` at
  `<resource>/anthropic`. A Foundry entry with no key is called with the
  managed identity (`chat.resolve_provider`), as embeddings and judgements
  already were. Empty catalog: `config_for` returns the config it was given.
- **A model switch builds beside the index in service**
  (`search/embedding_spaces.py`, `persistence/embedding_space_tables.py`:
  `embedding_spaces`, `embedding_pointer`; `vector_store.side_by_side`, on).
  The pointer row is the serving model; `level` reconciles the new space to the
  chunk rows as sets, `check` compares it, and `_cut_over` moves the pointer
  fenced by its generation. A searcher pins its embedder and store together.
  The previous space is kept `keep_previous_hours` (72) and reused on a switch
  back. No pointer, or a width that disagrees: the older replace-in-place path.
  `tests/test_embedding_spaces.py`.
- **A region can run on a login that changes no table**
  (`storage.manage_schema: false`; `deployment/schema_commands.py`,
  `persistence/schema_check.py`, `persistence/runtime_role.py`). `python -m
  pheasant.deployment.database migrate | grant-runtime ROLE | add-company ID`
  run as the owner; a service only verifies and refuses (`SchemaNotReady`).
  Migrations take `lock_timeout` and retry. A table created on first use goes
  through `persistence/lazy_tables.py`, or the runtime login fails on it.
  `tests/test_database_roles.py`.
- **What was tested is written down** (`docs/compatibility.md`,
  `docs/scale-report.md`, `docs/pheasant-kb/profiles.md`;
  `deployment/compatibility.py` checks a live database and broker).
  Transaction pooling fails: a time limit set on one server session reaches
  another request (`scripts/qualify_pooler.py`). `scripts/offline_bundle.py`
  signs an install bundle, `scripts/offline_drill.py` installs, upgrades, mixes
  versions, rolls back and restores it with no route out.
- **One embedding model at a time, switched by an Admin**
  (`search/embedding_selection.py`; `PUT /models/embedding`, MCP
  `select_embedding_model`). The choice is a `region_settings` row every
  process applies when its engine is built and follows on a 30 s limit; before
  a sync writes a vector, `ensure_space` re-embeds every stored chunk under the
  `__embeddings__` lease if the store is in another model's space. "Has this
  stack moved?" compares the *running* embedder with the selection rather than
  remembering what was applied: the first version remembered, and the indexer
  noticing first left the same process's searcher embedding queries with the
  old model. `tests/test_model_catalog.py`.
- **Usage is totals, counted where it happens** (`observability.usage`;
  `telemetry/usage.py`, `persistence/usage_ledger.py`, table `usage_daily`;
  `GET /usage`, MCP `get_usage`). Every reported model call is counted at the
  one place its wire reads the provider's `usage` (`providers._record_usage`,
  the embedding client), an answer or search with its duration in a fixed
  histogram, each attributed to the verified caller and to a surface
  (`telemetry/surface.py`: ui, api, mcp, cli, a2a, internal, gtm,
  indexing -- one vocabulary for the ledger's `modality` and the meter's
  channel). `observe()` sets the channel for the call it records (and
  `telemetry/job_rows` for a job's or a stream's child row, with a fresh span);
  the HTTP middleware and the MCP wrapper set it even with the ledger off; and
  every background entry point sets its own (the sync engine and scheduler
  `indexing`, `keep_warm` `internal`, `cli.main` `cli`). Anything metered with
  none is `unattributed` and counted. In memory, flushed as one
  additive upsert at most every 30 s (and on shutdown and before a read): no
  write on a request, and two replicas flushing one key both land. Stored
  input is always the part *not* served from cache, because OpenAI's figure
  contains its cached tokens and Anthropic's does not. Cost is tokens times
  prices the operator *stated* in the catalog; a model with none is named, and
  cost is withheld from an Admin a customer granted (`usage.is_operator`).
  The engine binds the meter, so a sync child's embeddings count too.
  `tests/test_usage_metering.py`.
- **The traces behind the totals are read when asked** (`services/usage_traces.py`;
  `GET /usage/sessions[/{session}[/export]]`, `/usage/traces/export`, MCP
  `list_usage_sessions` / `get_usage_session`; the Usage tab's drill-down,
  `ui/src/admin/TraceExplorer.tsx`). The interaction ledger is the index: an
  answer annotates its row (`annotate_answer`: models, route, routing outcome,
  tokens, steps; the UI's `conversation_id` as the session), `observe()` adds
  the caller's organization as usage keys it, and the exported span carries
  the models (never the person). A stream's answer is a child row of the
  request's trace, annotated there, because the request's row is already
  handed to the buffer (`event.handed_over`). Sessions are grouped by
  conversation, a call by its trace, questions only unless `calls=all`
  (polling is ~98% of a live ledger); the person filter is `person`, because
  MCP rebinds any `principal` parameter to the caller; each level carries KQL naming its trace
  ids (`OperationId` in the App Insights tables) and a JSONL export. Nothing
  is materialized: the window is the depth, and `hot_retention_days` bounds
  it, said in `retention`. `tests/test_usage_traces.py`. A diagram asked for
  on its own (`services.assistant.visualize`) annotates its row the same way
  (`usage_traces.visual_trace` / `annotate_visual`: the request as
  `query_text`, the UI's `conversation_id`, model, tokens, steps), or the
  Questions view hid it. The Usage tab's measures leave as files through
  `services/usage_export.py` (`GET /usage/export`, MCP `export_usage`: a ZIP of
  CSVs or JSON, the month's spend included) and the traces through MCP
  `export_usage_traces` too (paged JSON lines). `tests/test_admin_exports.py`.
- **An Admin chooses the default models at runtime** (`models.set_defaults`,
  `models.effective`; `PUT /models/defaults`, MCP `set_default_models`, the
  Models tab's Make default). A `region_settings` row laid over the catalog
  per request; the catalog stays the deployment's, and an id it no longer
  lists is ignored.
- **Several knowledge bases are several regions with a directory**
  (`fleet.*`; `persistence/fleet_store.py`, `services/fleet.py`; `/fleet*`,
  MCP `list_fleet` / `create_knowledge_base` / `request_capacity` /
  `resolve_capacity_request`). The operator provisions *slots*; an Admin
  claims a free one (one conditional `UPDATE` whose `status='free'` the
  winner's write falsifies), becoming Admin of the new knowledge base, whose
  Contributors and Readers are its own. The claimed stack learns its admins
  from the directory (`identity_delegation._fleet_role`) and admits their
  tenant. No free slot is `FLEET_NO_CAPACITY` and a capacity *request*, a
  record the operator answers: nothing in pheasant provisions. Each stack
  mirrors its usage totals into the directory, which is how the operator
  reads the whole fleet at once. `tests/test_fleet.py`.
- **Several knowledge bases can also share one region** (`knowledge_bases.*`;
  `services/knowledge_bases.py`, `services/kb_scope.py`, `registry/kb_names.py`,
  table `knowledge_base_lifecycle`; `/knowledge-bases*`, MCP
  `create_knowledge_base` with `placement: pool`, `manage_knowledge_base`,
  `list_knowledge_bases(overview=)`; the top bar's switcher and Admin →
  Knowledge bases). A pooled knowledge base is a row, not a stack: its sources
  are `<kb>~<name>` (shown as `<name>`), and every service reads its knowledge
  base through `ServiceContext.knowledge_base`, which resolves an argument,
  then the request's binding (`/k/<kb>/` prefix or `X-Pheasant-Knowledge-Base`,
  bound by `api/knowledge_base_routes.KnowledgeBaseBinding`), then the
  configured one. `kb_scope.scope` adds the knowledge base's sources to
  retrieval criteria; the configured knowledge base excludes pooled sources
  and is byte-identical while none exists. The graph views are scoped by
  `services/graph_views.GraphScope` (a pooled one sees its own sources, the
  configured one the rest and the sourceless shared nodes), and
  `/graph/diagnostics` is aggregate SQL on a row graph, kept per published
  generation and scope; `/graph/export/*` and a `/taxonomy` naming no source
  are refused for a pooled one (`KNOWLEDGE_BASE_SCOPE_UNSUPPORTED`). Short-lived ones expire to `archived` and a removal purges after
  `purge_grace_hours`, both on the scheduler beat through the region's own
  source removal. Isolation is query scope, not row-level security, so the
  knowledge bases of one region are one trust domain. MCP has a URL per
  scope (`mcp_server/kb_endpoints.py`): `/k/<kb>/mcp` fills `knowledge_base`
  in and refuses another (`KNOWLEDGE_BASE_NOT_SERVED_HERE`), `/mcp/workspace`
  (`?kb=a,b` for a selection) makes a tool that acts on one name it
  (`KNOWLEDGE_BASE_REQUIRED`), and `initialize`'s instructions say which;
  `/mcp` is unchanged. On a workspace or selection URL a search that names
  no knowledge base spans them all in one retrieval
  (`services/workspace_search.py`, HTTP `knowledge_bases` on `/search`): it
  over-fetches `max_results` x3 (at most 100), holds each knowledge base a
  `ceil(max_results / n)` share in rank order, tags every hit
  `knowledge_base`, and reads no live sources. Over stdio,
  `pheasant mcp --knowledge-base <kb>` or `--workspace [a,b]` pins the same
  scope (`kb_endpoints.pinned`), and `client-config` writes it. The agent
  profile adds watches, saved artifacts and quality to its core tools.
  `tests/test_mcp_profiles.py`.
  `tests/test_pooled_knowledge_bases.py`, `docs/how-to/knowledge-bases.md`.
- **A knowledge base leaves as one signed file and opens through a normal sync**
  (`packs/`, `services/packs.py`, `pack_open.py`, `pack_scope.py`,
  `pack_attach.py`, `portability.py`; `docs/how-to/knowledge-packs.md`,
  `docs/how-to/serve-a-knowledge-base.md`). A pack holds parsed documents, passages
  and vectors, never graph rows, so the guard, limits, fence and graph run
  here on what arrives. `portability.rule_for` is the one answer to "may this
  source leave" (`sources[].sharing`); a composition is judged part by part
  and never sends its rules. Vectors are used only when 16 test sentences
  embed the same here (`packs/probe.py`); until a knowledge base has its own,
  results carry `coverage` and a passage is not ranked down for lacking one.
  An attached copy removes nothing on its first sync without a yes
  (`sync/attached.py`). Mount and subscribe (`pack_follow.py`,
  `pack_updates.py`, `pack_publish.py`, `packs/versions.py`) are read-only and
  switch versions in one transaction inside the pack's own sync
  (`sync/pack_switch.py`): downloads and checks happen before it, so a failure
  leaves the old version answering. A redaction (`pack_redact.py`) rewrites
  every kept version and is applied even when updates are manual. A pack
  keeping its own model has its own index (`search/pack_index.py`), and
  nothing writes its chunks to the region's (`VectorIndexer.hold(apart=True)`).
  Merge is not built. `tests/test_packs.py`,
  `tests/test_composed_packs.py`, `tests/test_pack_updates.py`,
  `tests/test_composed_pack_updates.py`.
- **A served knowledge base is asked, never opened** (`services/served_gate.py`,
  `served_projection.py`, `served_limits.py`, `served_grants.py` on the serving
  side; `served_links.py`, `served.py`, `served_answer.py` on the asking one;
  tables in `persistence/served_tables.py`; `/knowledge-bases/{id}/grants*`, MCP
  `manage_knowledge_base`; `docs/how-to/serve-a-knowledge-base.md`).
  `served_gate.cross` is the one crossing: it reads the grant fresh, binds the
  serving workspace with no role, searches only the granted sources (no graph,
  live, web or past), and returns records built from `projection.FIELDS`, never
  a filtered internal hit. It runs on its own pool thread, so no transaction
  names both workspaces, and a test fails if that path imports the vault, a
  connector or the live arm. The asking side sends one text per turn, the
  person's own words through `security/egress`, before anything is planned.
  `kb_scope.resolve` refuses a link, so a new operation is closed to one until
  it asks for it. Confirming and widening need a signed-in person
  (`signed_in`). Only within one region so far. `tests/test_serving.py`,
  `tests/test_serving_composed.py`, `tests/test_serving_edges.py`.
- **A pooled knowledge base pays for what it holds, and searches only its own
  vectors** (`search/vector_scope.py`, `search/vector_resident.py`,
  `search/embedding_reuse.py`, `search/vector_location.py`,
  `services/kb_storage.py`; `docs/how-to/vector-storage.md`). A scoped search
  filters before the top-k (LanceDB `prefilter` over a bitmap index on
  `source_id`, a per-source mask in a resident table), so a small knowledge
  base is no longer cut from a shared top-k. `resident_dtype: int8` holds a
  third of the bytes and re-ranks `k x resident_rescore` candidates on float32.
  A chunk whose text is already embedded copies that vector
  (`embeddings.reuse_vectors`, `reused_vectors` in sync details).
  `storage.keep_tsvector_index: false` drops the GIN under pg_textsearch, and
  long text is lz4 (derived index markers). `vector_store.uri` puts tables in
  Blob (`deploy/terraform/azure-storage`, identity only, no keys). The
  overview's `storage` block is per knowledge base; `knowledge_bases.pooled_limit_gb`
  is each pooled one's own size limit. Not built: round-robin claiming between
  knowledge bases (JetStream counts a held-back delivery as an attempt) and
  per-pooled-kb model cost (the spend limit reads the stack's ledger).
  `tests/test_vector_scope.py`, `tests/test_embedding_reuse.py`,
  `tests/test_storage_savings.py`.
- **What one company cannot reach on a shared region**
  (`security/operations.py`, `persistence/job_scope.py`,
  `services/config_view.py`, `connections/refresh.py`). A person of a company
  is refused (`OPERATOR_REQUIRED`) every operation that changes something all
  companies share: `REGION_HTTP` and `REGION_MCP` are that list, and both
  adapters ask it. Audit rows are stamped with the workspace that acted
  (`@operator` for the pool; older rows have none and only an operator reads
  them), jobs carry their workspace and starter, and `GET /config` gives a
  company only the settings that affect it. A directory that cannot be read is
  `503 WORKSPACE_DIRECTORY_UNAVAILABLE`, never the default company. A
  connector's credential comes from the company that owns the source
  (`connections.for_source`), with no environment fallback for a customer; an
  OAuth return is claimed once, lands in the company that started it, and
  rechecks its starter; a renewal is claimed in the database so replicas spend
  one refresh token. `tests/test_company_boundary.py` calls every GET route as
  the other company's Admin; a new route is covered without being added.
- **A region can be held to its own network** (`security/destinations.py`,
  `config/outbound.py`; `pheasant egress`, `security.outbound`). `listed`
  refuses to start with an outside address configured and refuses such a call
  in the process (an audit hook over Python sockets; native code and children
  are the network's job). `deploy/compose/self-hosted.yaml` is the profile and
  `docker-compose.self-hosted.yml` the network with no route out. Backups can
  be encrypted (`PHEASANT_BACKUP_PASSPHRASE`) and restore compares row counts.
  `tests/test_self_hosted_profile.py`, `docs/pheasant-kb/self-hosted.md`.
- **Companies are workspaces, isolated by the database**
  (`persistence/workspace_scope.py`, `persistence/workspace_rls.py`,
  `services/workspaces.py`, `api/workspace_binding.py`; `/workspaces*`, MCP
  `workspaces`; `docs/how-to/workspaces.md`). `storage.row_security`
  (pheasant-kb on, standalone off) adds `workspace_id`/`kb_id` to every
  content, sync and settings table and `FORCE ROW LEVEL SECURITY` keyed on
  a per-transaction `pheasant.workspace_id`, sent by `pg_driver` in the same
  round trip as a transaction's first statement, with the app as the
  non-owner application role (`workspace_scope.APP_ROLE`). Unbound (background work, an operator
  admin) is the pool, `*`, which reads everything; `''` reads nothing, which
  is what a request from a tenant bound to no workspace, or a suspended one,
  gets. One Entra tenant binds one workspace (`group:organization` is that
  tenant only); the default workspace is `config.knowledge_base_id`, so a
  one-workspace region is unchanged. `chunks_fts` is list-partitioned per
  workspace and BM25 always scans a partition with its *own* index
  (`pg_textsearch.scan_targets`): `<@>` against the partitioned parent's
  index scores 0 when the planner seq-scans a partition, which a test found
  after `ANALYZE`. The text and graph arms push a multi-source scope into
  their queries (`criteria.arm_scope`). Index subjects are
  `<subject>.w.<token>.p.NNN` outside the default workspace and claims and
  lanes rotate workspaces, then knowledge bases (`LaneScheduler._fair`);
  search admission is `search/fair_admission.py`. Shared-machinery settings
  (controls, prices, embedding model, cadence, session policy) are the
  operator-only `pool` scope (`setting_scopes.POOL`). `usage_daily` carries
  `workspace_id` with searches, chunks indexed and chunks stored meters; a
  fleet places workspaces fill-first (`fleet.unit_capacity`, 80).
  `tests/test_workspace_isolation.py`, `tests/test_workspace_tenants.py`.
- **Work that runs by itself is bounded before it exists**
  (`docs/how-to/agent-safeguards.md`; `config/agents.py`, off). Only the
  always-on extension starts a worker. *Spending:* every priced call sets its most aside against every
  limit in one transaction before it is sent (`telemetry/spend_hold.hold`,
  `persistence/spend_book.py`), then settles; an unclear outcome counts as its
  most, and an unreachable database is no call. A new paid call needs a
  `hold(...)` around it. *Events:* a document write records `change_events` in
  its own transaction with its cause (`persistence/change_events.py`). *Jobs:*
  `persistence/run_store.py` and `services/run_engine.py` make one job per
  trigger, person and version, claimed by epoch; pause is read before every
  call, save and send (`telemetry/run_scope.py`); an approval is bound to a
  version and an unclear send is never repeated. `tests/test_agent_runs.py`
  holds RUN-1 to RUN-11 with `tests/test_spend_reservations.py`,
  `tests/test_change_events.py` and `tests/test_watched_questions.py`.
- **An operator holds a kill switch and a monthly spend limit**
  (`telemetry/spend.py`, `services/region_controls.py`, `region_settings`
  section `region_controls`; `GET`/`PUT /region/controls`, MCP
  `get_region_controls` / `set_region_controls`, the Admin page's Controls tab).
  Changing either is an *operator admin's* (`usage.is_operator`: the shared
  token, or an Admin pinned in `role_assignments`), not a granted Admin's
  (`OPERATOR_REQUIRED`). The switch is enforced in `api/auth.py`'s guard after
  the identity is bound: everyone else gets `403 ACCESS_SUSPENDED` within
  `CONTROLS_TTL_SECONDS` (5) on every replica. The limit (default
  `models.monthly_spend_limit: 500`, per calendar month UTC, per knowledge
  base) costs `usage_daily` plus this process's unflushed meter rows at the
  catalog's prices; `providers.note_model_call` and the embedding client's
  `_post_with_retry` refuse each call past it (`SPEND_LIMIT_REACHED`, 402),
  `services.assistant.admit` refuses an answer before it starts, and
  `sync/limits.blocks` skips a growing sync that would embed, beside the size
  limit. The guard binds with the meter (`METER.bind_for`), so it exists in
  every process that builds an engine. What it reads is append-only in the
  database (`usage_ledger.protect`, run from `migrate_derived_indexes` every
  boot and by the fleet directory): triggers refuse `DELETE`, `TRUNCATE` and an
  `UPDATE` that lowers a count or changes a key, and a dropped trigger comes
  back on the next start. A flush the database refuses requeues exactly the
  rows it did not write (`usage_ledger.PartialWrite`), and a test fails if any
  statement in the tree deletes or updates `usage_daily`.
  `tests/test_region_controls.py`. **Cost is fixed when a call is made**:
  `METER.model_call` prices it with `spend.GUARD.call_micros` (the catalog's
  price, or an operator's runtime override, `services/model_prices.py`,
  `region_settings` section `model_prices`, with a change history) and the
  cost rides with its tokens into `usage_daily.cost_micros`. Reports, the
  limit and the fleet read the stored cost; current prices only price a row
  never written since costs were stored, which the first write to it
  (`usage_ledger._FROZEN`, in the upsert) or the first start
  (`GUARD.freeze_history`, marker `usage_cost_frozen_v1`) prices once. The
  trigger lets a cost be set where there was none, never lowered or cleared.
  `GET`/`PUT /models/prices`, MCP `get_model_prices` / `set_model_prices`, the
  Models tab's Prices. `tests/test_model_prices.py`.
- **A knowledge base can have a size limit, and one check holds it**
  (`storage.knowledge_base_limit_gb`, unset by default;
  `persistence/size_limit.py`, `services/size_guard.py`). The measure is
  indexed content (`SUM(artifacts.size_bytes)`), not bytes on disk: Postgres
  keeps a deleted row's space, so a disk limit could be reached and never
  left. At it, `SyncEngine._sync_source` skips `incremental` and `full`
  (`reason: knowledge base full`; skipped, so a queued task finishes rather
  than retrying), which is the one place every way of starting a sync passes;
  `submit` and quick add refuse with `KNOWLEDGE_BASE_FULL` (507) and say to
  remove content or file a `storage` capacity request. Nothing is evicted. It
  is not `storage.max_state_size_gb`, the snapshot-history cap the first cut
  of the usage page reported as the limit. `tests/test_knowledge_base_limit.py`.
- **The Admin page is the same services again** (`ui/src/pages/AdminPage.tsx`,
  `ui/src/admin/`), in seven areas. **Every setting is one `Item` in
  `services/setting_catalog.py`** (name, sentence, page, kind, who, common
  words), read and written by `services/admin_settings.py` through the
  section's own update function: `GET`/`PUT /admin/settings`, MCP
  `admin_settings`, `ui/src/admin/SettingsList.tsx`. A new field in a
  section's `CHANGEABLE` owes an `Item`, and a page holds at most 15
  (`tests/test_admin_settings.py`). `services/admin_needs.py` says what waits
  for an Admin. Extension `adminTabs` sit under Apps; old `?tab=` ids still
  open their page (`settle` in `settingsModel.ts`). What an agent may do and
  session locks need `security.manage`; other settings keep their own rule.
  `docs/how-to/admin-settings.md`.
- **Telemetry is visible where it is configured** (`telemetry/destinations.py`,
  `services/telemetry_status.py`; `GET /telemetry`, `POST /telemetry/test`, MCP
  `get_telemetry_status` / `test_telemetry_destination`, Admin → Telemetry).
  Each destination (Prometheus, stdout spans, OTLP, Application Insights) says
  whether it is connected on the process that answered, and Application
  Insights counts as connected through Container Apps' managed agent, which
  holds the connection string on the environment and injects only
  `OTEL_EXPORTER_OTLP_*`: keying off `APPLICATIONINSIGHTS_CONNECTION_STRING`
  alone called every documented Azure region "not configured". Addresses and
  tests are an operator admin's. Extensions add a row through
  `Extension.telemetry`; extensions such as GTM can keep their own Admin tabs,
  emit SDK spans (`pheasant.gtm.step` /
  `.refresh` / `.describe`), `pheasant_<id>_*` metrics, and count model calls
  under their own usage channel (`gtm`), which Usage → By surface
  shows. **Their cost is the region's arithmetic, never theirs**:
  `services.usage.channel_cost` is the Usage tab's own summing (shared
  `_blank`/`_add`, stored costs, operator-only money) over one channel, and the
  Telemetry tab attaches it to every extension row; a run's own figure comes
  from `telemetry.usage.tally()`, which the meter feeds beside `answer_spend`
  (nested tallies all count), stored where the run's owner cannot read it
  (GTM's checkpoint `cost`), and drawn by
  `ui/src/admin/CostSummary.tsx`. `tests/test_admin_telemetry.py`.

**A knowledge base can be an A2A agent, and ask others** (`a2a/` the wire,
`services/a2a_*`, `api/a2a_routes.py`, `api/agent_routes.py`,
`federation/a2a_agent.py`; tables `a2a_*`; `/a2a/*`, `/agents*`, MCP `agents`,
Admin -> Agents). Publishing is one row per knowledge base, off by default,
never for a private one, and withdrawn when it turns private. One operation
serves JSON-RPC and HTTP+JSON, 1.0 and (no version header) 0.3. A task is rows
(`a2a_tasks`, `a2a_events`) run in the API process by a bounded pool, answered
by `services.assistant.answer` with live sources, web and chat commands off, so
a remote caller reaches the index only; an agent the caller may not open is the
same 404 as an unknown one. A remote agent is a live source with adapter `a2a`:
its card passes `a2a/card_check.py` and a judge with no tools
(`assistant/card_judge.py`) or is held for the owner, the question passes the
content guard, and it is asked once per answer. Push webhooks resolve and pin a
public address on every delivery (`security/pinned_http.py`).
`tests/test_a2a_*.py`, `docs/how-to/agents-a2a.md`.

**Every cited passage can be opened where it is**
(`assistant/citation_targets.py`). A passage reached through the graph arm is
cited by its chunk *node* and carried neither `chunk_id` nor `relative_path`,
so its chip opened nothing and switched the panel off the document the reader
had open. `locate` fills both from the chunk's stable id, on the finished
answer only, so nothing retrieved or ranked moves. Found by clicking each chip
of one answer in a browser: the first worked, the next two did not.
`tests/test_citation_targets.py`.

### Retrieval telemetry

Two signals, split by cost, because the tuning plane's stage attribution only
exists inside a *replay* — which left production retrieval with a duration
histogram and a counter, neither able to name a stage.

- **Always on: counters.** `pheasant_retrieval_arm_total{arm,outcome}`,
  `_arm_candidates`, `_filtered_total{filter,arm}`,
  `_fusion_contributions_total{arms}`, `_fusion_depth`, `_truncated_total`,
  and `_empty_total{stage}` — the live version of the stage histogram — and
  `_lexical_total{index,path}`, which mechanism ranked the text arm. An
  in-memory increment per search; **no database write reaches the request
  path**, which is the rule the observation plane's hot tier exists to keep.
  `empty` and `failed` are separate arm outcomes because "the vector index is
  down" and "it has nothing for this query" call for opposite responses.
- **Sampled: the stage digest.** `observability.interactions.stage_sample_rate`
  attaches a compact per-stage summary to a fraction of ledger rows —
  including the bundle the search ranked under, which is what lets a stage
  regression be traced to the configuration change that caused it. It
  annotates the row the handler is *already* writing rather than writing one
  of its own. Sampling is deterministic on the trace id (hashed whole, see the
  traps), so every hop of a call agrees and the sampled set can be joined.
- **`tuning.health` reads those digests** into per-stage rates with
  denominators, classified `structural`: it says what the pipeline did, never
  whether an answer was correct, because nobody judged those queries. Its
  honest use is a change detector — an empty rate that moves after an apply is
  a fact about the bundle, without waiting for a batch. Below
  `MINIMUM_SAMPLES` it publishes nothing rather than a rate over four
  searches, and it reports when its window spans two configurations rather
  than averaging across the change somebody is looking for.

### The default deployment: pheasant-kb

`compose.yaml` at the root is the flagship and the reference the primary docs
(`docs/pheasant-kb/`) are written against: `api`, `graph`, `indexer`,
`worker` ×4, `logger`, Postgres 17 + pg_textsearch and NATS, configured by
`deploy/compose/pheasant-kb.yaml` (generated from
`answers/pheasant-kb.json`; it was `pheasant-lab` until renamed, and an
existing lab keeps its volumes with `COMPOSE_PROJECT_NAME=pheasant-lab`).
Three things make it one line. **Tokens are generated, not asked for:**
`secrets-init` runs `deploy/compose/init-secrets.sh`, which writes the four
tokens into `pheasant-secrets` (an `.env` value wins, a stored one is kept,
otherwise random) and the worker token alone into `pheasant-worker-secret`, so
a worker never mounts the others; every tier reads its token through the
entrypoint's `NAME_FILE` convention (`load_file_secrets`). **Every size is a
variable** (`PHEASANT_<SERVICE>_MEMORY`/`_CPUS`, `PHEASANT_WORKERS`,
`PHEASANT_WORKER_THREADS`) defaulting to the measured lab values, so scaling
is an `.env` edit; `docs/pheasant-kb/scale.md` maps each to its metric.
**The logger is not behind a profile**, because the config turns the
observation queue on and nothing else drains it. Host folders mount under
`/data` (allow-listed): the api mounts `/workspace` read-only, and Docker
cannot create a mountpoint inside a read-only volume (measured). **Backups
are one command:** `backup`/`restore` (profile `tools`) run
`deploy/compose/backup.sh`/`restore.sh` in the Postgres image, so pg_dump
matches the server, and copy the database, `/state`, `/memory` (a 1.x
stack's `agent-memory` records) and the tokens as one checksummed folder;
restore refuses running services and populated targets without `--force`,
and keeps what it replaces (rule 2). **A public address is an overlay**
(`docker-compose.public.yml`, docs/how-to/public-address.md): Tailscale Funnel
reaches an nginx `gateway`, never the api, on a network without the database.
The gateway rewrites `Host` to `localhost:8765` because `/mcp` refuses a host
it was not configured with, and must keep setting the `X-Forwarded-*` headers,
since those are what make `local_request` refuse the local account to a caller
whose `Host` now says localhost; `public-check` holds the address back until an
unkeyed request gets 401 through it. Images: pheasant from GHCR
(published by `container.yml` on every green merge to main, which then
rewrites `compose.yaml`'s pin), Postgres and NATS from Docker Hub.
`docker-compose.scale.yml` + `fleet.yaml` stay as the generic fleet the CI
smoke tests run; do not grow a third copy of the topology. **Its config is
also the code's default** (rule 7): `config/flagship.py` lays
`FLAGSHIP_DEFAULTS` under every `model_validate` unless the config or
`PHEASANT_DEFAULTS` says `standalone`, records the resolved table on
`pheasant.defaults` so a dump reloads on it, and the layered loader picks the
file's table *before* dumping a base (a standalone file over a flagship dump
inherited every flagship value). `docs/configuration.md`'s defaults table is
generated (`defaults_table()`) and tested. A test or script that builds its
own region names `defaults: standalone`; the benchmarks do.

### Scale

pheasant-kb is already split by role. Four independent axes:

| Axis | Mechanism | Scales on |
|---|---|---|
| Request traffic | `serve --role api` replicas; publish instead of index | CPU / RPS |
| Ingest throughput | `--role indexer` claiming from a durable queue, `--role worker` preparing | `pheasant_index_queue_depth` |
| Corpus size | `pheasant shard plan` packs **whole sources** per region | graph nodes |
| Observation volume | `--role logger` draining its **own** JetStream stream, never the index queue's | `pheasant_log_queue_depth` |

Queued work has one fenced owner per partition. Live indexers divide 256
partitions (240–255 reserved), and only members holding none are standbys.
Graph commits still serialize per KB. What 35.10 changed is where that ceiling sits:
publishing a generation used to cost O(total graph) per commit, so the ceiling
moved down as the corpus grew. With the graph in rows a commit costs what the
change costs, and the third axis is a decision about the indexer's own working
set rather than about every replica's.

The state store is PostgreSQL and the queue is NATS JetStream, with no
alternative (rule 6); `sync.concurrency.worker_transport` is http|grpc
(pheasant-kb runs gRPC). On the standalone table the queue is off, so a sync
runs in-process; pheasant-kb turns it on. `storage.lexical_index` defaults to
`pg_textsearch`, which needs the extension preloaded, and every Postgres
pheasant ships is a server that has it; `tsvector` is the stock-Postgres way
out.

The fourth axis rises with **request traffic, not corpus churn**, which is why
it is a separate stream and a separate role rather than a `kind` on the index
queue: sharing it would put request-rate churn on the index claim path. Two things
it must keep true. **The request path only appends to a bounded ring** — a
ledger write per request puts a database write on the same Postgres the lexical
arm already contends on (`docs/architecture.md`'s measured bottleneck). **The
hot→cold roll never runs under `sync_lock`**, which the scheduler beat holds
across all its work; a multi-million-row Parquet write there stalls incremental
sync for every source. Under pressure the tier drops observations rather than
slowing a request, so formation thresholds count a stream thinned under load: a
busy region forms memory more slowly, not incorrectly.

Service-to-service traffic is durable by construction: pooled keep-alive
connections, batching, full-jitter retry honouring `Retry-After`, a per-endpoint
circuit breaker whose half-open slot admits one probe, failover to another
worker and then to **local preparation**, deadline propagation applied to the
live socket, content-addressed idempotency keys, and heartbeats that extend a
claim while the handler runs. Remote preparation is an *optimization*: no
arrangement of worker failures may change what a sync produces.

Serving durability: bounded request concurrency answering `429` +
`Retry-After` under saturation, and a SIGTERM drain that fails readiness and
keeps serving on a timer thread — never by sleeping on the event loop.

**Waking from zero is said, not suffered** (`deployment/wake_gate.py`,
`services/region_status.py`; `GET /region/status`, MCP `get_region_status`,
the web UI's banner). A region that scales to zero wakes on its first
request, and the api cannot start until its database accepts a login; for
that minute nothing listened on its port, so a page spun blank and an agent
hung to its own timeout. `python -m pheasant.deployment.wake_gate` holds the
port first: `/health` 200 (the platform routes to it at once),
`/region/status` in the api's own shape (`served_by: "wake_gate"`), a page
for a browser that opens the app once it answers, and 503 `REGION_WAKING`
with `Retry-After` for everything else; it exits when the database answers
and the server starts in its place. Once up, the api reports each part as
`waking` (silent within `WAKE_WINDOW_SECONDS` of start), `warming` (Postgres's
autoprewarm worker still loading) or `unavailable`, and the banner leaves
when everything is `ready`. `tests/test_region_status.py`.

**The fleet's invariants are refusals, not conventions** (`deployment/roles.py`,
one pass at startup). A serving role other than `all` refuses a bind other
machines can reach with neither `security.api_auth.token_env` resolving nor
`behind_authenticating_proxy` set — `all` is exempt so a one-process
development region starts with no configuration, but every tier binds
`0.0.0.0` by necessity and the bind address is not a control there. The
graph and worker tokens must not name one variable or resolve to one value:
two boundaries, and workers hold the second by necessity — and since the
landing service the same is true of *its* token, which is a write credential.
A `worker` refuses to hold a DSN, a model key, the IdP token, the graph token,
the landing token or a source list, and
`server.api.enabled: false` is *enforced* — such a process answers the probes,
`/metrics` and its own `/internal` routes and 404s the rest. `/internal/*` is
exempt from the API token structurally, because requiring it there would hand
every worker the region's front-door credential.

**Manual ingestion forwards rather than writing** (`ingestion/landing_service.py`,
`ingestion.landing_service_url`, default `None`). The drop zone, `ingest_submit`
and the readiness probe all land bytes in `<state_path>/uploads` before the
normal pipeline sees them — and every serving role mounts `/state` read-only,
because the indexer is the sole writer of committed state. So a process that
does not write committed state forwards the bytes to one that does, over an
authenticated `/internal/ingestion/land`, and the far side performs the
identical `LocalLandingZone` write. Deliberately the same shape as
`graph/query_service.py`, `force_local` escape included, because it is the same
idea as the graph boundary and a second mechanism for one idea is a thing this
codebase has paid for repeatedly. **There is still no second ingestion path**:
what crosses the network is the bytes. Receipts, source registration and the
sync request do *not* cross it — they are state-store writes, and the state
store in a fleet is Postgres, which a serving replica can already write. Only
the filesystem was ever the problem. Two refusals, split by what a caller
should do: `LANDING_ZONE_UNWRITABLE` (not retryable — an operator must change a
mount) and `LANDING_SERVICE_UNAVAILABLE` (retryable — the writer was down).

**A published sync is visible before it is claimed.** A sync requested where
nothing indexes answers `status: queued` and becomes a JetStream task, not a
job — and for as long as no indexer claimed it, every surface used to
show nothing at all, so a person saw a button that did nothing and an agent's
ingest barrier saw `still_accepted` hold for no stated reason.
`services/index_queue.py` names the interval (`GET /queue`, MCP
`get_index_queue`): each task is `awaiting_claim`, `retry_scheduled`,
`claimed`, `claim_lapsed` or `dead` where the backend can list them. JetStream
counts but does not list, so the answer is the depth with `listing:
"unavailable"`, never an empty list. The web UI's banner, jobs tray and Sources badge read it.

**The graph handoff is announced, and the poll is the backstop.** Each commit
publishes a content-addressed `generation_id` in the publication record and,
on the `nats` backend, announces it (core NATS pub/sub, one subject per kb —
fan-out, since every replica must reload). A dropped message costs one
`graph_refresh_seconds`, which is what lets the event path be at-most-once and
stateless; a broker-less region keeps exactly the poll it had. `/ready` publishes `loaded` beside
`published` so a stale replica is *detectable rather than inferred* (on
`/ready`, off the loop, because comparing them reads `/state` and `/health` is
the liveness probe that does no I/O — it carries `loaded` alone), and every
search response carries the generation that answered it.

**The single-writer ceiling is a metric, not prose.**
`pheasant_commit_authority_saturation` (`sync/saturation.py`) is the busy
fraction of a five-minute window on the process that owns the commit stream;
sustained above `SHARD_THRESHOLD` (0.8) means more workers will not help and
the region should be split. It publishes nothing below a minute of observed
wall time, and nothing at all on a process that is not the commit authority —
a confident zero from an api replica would read as headroom. `pheasant scan`
warns from the same measured coefficients before a corpus reaches it, and
`pheasant shard plan --emit` writes the second region's config, compose file
and secret stubs so acting on a split is a reviewed diff rather than a weekend
of copying.

`src/pheasant/capacity.py` is the single home for sizing coefficients so
`pheasant scan`, `pheasant shard plan` and the docs cannot disagree.

### Permissive engines: PostgreSQL driver, PDF reader, database image

**PostgreSQL is reached through `persistence/pg_driver.py`**: pg8000
(BSD-3-Clause) for the wire protocol and SQLAlchemy's `QueuePool` (MIT) for
pooling, the only module importing either. It parses the DSN itself (URL or
libpq `key=value`; an unsupported option is refused by name), maps `sslmode`
without weakening verification, sets TCP keepalives and `TCP_NODELAY` on its
own socket, and normalizes every failure into `pg_driver.Error` subclasses with
a `sqlstate` (`is_disconnect` and `transient_refusal` read those). Statements
go out in pheasant's compiled form (`Dialect.compile`: `?`/`:name` to `$n`,
literals untouched, so `%` is no longer escaped) with parameter types chosen
as psycopg chose them (an `int` the smallest integer type, a `str` untyped).
The pool's caller waits on a semaphore with its own deadline, so
`getconn(timeout=remaining)` bounds one request without changing another's;
a connection idle 30 s is pinged on checkout. pg8000 is pinned exactly
because the driver touches its internals (traps).

**PDFs are read by PDFium (`pypdfium2`, pinned) in `ingestion/pdf_pages.py`**
under one process-wide lock; prose is one bulk text call per page, and a math
page's glyphs and rules are rebuilt in MuPDF's shape (traps). EPUB is the
builtin reader under every provider. `pdf_reader_version()` names the PDFium
build, the wrapper and `ADAPTER_REVISION`, so a worker on another build is
refused, and `sync/fingerprint.document_text_pipeline()` puts the revision in
the fingerprint of every source that can hold a PDF or EPUB (its config admits
one, or `SyncEngine._holds_documents` finds one indexed): changing the reader
re-reads those once, recorded only after the pass succeeds. Test fixtures and
the benchmark corpus are written by `ingestion/pdf_write.py` (PDFium's editing
API, byte-deterministic), never by the indexing path. A math page reads
font, size and matrix once per text object; the builtin's object table
(`pdf_objects.PdfObject`) lexes an object only when it is read, finds
objects from each literal `obj` backwards rather than trying its header
pattern at every byte (16x), and parses a repeated ToUnicode CMap once:
lexing all ~6,000 objects of a paper to find a page's `/Widths` was most of
a math page's cost (`tests/test_pdf_object_table.py`). The equation
engine's band merge keeps each region's extent and the rule pass asks the
page grid for candidates. Text is byte-identical throughout; math-on real
papers read at 0.96x MuPDF's speed in half its RSS, and a PDF assembled from
other PDFs (every page its own copy of each font) at ~0.66x, because each
copy is a distinct font the builtin must read for its widths.

**The database image is `deploy/postgres`** (`ghcr.io/esatt10/pheasant-postgres`,
tag in `deploy/postgres/TAG`): the official PostgreSQL 17.11 image by digest
plus pg_textsearch 1.5.1 built from a checksummed tag, preloaded through the
conf sample, `C.UTF-8` clusters, the official data layout, and an entrypoint
that refuses to initialize an empty cluster beside a previous one (the upgrade
from the TimescaleDB image is a dump and restore; `deploy/postgres/README.md`).
CI builds it in each Postgres job; `container.yml` publishes it multi-arch,
immutably.

### Sandboxing

Third-party connector plugins can run under `connector.runtime: sandboxed`:
one wasmtime guest per instance with deterministic fuel metering, a
linear-memory cap, and a capability-scoped host-fetch pair. A guest declaring an
import the sandbox never wires fails to **load at all**. Two hot loops
(`resolve_cross_source_edges`, `_scan_edges`) have opt-in WASM accelerators that
fall back to pure Python on any error — acceleration is a performance path,
never a correctness dependency.

**Capture from anywhere** (`extensions/capture`, package pheasant_capture; `docs/how-to/capture.md`). A signed-in person saves a page with its note and highlights through `POST /captures` (`http.py`, `service.py`), the MV3 browser extension (`extensions/capture/browser`, built by `build.mjs`, node-tested under `browser/tests`, browser-tested in `tests/test_capture_browser.py`) or the MCP tools `capture_page` and `add_page`. Each save is one receipt and one document under `captures|added|trail|agents/<host>/`, keyed per person and URL within a knowledge base; highlights anchor in `highlights.py` and are cited as "your highlight" (`tests/test_capture_highlights.py`). Trail (`trail.py`, `gates.py`, `sessions.py`) keeps what passes four gates (rules, device, relevance, threshold), with per-person audited settings and deletes through the archive path (`tests/test_capture_surfaces.py`). `agent_log.py` logs agent searches and fetches idempotently (`POST /trail/agent-events`), and the `pheasant-kb` plugin (`extensions/capture/plugin/pheasant-kb`, hooks and skills) is checked by `tests/test_capture_plugin.py`. Private visibility is `services/private_visibility.py` and needs `storage.row_security` (`PRIVATE_NEEDS_ROW_SECURITY`); the extension signs in as `extension_oauth` with the pinned ids in `config/identity.py` and `security/extension_clients.py` (`tests/test_capture_api.py`). Benchmarks: `benchmarks/capture-benchmark.json` is run by `python -m pheasant_capture.benchmark --suite all --scale small`, which judges every target in its report and reports region suites as `not_run` without a region URL; `replay.py` scores the labelled two-week replay in `benchmarks/capture-replay-format.json`; `tests/test_capture_benchmark.py` runs each suite on a fake region. CI runs the browser tests in `mcp-app-browser` and the `capture-benchmarks` job.

---

## 6. Traps this codebase has already fallen into

Each of these cost real time. They are listed because the shape recurs.
Several name SQLite, the `local` queue or the graph file, which 2.0 removed;
they stay for the lesson, not as a description of the code.

- **Exa search and table loads (2026-12).** `ExaClient` runs its inner
  `outbound.call` under `bind(None)` because `WebArm` already charges each
  search to the answer's budget; binding again spends it twice. The table
  pilot's row-by-row `executemany` was its bottleneck; columns now load at once.

- **A new table reaches an existing Postgres region only through
  `_migrate_postgres`'s `required` map.** On Postgres the DDL is skipped
  whenever the schema-version marker matches and every table in `required`
  is present, so `CREATE TABLE IF NOT EXISTS` in `CORE_SCHEMA` never runs on
  an upgraded region. `archived_documents` shipped without its entry: every
  test passed (SQLite always replays the schema, and a fresh Postgres has no
  marker), and the lab fleet answered `/documents/archived` with
  `UndefinedTable` until it was added. Add a new table, or a newest column,
  to `required` in the same change.
- **An UNINDEXED FTS5 column in a `WHERE` clause is a full table scan.** A
  per-artifact `DELETE FROM chunks_fts WHERE artifact_id=?` made indexing
  O(N²); 8,000 files got 6.3× faster once it was skipped on full syncs. Treat
  the pattern as a smell.
- **Under Postgres READ COMMITTED only the *outer* `WHERE` is re-evaluated**
  after a blocking UPDATE's winner commits — not the subquery. The outer clause
  must be a predicate the winner's own write falsifies.
- **A declared FK a maintenance path deliberately violates is fine under
  SQLite and fatal under Postgres.** `memory_records` carried
  `FOREIGN KEY (artifact_id) REFERENCES artifacts(id)`; `delete_artifacts`/
  `delete_source_artifacts` delete the `artifacts` row while intentionally
  leaving the `memory_records` row (preserving earned `uses`/`salience`/
  `observations` — `replace_memory_records` rebuilds the row anyway).
  SQLite never enforces a declared FK (no `PRAGMA foreign_keys=ON`
  anywhere); Postgres enforces every one by default and aborted the whole
  transaction. Two siblings, found the same way: `PostgresBackend.statement()`
  discarded `cursor.rowcount`, so any caller reading it (`subsume_records`,
  `delete_artifacts`) raised `AttributeError`; and one `INSERT OR IGNORE`
  (SQLite-only) needed `INSERT … ON CONFLICT … DO NOTHING`, the portable
  form already used everywhere else in this file. None of the three
  surfaced in the offline suite; all three surfaced in one run against a
  real local Postgres server, first try (`tests/test_backend_parity.py`).
- **A dedup that reports success must dedup into something still reachable.**
  Memory reinforcement folded a write into whatever row carried its
  canonical key, answering `created=False` / `outcome="reinforced"` — "we
  already hold this". When that row was *superseded* or compaction-*demoted*
  it was true of the counter and false of the store: the assertion was
  unreachable through every default query while the caller believed it was
  recorded. `supersede_retention_days` widened the window from one scheduler
  beat to days, which is what turned a latent edge into a live one. The rule
  now: a fold only ever targets a record a default query can return —
  corrected claims become new records, demoted ones redirect through
  `subsumed_by` — and the fold's validity predicate is spelled *exactly* as
  `MemoryPolicy.sql_predicate` spells it, empty-string corner included.
- **A ratio derived from a public enum measures the enum, not the thing.**
  `pheasant_memory_reinforcement_ratio` was computed from
  `writes_total{outcome}`, but `outcome` is public API and deliberately does
  not distinguish "folded a paraphrase" (what reinforcement newly does) from
  "folded a byte-identical repeat" (free since long before it). With the
  feature *on*, exact repeats report `reinforced`, so the gauge counted the
  thing its own docstring said it excluded, and its test passed only by
  fabricating a state the default config cannot produce. A derived metric
  needs its own inputs at its own granularity, and its test needs the real
  write path.
- **A batch insert makes one bad row cost every good row beside it.** A
  queued batch of observations is written inside one transaction, so a single
  event carrying a null `trace_id` — a truncated spool line, a garbled
  payload — raised `IntegrityError` and rolled back the whole batch. The batch
  then nacked, retried, failed identically and dead-lettered: one bad line for
  hundreds of good observations. Validation has to happen *before* the
  statement (`InteractionEvent.is_writable`), because a rolled-back
  transaction cannot drop the one bad row and keep the rest. Found by a test
  written for the batch path, not by reading it.
- **Telemetry ids that are minted twice name two different calls.** The
  interaction ledger mints W3C trace/span ids itself, because they are a row's
  primary key and must exist without the `[otel]` extra. With the extra
  installed the SDK mints its own — so the row and the exported span
  disagreed, and an operator correlating a slow span in their collector to a
  ledger row found nothing, which is most of the reason to export spans at
  all. The span starts first now and the row adopts *its* ids. Caught by
  running against a real SDK, not by the offline suite, which had no opinion.
- **Progress that lives in a process disappears with the process.** An
  evaluation batch is minutes of work, and the first version put its progress
  in the in-memory job registry. That answers neither case that actually
  happens: a browser talking to an API replica that did not start the run, and
  a reader coming back after the container was restarted — where the row also
  said `running` forever, because nothing rewrites a row when a process is
  killed. Phase, counters and a heartbeat are columns now, reclamation runs at
  API boot and on the beat, and each (cohort, variant) replay is checkpointed
  as it finishes so a restart resumes. The same shape as `source_leases`, and
  for the same reason.
- **An index in `CORE_SCHEMA` that names a column a guarded ALTER adds runs
  first, and fails the whole migration.** `CREATE TABLE IF NOT EXISTS` no-ops
  against an existing table, so `idx_evaluation_runs_live` on
  `heartbeat_at` broke every `migrate()` over a `/state` written before that
  column existed — "no such column: heartbeat_at", on boot. It is created in
  `migrate()` after the ALTER now, exactly where `idx_memory_records_canon_key`
  already was for exactly this reason. Found by pointing the CLI at an older
  state directory, not by reading the code.
- **Two staleness clocks over one dead process will disagree, and the gap is
  a feature that lies.** A killed evaluation container releases nothing, so its
  run row *and* its `__evaluation__` lease row are both left behind — and they
  aged out on different windows: `evaluation.run_stale_seconds` for the run,
  `locks.SOURCE_STALE_SECONDS` (45s) for the lease. Set the first below the
  second — the CI region uses 20s so its smoke test need not wait out 90 — and
  the region reports a batch `interrupted`, which invites a resume and says so
  in the UI, then *skips* the resume because a lease nobody was holding claimed
  a live writer. The skip was not loud either: a skipped run carries no gates,
  and `all([])` is `True`, so it reported its gates passed — which
  `pheasant eval run` turns straight into an exit status. Reclamation frees the
  lease on its own evidence and in its own window now (the staleness test lives
  in the `DELETE`, so a legitimate successor survives), and `gates_passed`
  requires a non-empty gate list. Every in-process test killed a batch by
  *raising*, which unwinds the lease's `__exit__` and releases it, so the
  offline suite could not see this: it took a real `docker compose stop`.
- **A capacity coefficient nobody measures is a coefficient that rots.** The
  first two evaluation constants were guesses: seconds-per-replay was 2x over,
  and bytes-per-checkpoint 3x *under* — the dangerous direction, since that is
  the number deciding whether a volume fills mid-run.
  `python -m pheasant.evaluation.benchmark` runs a real batch and prints
  measured beside projected; CI publishes the diff. Same posture as
  `SECONDS_PER_1K_FILES`, which was a curve being quoted as a line until
  someone measured it at two scales.
- **A measurement derived from what a system chose to show measures its own
  confidence.** Mining "appeared at rank 1" out of the interaction ledger as a
  positive would produce a retrieval metric that improves whenever ranking gets
  more *confident*, regardless of whether it gets more correct — and every
  experiment run against it confirms itself. The ledger yields `served` only:
  polarity unknown, weight zero. Utility proof has to come from a surface where
  somebody said so. The same shape one level up: a replay that counted as a
  memory *use* would let the evaluation raise the salience of the records it is
  measuring, which is why the replay searcher is built with
  `usage_tracking=False`.
- **An inherited default that returns a constant is a defect waiting for its
  first caller.** `SqliteBackend` inherited `Backend.statement()`, whose own
  docstring said "nothing calls this default in practice" and which returned
  `rowcount=0` unconditionally. True while only `PostgresBackend` implemented
  it; a live defect the moment anything read that count on SQLite. Every lease
  and batch claim here turns on it (`UPDATE … WHERE status <> 'running'`), so
  the tuning plane's claim reported "I did not get it" on the default backend
  and worked correctly on Postgres — the mirror image of the three portability
  bugs above, and the worse direction, because the offline suite runs on
  SQLite. Found by a second `run_tuning` being refused as "already running"
  against a row that said `completed`.
- **An owner that identifies a *process* cannot arbitrate a race inside one.**
  `open_experiment` inserts `ON CONFLICT DO NOTHING` and reads the owner back
  to learn whether it won — sound only if the owner is unique per *attempt*.
  It was `host:pid`, which looks unique and is not: two threads in one replica
  share it, so both read their own name back and both concluded they had
  claimed the batch. The `__tuning__` lease did not separate them either,
  because `SourceLease` grants a lease its current holder already owns, which
  makes an in-process race indistinguishable from a re-entrant acquire. The
  shape is ordinary — a scheduled batch and a hand-started one live in the
  same process — and it produced two completed experiments where the design
  promises one. Owners carry a uuid now. Found by running three batches from
  three threads; every sequential test passed throughout.
- **A fixed temp filename is a collision waiting for a second writer.** Cold
  payloads were written to `<name>.partial` and renamed. Two batches racing
  wrote the same path, the first rename took it, and the second `os.replace`
  raised `FileNotFoundError` on a file that had just moved out from under it.
  Unique per writer now, and a failed write unlinks its own temp file —
  otherwise unique names would turn one orphan into one per attempt.
  `EngineLease` had the same shape and kept it: engines in one process share
  a lease and each heartbeats it through one `engine.lease.tmp`, so two
  heartbeats together lost a rename and logged it from a daemon thread —
  which on Python 3.12, landing during interpreter shutdown, aborted a test
  run whose every test had passed (exit 134, CI only, 3.11 unaffected).
- **A sampler that slices a trace id measures the id's shape, not the traffic.**
  Stage sampling read the low four hex characters, reasoning that a W3C trace
  id is random so any slice is uniform. True of ids pheasant mints, false of
  ids arriving in an upstream `traceparent`: an SDK deriving them from a
  counter or a clock leaves the low bits nearly constant, and sampling
  collapsed to all-or-nothing — 100% at a requested 25%, looking exactly like
  a working sampler. Hashed over the whole id now.
- **`StaticFiles(html=True)` is not a single-page-app fallback.** It serves
  `index.html` at `/` and 404s everything else, so every deep link into the UI
  — `/evaluation`, `/memory`, `/tuning` — returned JSON to a browser. Not just
  a broken bookmark: it is what a *hard refresh* does, so anyone who reloaded
  the page they were on had to navigate back in from the root. The screenshot
  script had grown a documented workaround for it. Fixed at the 404 handler,
  which runs after routing has already failed and therefore cannot shadow an
  API route, the `/mcp` mount, or a real asset.
  That fix was half of it: a 404 handler only sees paths *no* route matched,
  and six tabs share their path with a GET API route (`/graph`, `/memory`,
  `/evaluation`, `/tuning`, `/sources`, `/config`), so reloading any of them
  still showed that route's JSON. A middleware now serves the app for exactly
  those paths when the request is a document navigation (`Sec-Fetch-Mode:
  navigate`, or `text/html` first in `Accept` for a client that sends no
  fetch metadata); `fetch()` and `curl` get the API unchanged, and
  `UI_ROUTES` is held to `App.tsx`'s router by a test that parses it.
- **A resumed batch that *skips* is not a resumed batch.** Reusing stored
  trials by `continue`-ing past them left the decision with an empty comparison
  set, so a batch that had in fact evaluated everything reported
  `insufficient_evidence`. A checkpoint has to come back as a *comparable*
  result, which means the per-query rows have to come back too: an aggregate
  cannot be paired after the fact, because it has already lost which queries it
  covered. Expensive trials restore from cold storage; cheap ones are redone,
  because redoing them costs nothing.
- **A zero weight is a zero score, not an exclusion.** The mechanism ablation
  isolated an arm by weighting the others to zero — but their candidates stay
  in the merge and are ordered by `best_rank`, so with embeddings off "vector
  alone" returned the *text* arm's ranking verbatim and scored just under it.
  A plausible number measuring the wrong mechanism. Isolation now filters
  which arms contribute at all; zero-weighting keeps its old meaning, because
  an operator turning an arm down wants it to stop influencing the order, not
  to have its documents disappear.
- **A stub embedder scores like a lexical one, because it is one.** The
  offline `stub` provider is a bag-of-words hasher with planted synonyms. A
  "vector arm: 0.70" row from it reads as semantic retrieval and is not, so
  the mechanisms payload carries the provider and `semantic: false`, and the
  UI says so where the number is.
- **A test corpus where every query succeeds proves nothing about ranking.**
  The first tuning fixture had three documents and `max_results: 10`, so every
  query returned its known positive and the stage histogram was pure `served`.
  The plane correctly proposed nothing — and the batch tests passed while
  exercising none of the search. Decoys plus a narrow cut is what makes *rank*
  matter, which is the thing being tuned.
- **`wasmtime.Trap` and `wasmtime.WasmtimeError` are siblings**, not parent and
  child. Catch `guest_failures()`.
- **A mutation harness must `touch` the restored file and purge
  `__pycache__`.** A same-byte-length mutant restored within one mtime tick
  leaves Python running the mutated bytecode, producing a false CAUGHT.
- **A mutant that survives is a question, not a score.** Most survivors here
  turned out to be real test gaps or vacuous tests. One was correct to survive
  and was recorded as uncovered in its module's docstring at `95cfd69c`.
- **Test the parser you ship.** A hand-rolled `yaml.py` at the repo root
  shadowed the declared PyYAML for anything run from a checkout, so the suite
  validated against a different parser than the image used. It concealed four
  bugs before it was deleted.
- **`model_dump(mode="json")` must emit plain types.** A `str` *subclass*
  (`PluginSourceType`) is not plain data, and PyYAML's representer dispatches on
  the exact type.
- **Signal handlers run on the event loop.** Sleeping in one stops the process
  answering anything, including the readiness probe the drain exists to flip.
- **A live run finds what the suite cannot.** Container-only bugs have surfaced
  four separate times — read-only mounts, cross-process registry visibility,
  a crash on real-world malformed input. Run the real thing.
- **Deleting a `sys.path` hack breaks whatever was quietly relying on it.**
  The root `sitecustomize.py` put `src/` on the path for anything started from
  a checkout, so CI's container job ran `python -m pheasant` without ever
  installing the package. Removing the shim (right call) turned that into
  "No module named pheasant" in a job whose name says *container*, and the
  publish workflow then skipped silently because it only fires on green CI.
- **A version reference nothing rewrites is a version reference that rots.**
  `sync_version.py` rewrote the files it happened to list, so every compose
  file and manifest added later started outside the net — `deploy/compose/docker-compose.fresh.yml`
  sat three releases behind on a tag users actually pulled. The list of files
  to stage in the release commit is now derived from the script, not pasted
  into the workflow, and `tests/test_version_alignment.py` scans the files
  themselves rather than trusting either list.
- **An image tag the docs name must be a tag something pushes.** The README's
  headline `docker run … ghcr.io/esatt10/pheasant` means `:latest`, and only
  the UI image had ever published one.
- **Record a release only after the registry has it.** The publish job used to
  commit the new version to `main` — into every compose file and manifest —
  before logging in to GHCR, so a failed push left main naming an image that
  never existed. Pushing first inverts the failure into a harmless one: an
  unrecorded image is skipped, because the next increment is computed from
  `max(pyproject, highest published tag)`.
- **A release covers every commit since the last one, not just the last PR.**
  The increment was resolved from `workflow_run.head_sha` alone, so a merge
  that a red CI left unpublished contributed nothing to the version even
  though its code shipped in the next image — a `minor` silently became a
  `patch`. The range is now every commit since the last `chore: release`, and
  the strongest increment among those PRs wins.
- **A skipped job is invisible; a failing one is not.** `container.yml` gated
  its whole job on `workflow_run.conclusion == 'success'`, so a red CI on main
  published nothing and reported it as a *skipped* run — indistinguishable
  from having nothing to do. #52 sat live on main with no image for four days
  behind that skip.
- **A security default that keys off a value you override is not a default
  you have.** MCP SDK 2.x moved transport configuration off the server
  constructor and onto `streamable_http_app()`/`run()`, and with it the rule
  that auto-enables DNS-rebinding protection — which fires only when the bind
  address is loopback. 1.x read that from the *constructor's* own default, so
  pheasant got the guard whatever it bound; 2.x reads the real address, and
  pheasant binds `0.0.0.0`. The mechanical port compiled, served, and
  answered every client — with host checking silently off in every container
  deployment. `_transport_security()` now always builds the settings object
  explicitly. Caught by `tests/test_api_ui_routes.py` asserting an unlisted
  host still gets **421**, which is the only assertion in the suite that
  fails when the guard disappears.
- **An SDK that sorts your exceptions is deciding what your agents can read.**
  MCP SDK 2.x forwards the text of a deliberate `ToolError`/`ResourceError`
  and reports everything else as a bare "Error executing tool <name>", the
  exception's own text kept server-side — right for a crash. 1.x appended
  every exception's text regardless. `PheasantTools` refuses deliberately and
  informatively ("Unknown knowledge base: x", "Unknown source: y", the whole
  `PathPolicyError` remedy) but does it with plain `ValueError`/`KeyError`,
  because it is the HTTP surface's facade too and must not import the SDK. So
  the mechanical port blanked the reason on every refusal across 27 tools and
  11 resources at once: an agent that mistyped a source name was told only
  that something failed. `server.py` translates the anticipated types at the
  SDK boundary — and per *surface*, since `ToolError` raised inside a resource
  handler is stripped exactly like a crash. Found by walking every tool
  against a fake corpus and diffing the refusals against the 1.x server; no
  test had ever asserted on error *text*, so nothing went red.
- **A config flag nothing reads is a comment with a colon in it.**
  `deploy/compose/worker.yaml` declared `server.api.enabled: false` from the
  day the worker tier existed, and no code ever consulted it — so every
  preparation worker served the whole knowledge-base API: register a source
  over any allow-listed path, rewrite the config, read what it finds. On the
  tier designed to hold nothing, scaled hardest, and running third-party parse
  code. The flag looked like the trust boundary and was documentation of an
  intention. Enforced now at the one place that can be checked (a 404 for
  anything outside the probes, `/metrics` and `/internal/*`), and asserted by
  a test that drives a real client at a route the flag claims does not exist.
  The general shape: a setting with no reader is worse than no setting,
  because it stops anyone looking for the missing enforcement.
- **A convenience in a deployment file can undo a boundary the code got
  right.** The worker tier is deliberately given no database, no keys and no
  volumes, and it holds the indexing token by necessity. The shipped Compose
  file then wired `PHEASANT_GRAPH_SERVICE_TOKEN` to
  `${PHEASANT_INDEX_WORKER_TOKEN}` — one fewer value to generate — so any
  compromised worker also held the credential for the internal graph API,
  which serves the whole graph. Nothing in the Python was wrong. Two variables
  is the fix; the refusal when they resolve equal is what keeps it fixed, and
  it belongs beside the other startup checks rather than in a README.
- **A security posture that is right for one process is a default that ships
  into the fleet.** "Unauthenticated, on loopback" is defensible for a
  local-first container and was carried unchanged into the role split, where
  pods bind `0.0.0.0` because a Service cannot reach a loopback-bound one — so
  the control the docs named did not exist in the deployment they described.
  The fix is not a bigger warning: `all` stays exempt (rule 7), and every
  other role refuses to start without either a token or an explicit
  "an ingress authenticates this". The general shape: when a control is a
  *property of the deployment* rather than of the code, it must be re-derived
  per deployment shape, not inherited.
- **Two mechanisms for one idea, and only one of them tunable.** Retrieval
  over-fetches when a post-filter will drop rows, so `max_results` keeps
  meaning "give me this many". That existed twice: `ranking.filter_overfetch`
  governed the ACL/section/memory filters, and each *surface* carried its own
  hardcoded `max_results * 4` for retrieval criteria — with the vector arm
  holding a third copy and the assistant's retrieval path doing no over-fetch
  at all while still post-filtering. The parameter is declared tunable, bounded
  and mapped to the `filters` stage, and the tuning glossary tells an operator
  that a `filters` miss may mean it is too small; so a bundle could be promoted
  on a parameter that half-governed the stage it was attributed to, and an
  operator following that advice would see no effect. The arithmetic lives in
  one method now and a test greps for a numeric multiplier on a result count
  anywhere else — which immediately found a *sixth* site, in vocabulary
  publication. That one is genuinely a different concern, so it got a name
  (`VOCAB_OVERFETCH`) rather than the parameter: the guard's real output is
  forcing the distinction to be stated.
- **A lesson can propagate while the code does not.** `all([])` is `True`, so a
  skipped evaluation run reported that it passed the gates it never evaluated.
  The tuning plane, written afterwards, shipped its *own* copy of the guard,
  with a docstring citing the evaluation plane's incident as justification. Two
  implementations of one invariant, and a third plane would have started from
  zero. `pheasant.decision` owns the vocabulary now, and the invariant is a
  constructor precondition rather than a remembered check: `GateSet` refuses to
  be built empty, "no gates" is the *absence* of a GateSet, and absence has no
  `passed` to misread.
- **A lambda closes over the name, not the value.** Consolidating the memory
  policy into one rule with two renderers put each clause's SQL fragment in a
  lambda. Two clauses built a placeholder string into a local called
  `placeholders`, so the steering fragment rendered with the scope clause's
  placeholder count and SQLite refused the statement outright. Caught by the
  parity test the consolidation was supposed to make redundant — which is the
  point worth keeping: removing the drift *between* two renderings does not
  make either rendering correct, so the test that compares them stays.
- **`get_args(list[X])` is also `(X,)`.** Deriving config construction from the
  dataclasses meant asking "does this annotation name a nested section" and
  "does it name a Path". Both answers unwrap unions — and a `list[Path]`
  unwraps identically to `Path | None`, so the whole list went to `Path()`, and
  `list[SourceConfig]` looked like a section and was handed to a constructor
  with three required arguments. The origin has to be checked before the args.
  Both surfaced immediately here; the second was latent (the only such field is
  skipped by name), which is the kind that waits for the second one.
- **Backend coverage behind a path filter is coverage nobody can reason
  about.** Postgres — the scale-out backend, and the one the offline suite
  cannot see — ran only in the evaluation, memory and tuning workflows, each
  gated on `paths:`. So whether a change was tested against it depended on
  which files it happened to touch. Measured when the unfiltered job was
  added: three of the twenty-two modules carrying dialect branching matched no
  filter at all, and one was `sync/locks.py` — the per-source lease several
  indexers rest on, and the exact file where a discarded `cursor.rowcount`
  once made a claim fail on SQLite and pass on Postgres. `ci.yml` now runs the
  whole suite against a real Postgres on every PR, and
  `tests/test_workflow_coverage.py` fails if that job gains a filter, stops
  running Postgres, or stops setting the DSN. The second-order lesson is in
  that test: narrowing the run to a curated list of dialect-sensitive *tests*
  would have been the same staleness one level down, so it runs everything.
- **A startup refusal has to key on what a process does, not on what its
  config could describe.** The "unauthenticated API on a routable bind" check
  was applied wherever `validate_role` ran — including `pheasant worker
  --transport grpc`, which binds a gRPC port and never starts the HTTP app at
  all. It therefore demanded an API token for a surface that does not exist.
  The shipped `worker.yaml` sets `server.api.enabled: false` and so happened
  to satisfy it, which is why a real run and the whole suite both passed: it
  was one config away from refusing a working deployment, in the direction
  guards are most expensive to be wrong in. `serves_http=False` says so at the
  call site now. Found by writing the test for an unrelated worker bug, which
  is the usual way.
- **A ceiling stated only in prose cannot be reached by anyone reading a
  dashboard.** One indexer is the sole commit authority, which every design
  document said and no metric showed — so "we scaled workers and ingest
  stopped improving" and "retrieval is mistuned" produced identical symptoms.
  Two decisions made the gauge honest rather than merely present: it publishes
  `None` below a minute of observed wall time (two busy seconds in a pod's
  first four are not 50% saturation, and the response to a misread is to shard
  a region that is doing nothing), and it is absent entirely on a process that
  is not the commit authority, because a confident `0.0` from an api replica
  reads as headroom. Same posture as `tuning.health` below its sample floor.
- **"One facade, exposed twice" is a claim only a test can hold.** The HTTP and
  MCP surfaces were documented as one API and were two implementations of it:
  `api/app.py` mentioned `PheasantTools` once, for introspection, and two of
  its docstrings said a function "mirrors" a tool it had in fact drifted from.
  Four of the five shared operations differed, and the worst was silent —
  `relevant_files` applied the memory policy over HTTP and not over MCP, so the
  surface built for agents could serve a record the region *knew* had been
  superseded, while the surface a human watches could not. Nobody decided any
  of it; it is what happens when a fix lands on the surface whose bug report
  arrived. The extraction is only half the answer: `tests/test_surface_conformance.py`
  drives both surfaces over one corpus and asserts identical results *and*
  identical refusal text, because two spellings of one refusal is the same
  defect one level down.
- **A conformance test finds bugs in the thing it was written to protect.**
  The matrix's first run reported `graph_generation: null` on MCP and a real
  value on HTTP — not a divergence between the surfaces but a defect in the
  event-driven graph reload committed a week earlier: `loaded_graph_generation`
  was set when a replica *read* a graph and never when a process *published*
  one, so `role: all` — the default, every standalone container — reported
  "no generation loaded" forever, and the staleness signal `/ready` publishes
  was unusable exactly where most deployments live. The engine adopts the
  generation it just committed now. The general shape: a test that compares two
  independent paths reveals things neither path's own tests can, because each
  was written by someone who already believed the answer.
- **Not every divergence a comparison finds is a bug to fix in that commit.**
  The same matrix then found the graph arm ordering equal-scoring nodes one way
  from an in-memory graph and another from the same graph loaded off disk.
  Real, and *not* fixed there: a deterministic tie-break inside a retrieval arm
  is a ranking change, it moves results for every deployed region, and it needs
  its own evidence rather than a line in a refactor. The fixture equalises the
  two by reloading, the divergence is written down, and the change is a change.
  A refactor that quietly fixes ranking is a refactor nobody can review.
- **A package can span two layers, and the layer test is how you find out.**
  `assistant` was classified as application-level because it orchestrates
  retrieval to answer a question — true of `chat.py`, `retrieval.py` and
  `workflows/`, and false of `catalog.py`, `providers.py`, `llm.py` and
  `credentials.py`, which are model-access adapters that `memory/synthesis.py`
  and `setup_wizard.py` legitimately reach for. Declaring one layer per
  top-level package would have forced a choice between a false failure and
  deleting the rule. Layers resolve by longest declared prefix instead, so the
  split is stated where a reader can see it — and `memory` importing
  `assistant.chat`, the edge that would actually be wrong, still fails.
- **Extracting a layer inverts dependencies you did not know you had.** Two
  fell out of the same test run and neither is about HTTP: `services/graph.py`
  held the pure hierarchy-first walk *and* the ACL guard, so the assistant
  could not reach the walk without importing the service layer (split into
  `graph/traversal.py`), and `sync/worker.py` imported `pheasant.cli` for one
  progress-marker string, putting the whole CLI under the worker (the constant
  moved to the side that parses it, and `cli.py` re-exports it). Both had been
  invisible for as long as they existed, because nothing had ever asked which
  direction they pointed.
- **A tidy `WHERE` clause can be a full table scan, and the plan is the only
  way to know.** The row backend addresses edges by exact endpoint pair, which
  needs an `OR` chain — `source IN (…) AND target IN (…)` is a cross product
  and over-matches, which would fold digests out that were never replaced and
  delete edges nobody touched. Written the obvious way, `WHERE kb_id=? AND
  ((source=? AND target IN (…)) OR …)`, SQLite cannot use its multi-index-OR
  optimization at all: each branch has to be independently indexable, and
  `source=?` alone is not a prefix of `(kb_id, source, target, type, seq)`.
  `EXPLAIN QUERY PLAN` said `SEARCH … USING INDEX idx_graph_edges_target
  (kb_id=?)` — the whole table. Repeating `kb_id` inside every branch gives
  `MULTI-INDEX OR` with exact primary-key lookups. Measured: **300 ms per
  incremental commit at 100k files versus 1 ms**, and the tidy form was
  O(total graph) — which would have made the row backend cost exactly what the
  file backend cost, for exactly the same reason, one layer down. It shipped
  green: every test passed, because a fixture with twelve edges cannot tell a
  scan from a seek.
- **`COUNT(*)` on a commit path is the same mistake wearing a different hat.**
  The first version asked "is this knowledge base empty" with a count and
  published counts by counting. Two full scans per commit, 364 ms at 100k
  files and growing — again O(total) for an O(changed) write. The emptiness
  probe is a `LIMIT 1` (the trick `NodeIndex.populated` already documents for
  exactly this reason) and the counts are maintained from the exact number of
  rows each delta inserts and replaces, which the fold bookkeeping already
  knows. `recount()` is the honest scan, for repair and for the tests.
- **XOR is an involution, so folding a row out twice folds it back in.** The
  published generation id is a XOR over every row's content digest, which is
  what makes it maintainable in O(changed). It is also what makes a duplicate
  fatal: an edge reached both as a replaced pair and as the casualty of a
  removed endpoint would be folded out twice and silently return, and the
  published id would be wrong with nothing else to notice. `_digests_for`
  keys by primary key rather than accumulating a list, so identity — not
  arrival — decides.
- **An index with no reader is a config flag with no reader.** Two of the four
  indexes first written for `graph_edges`/`graph_nodes` looked obviously
  useful (`source_id` on edges, `artifact_id` on nodes) and nothing queried
  either: per-source deletion goes through the node table and cascades by
  endpoint. They measured 50 MB of a 1,085 MB database between them and, worse
  than the bytes, they looked like the mechanism — the next person to ask "how
  does per-source deletion stay cheap" would have found the wrong answer.
- **A test whose fixture cannot exhibit the failure is a test that passes.**
  Three separate defects above — the OR-chain scan, the `COUNT(*)`, and the
  graph service reading `graph_builder.graph` instead of the serving graph —
  were invisible to the offline suite and obvious the moment
  `python -m pheasant.graph.capacity` ran at 100k files. Two of the three were
  *performance* bugs of the exact class this change existed to remove, and the
  third returned a plausible zero. The benchmark is the test for them, which
  is why it is a module and not a script somebody ran once.
- **A timestamp nothing reads was the one input making a content-addressed id
  move.** `GraphBuilder.upsert_node` stamped `updated_at` on *every* upsert,
  so re-asserting an unchanged node changed its bytes — and the published
  graph generation is a digest of those bytes on the file backend and of that
  row on the row backend. An unchanged corpus therefore published a new id as
  soon as the clock ticked, and every replica reloaded a graph identical to
  the one it held, on every beat: 4.9s per replica per beat at 100k files, for
  nothing. It predated both backends and nothing had ever asserted the
  property `generation_id`'s own docstring promises. Only `graph_search`
  (which skips it) and the Parquet export read the field, so holding it steady
  is free — and makes the exported value mean "when this node last changed"
  rather than "when a sync last ran". The stamp moves on a real difference and
  not otherwise, which is the rule `created_at` already had.
- **The same fix exposed an in-place mutation the delta could not see.**
  `upsert_edge` updates an existing edge through the dict `get_edge_data`
  hands back, so the change never passes through `add_edge`. Free on a backend
  that re-serializes everything; a silently dropped write on one that writes
  only what it is told changed. `touch_edge` marks the pair. The general
  shape: moving from "write it all" to "write the delta" makes every
  mutation-by-side-effect a correctness question, and they do not announce
  themselves.
- **A `full` re-index still moves the generation id, and that is written down
  rather than fixed here.** It removes a source's nodes and rebuilds them, so
  `created_at` legitimately resets. Arguably wrong — "full" ought to mean
  "rebuild the same graph", not "rebuild it with new birthdays" — but
  `created_at` would have to come from the artifact rows rather than from a
  graph that was just wiped, which changes what a full sync *means*.
  `tests/test_graph_backends.py` asserts stability on `incremental`, where it
  genuinely holds, and says why.
- **A pass that walks the whole graph for a slice of it keeps the whole graph
  alive.** Three did, and none of them was written wrongly — they were written
  when the whole graph was already a dict in front of them, so narrowing had
  no visible benefit. It has one now: the walk *is* the reason the working set
  exists. `add_cross_source_edges` was the clearest, handing the resolver
  `dict(attrs)` for every node when both the Python and WASM resolvers filter
  arrivals to artifacts-with-a-path plus `external_reference` stubs — 15% of a
  real graph, and the copy roughly doubled peak memory to build a list whose
  first act was to throw three quarters of it away. The general shape: when a
  data structure stops being free, every consumer written against "it is free"
  becomes a question, and they do not announce themselves either.
- **Dead code that walks is worse than dead code that sits.**
  `add_similarity_edges` keyed off `concept_terms`, and concept extraction was
  retired — so `_base_concepts` returns an empty enrichment and nothing has
  carried a concept term since. The pass still walked every node *and copied
  every artifact's attributes* to emit zero edges, on every sync. The concept
  retirement's own third justification was already "the live graph contained
  zero `similar_to` edges"; what nobody went back for was the walk still being
  paid to produce them. `tests/test_graph_working_set.py` asserts both halves —
  the pass emits nothing, *and* no node carries a concept term — so if
  enrichment ever starts emitting them again the no-op is caught rather than
  silently dropping edges.
- **An efficiency claim needs a bound, not a stopwatch.** Every assertion in
  `tests/test_graph_working_set.py` counts what the code *touches* — the node
  types handed to the resolver, whether a whole-graph snapshot was taken — and
  none of them times anything. A timing test measures the CI runner and goes
  flaky; a bound fails exactly when someone puts the work back. Which also
  means the change that could not be bounded is the one that did not ship: the
  `remove_nodes_from` rework measured 122.5ms against 126.0ms, so it was
  reverted rather than kept for looking better.
- **A micro-benchmark that picks a convenient starting node measures the easy
  half.** `graph/capacity.py` timed a bounded 3-hop walk at **0.12 ms** and
  the same walk on a real corpus took **220 ms** — because the benchmark
  started from an arbitrary node with a handful of edges and a real walk
  starts wherever the caller points, often at a `source` node that indexes
  every artifact in the region. Three separate defects hid behind that gap and
  every one of them was invisible to the whole test suite: the walk prefetched
  attributes for every *reachable* target rather than the ones it would keep
  (8,040 node rows to return 100); every edge's JSON attribute blob was parsed
  to read `type`, which is a column and not in the blob (8,040 `json.loads`,
  42% of the walk); and the rows were grouped by endpoint pair twice, once in
  the store and again in the caller. The benchmark measures a hub explicitly
  now, next to the ordinary node, because reporting only the ordinary one
  described the case that was already fine.
- **The same N+1 appeared one layer up, in the graph search arm.**
  `graph.nodes.get(node_id)` is a dict lookup on a resident graph and a
  `SELECT` on a stored one, so the obvious loop over the index's candidates
  issued **~2,000 single-row queries per search** — and the cost scaled with
  how *unselective* the query was rather than with what it returned, which is
  the worst possible shape. Batched, that is 4 queries. The general lesson:
  moving a data structure behind a store turns every `.get()` in a loop into a
  round trip, and they are spread across modules that never mentioned storage.
- **A filter the caller applies afterwards is a filter the store should have
  applied, and only a store makes that visible.** `slice_` keeps a link only
  when *both* endpoints are inside the slice, and established that by fetching
  every out-edge of every node it held and discarding the rest. On a resident
  graph the discard is a comparison; against rows it is the whole cost — a
  51-node slice containing one `source` node read **3,580 edge rows to draw
  ~150 links**, 16.7 ms of a 46 ms call, and it scaled with the region rather
  than with the slice. The store answers the *induced sub-graph* now (`source
  IN (…) AND target IN (…)`, where the cross product is precisely the question
  being asked, unlike `_pair_clauses` where it would over-match): 0.96 ms, 80
  rows, byte-identical answer, and the whole call 46 → 17 ms. Found by
  counting rows per query on a real five-repository region, because the
  fixture's hub has four edges and cannot tell 3,580 from 150.
- **A bound is only sound when nothing downstream can reject what it counted.**
  A bounded walk fetched a whole level's out-edges before expanding it, so a
  hub returned 1,620 pairs to keep 100. The budget now reaches the fetch, and
  the two things that made it hard are both worth keeping:
  **the ordering has to be per-pair.** `_hierarchy_first` ranks an endpoint
  *pair* by whether **any** of its edges is `contains`, so a per-edge `CASE`
  splits a pair carrying both a `contains` and an `indexes` edge across two
  rank groups — and the store's one-pass grouping then emits that pair twice
  with half its edges each. It is a `MIN(CASE …) OVER (PARTITION BY source,
  target)` window aggregate, in both dialects.
  **And the budget is only enough when nothing between the fetch and the
  result can reject a pair.** `max_nodes + visited` pairs per source is
  provably sufficient because at most `visited` targets can be skipped as
  already-seen — but an `edge_types` filter, an `exclude_edge_types` or an
  `exclude_node_types` rejects for reasons the count knows nothing about, and
  a hub whose 1,600 `indexes` pairs are all filtered out needs every one of
  them to reach its 20 `contains` pairs. Those walks ask for **no** limit and
  stay exactly as slow as they were. `_frontier_budget` is that rule, in one
  function, with a test that fails if someone simplifies it away.
  Measured: 14.5 ms → 7.3 ms for the walk, 17.1 → 9.8 for a slice, and the
  same 20 walks over the fleet region return byte-identical results.
- **The statement was the wrong thing to time.** The ranked frontier is
  *slower* as a query — 2.96 ms against 2.54 ms, because the server sorts
  1,620 rows to return 120 — and 2.7× faster as an operation: **10.40 ms
  against 3.81 ms** once the rows are decoded and grouped. Rows that never
  arrive are rows nobody builds a `Row` dict for, decodes into `_LazyAttrs`,
  or groups into pairs, and that is where the time was. Timing the SQL alone
  said do not do it.
- **A window function reads everything it numbers, so a limit applied after
  one bounds the rows sent, not the rows read.** The ranked frontier kept a
  hub's first 213 pairs by numbering all of them, which was fine for a
  1,620-edge `source` node and not for an entity every page of a 25k-page web
  source mentions: 24,970 edges read with their attributes per entity, eleven
  entities per page, per hop. On the Azure fleet the answerer's unbounded
  two-hop expansion through those held the graph service on Postgres (NFS,
  so CPU sat idle) until its liveness probe killed it, and every compose
  answer fell over. Three changes: the expansion walk is bounded
  (`EXPAND_MAX_NODES`), best-effort with one 10 s wait (like facts), and a
  bounded frontier with no `targets` is read in key order
  (`persistence/graph_frontier.bounded_rows`): two `DISTINCT target …
  ORDER BY target LIMIT n` scans of the primary key per source (priority
  targets, then any), merged by `MIN(rank)`, one `LATERAL` statement on
  Postgres. Same pairs, proven per limit in `tests/test_graph_backends.py`;
  **91 ms against 1,166 ms** for 11 such hubs on a local Postgres. Two
  follow-ups: `neighbors_many` walks its roots side by side
  (`traversal.neighbors_many`, the caller's context copied into each), since
  four cold walks in a row overran 10 s that each fit alone; and **every**
  graph request now carries `X-Pheasant-Remaining-Ms`, which the service
  turns into each read's `statement_timeout` (504 when it runs out). It used
  to be sent only inside an answer's latency budget, which is off by
  default, so a walk the caller had abandoned ran on in Postgres to the end
  -- once for over an hour. And a per-source limit is not a per-level one:
  a page's first hop was 68 entities, each a hub, so the second hop asked
  for ~18,000 edges to keep 200 and ran past a minute even warm (single
  walks off narrower pages took 0.5 s, which is what hid it; Postgres
  prewarm on the fleet changed nothing). A bounded walk now takes a level's
  sources `FRONTIER_PAIRS_PER_FETCH // limit` at a time, in order, and stops
  between fetches once full (`traversal._frontier_block`): same neighbours,
  and a level of small sources is still one query. What a cold fetch still
  paid was pages: of 13,465 one 7-hub fetch touched, 4,396 were the
  hierarchy scan reading each hub's whole key range for `contains` edges it
  has none of, and ~9,000 were a heap page per kept edge for attributes a
  walk never reads. A partial index over `contains` edges
  (`derived_indexes`, created once per region behind a marker, because
  index DDL in `CORE_SCHEMA` never reaches an upgraded Postgres) and
  `keys_only` reads for bounded walks make it 7 pages and an index-only
  join: 38.9 -> 16.6 ms warm, and a few hundred distinct pages cold.
- **A lazy mapping is a cost to a reader that wants all of it.**
  `_LazyAttrs` exists because a traversal hop reads `type` and nothing else,
  and it is exactly wrong for the search arm, which reads every attribute of
  every candidate: `dict(lazy)` goes through the mapping protocol, one
  Python-level `__getitem__` per key, over 1,836 candidates a query.
  **8.0µs per node against 3.75µs** for the same dict built in one step. The
  fix is not to choose one — it is that the *caller* says which it wants
  (`prefetch_nodes(..., materialized=True)`), because only the caller knows.
  The streaming iterators, which feed exports that read everything, were on
  the wrong side of this too.
- **Two generator expressions per field, six fields per node, 1,836 nodes.**
  `_field_score` asked `all(token in low …)` and then `any(token in low …)` —
  the same scan twice in the "some but not all" case, and two generator
  objects created every time either way. The profile put ~1.1M generator
  `next` calls plus the `any`/`all` frames at a fifth of the whole graph arm.
  One counting loop is **10.85µs against 3.66µs** for a node's twelve fields
  and returns the identical ladder. The general shape: a comprehension is not
  free at the bottom of a loop that runs ten thousand times a request, and a
  profile is the only thing that says which loop that is.
- **Two tables in one database do not need a round trip between them.** The
  graph arm asked `graph_nodes_fts` for candidate ids, shipped up to 2,000 of
  them into Python, and sent every one straight back down as a bind parameter
  for `graph_nodes` — a semi-join the planner would have done, spelled as a
  round trip because the two tables live behind different objects. 22.0 ms
  against 14.6 ms, seven statements per search against three, and the gap
  grows with how *unselective* the query is, which is the shape that has now
  bitten three times here. `NodeIndex.candidate_query` hands over the
  `SELECT` unexecuted and `GraphRowStore.nodes_matching` runs it as a
  subquery; neither module imports the other.
- **`IN (?,?,?)` makes the statement text a function of the batch size.**
  The driver prepares a statement after its fifth execution of the same text
  (psycopg3's rule, which `pg_driver` keeps on purpose), so a key-set
  predicate that never repeats its spelling is one that is never
  prepared and re-planned on every call — **8.93 ms against 6.15 ms** for a
  500-key node fetch. Postgres gets `= ANY(?)` with the list as one array
  parameter: one text, one plan, every batch size. It is `Dialect.in_clause`,
  so the choice is made once rather than at each of the call sites that batch.
- **Two fixes were built, measured and thrown away in the same pass.** An
  out-adjacency index for `remove_nodes_from` measured 122.5ms against
  126.0ms, and an exact short-circuit in `_node_score` — provably identical
  output, skipping the attribute scan when `label`/`name` already scored above
  everything that follows — did not fire on a real corpus, because labels are
  paths and the query words are in the body. Both were reverted. A change that
  cannot show a number is not an optimization, it is a diff; and one that
  touches ranking without showing a number is worse than that.
- **A counter derived from every write measures writes, not the thing its name
  promises.** The receipt ledger's `submissions` was supposed to prove a
  caller's retry had been absorbed — three writes under one key, one stored
  object, `submissions == 3`. Crossing the index barrier writes that row too,
  and the first version counted it, so three submissions plus one
  acknowledgement reported four: a number that moves when *the region* acts, in
  the field a harness reads to prove *it* retried. Exactly the shape
  `pheasant_memory_reinforcement_ratio` was already caught by, one plane over.
  `counts_as_submission=False` on the acknowledgement, and the probe that found
  it is now a test.
- **A flag nobody declared reads exactly like a flag nobody set.** The retrieval
  lineage reported `memory.enabled` by asking `config.memory.enabled`, which
  does not exist — memory is a *source*, and `memory_source()` is the predicate
  the rest of the region uses. `getattr(..., False)` made it always `False`, so
  a region with memory fully on reported it off, and the probe that checked the
  field agreed with it. Two mistakes that cancelled into a plausible answer. It
  also has to pass the state store, because a memory source enabled from the UI
  lives in the runtime registry and reaches `config.sources` only in the process
  that created it — a check reading the config alone reports "off" on every
  replica but one. The mirror of "a config flag nothing reads": a *reader* with
  no flag is just as silent.
- **A capability list that is written down says what somebody believed when
  they last edited it.** The readiness contract's first version named
  `MCPServer`, `Bundle` and `SourceType.DOCUMENT_FOLDER` — three symbols that
  do not exist, in a document whose entire purpose is telling a harness what it
  may rely on. All three survived review and died on the first `pheasant
  readiness check`, because the contract resolves every name it publishes. The
  general shape is `tests/test_config_surface_freshness.py`'s: a list that is
  checked against the code cannot rot, and one that is not will.
- **A digest over a *result* cannot be the id of a *shape*.** The capability
  snapshot's digest is what a harness pins to detect the region changing
  underneath it between arms. It was computed over the published capability
  rows — which carry `status`, which moves with a probe outcome — so the digest
  changed when a latency probe was a millisecond slower, and a harness watching
  it would have seen the region "change shape" on every check. Same family as
  the `updated_at` stamp that made a content-addressed graph generation move on
  an unchanged corpus: an id has to be a function of exactly the thing it
  names.
- **A refusal code outside the table is a code nobody can act on.** MCP's
  `ToolError` carries a string and nothing else, so the contract publishes the
  code table and an agent maps the text it received. `ContaminationRefused`
  lived in `services/ingestion.py` while the table is derived from
  `services/errors.py`, so `CORPUS_DENYLISTED` — the one refusal that means
  "this must never be in the corpus" rather than "try a smaller file" — was
  absent from the only place a client could learn it. Found by the test that
  asserts the table is derived rather than typed twice. A vocabulary with two
  homes has one home nobody reads.
- **"All the gates I could evaluate passed" is not "the gates passed".** The
  readiness plane refuses an empty `GateSet` — `decision.py` makes that
  structural — and then reported a gate set as **passing** when three of its
  four gates had been *skipped*, because the one that ran passed. The empty set
  had moved: it was no longer the gate list but the part of it nobody could
  run. Caught on the first check against a real region, where memory and ACL
  enforcement were both off. A verdict is tri-state now, `INCOMPLETE (1 of 4
  gates evaluated)` is a heading rather than a caveat further down, and the
  lesson generalises past gates: any invariant of the form "every X passed"
  needs to know how many X there were supposed to be.
- **A healthy region and a measurable one are different claims.** With
  `corpus_denylist` empty there is no benchmark boundary to prove, so the
  contamination probe skips and the *core* gate set is incomplete — on a region
  where every probe that ran passed. That surprised the author of the test that
  asserts it, which is the point: "nothing is wrong here" and "this is ready to
  be measured" are separate sentences, and a plane that conflated them would
  certify a region that had never been asked to hold an isolated experiment.
- **Extracting a plane inverts dependencies you did not know you had — again.**
  `services/ingestion.py` needed the placement rules in `api/uploads.py`, and a
  service importing a transport is the upward edge `test_service_layering.py`
  refuses. Nothing in that module was ever about HTTP — `safe_filename` defends
  a filesystem — and it was in `api/` only because the first caller was a
  route. It is `ingestion/landing.py` now. The same run also put three modules
  over the size ratchet, and in every case the split the ratchet asks for was
  the right change rather than the toll: the receipt ledger out of
  `state_store.py`, the readiness tools out of `mcp_server/tools.py`, and the
  readiness routes out of `api/app.py` — the last being the "one router per
  plane" that the ceiling comment in `tests/test_module_budget.py` (at `95cfd69c`) names as its fix.
- **A control enforced at one of several doors is a door with a sign on it.**
  `readiness.corpus_denylist` refuses content that may never become
  retrievable — a benchmark answer key an experiment scores against. It was
  enforced in `services/ingestion.submit` and nowhere else, so a region with
  the denylist configured still indexed that file when it arrived through a
  folder source, the UI drop zone, a git repository or any connector; and the
  Core gate that exists to prove the boundary reported it intact, because the
  probe only knocked on the door that was locked. Two things fixed it and both
  generalise. The rule moved to `security/corpus_policy.py` at layer 1, because
  the other caller is `sync/` and `sync/` cannot import `services/` — a control
  that protects *the corpus* belongs where everything enters the corpus, not
  where the first caller happened to be. And the probe now asserts the
  *outcome* rather than the mechanism: it plants a file the way a folder source
  would, and it scans `artifacts` for anything the denylist forbids, so the
  gate is a statement about this corpus rather than about this code and can
  fail on a region whose code is correct. Verified by deleting the enforcement
  line and watching the check turn NO-GO — a gate nobody has seen fail is a
  gate nobody knows works.
- **A measured field in a response breaks every whole-payload comparison
  downstream.** `lineage.timing.retrieval_ms` is the only non-deterministic
  field a search returns, and adding it broke a parity test in
  `tests/test_taxonomy.py` that compared two responses outright. Keeping it is
  right — a harness needs retrieval latency separated from transport time — so
  the fix was to split `state` from `timing` in the payload, and then to assert
  in `tests/test_readiness_plane.py` that `retrieval_ms` stays the *only* such
  field. Otherwise the next one arrives as a test quietly ignoring one more key.
- **An incremental sync used to leak a chunk node per edit. Fixed.** Chunk node
  ids embed the chunk's sha256, so an edit mints new chunk nodes, and nothing
  retracted the old ones on the incremental path (a full sync cleared the
  source first, which hid it): one file edited three times ended with four
  chunk nodes and four `has_chunk` edges, rising by one per edit.
  `retraction.drop_stale_chunks` runs in `add_artifact` and removes the
  artifact's `has_chunk` targets that are not in the current chunk set,
  walking only the artifact's own out-edges (O(artifact), not O(graph)).
  Safe because a chunk id carries source and path, so none is shared.
  `tests/test_sync_idempotency.py` edits a file three times and asserts the
  chunk count is flat in the working set and the persisted rows, and that an
  unchanged re-sync leaves the generation id alone. Scoped to `chunk`:
  `references` and headings have the same upsert-only shape and were left
  for their own evidence, as with `embeds`.
- **The same leak, for everything the code pass draws. Fixed.** An edit kept
  the import it removed (stub *and* resolved file -> file edge), the call it
  deleted, and the function it renamed beside its replacement, in Python and
  every other language, because enrichment was upserted and nothing retracted
  it. `graph/retraction.py` now retracts exactly what the new text stopped
  implying: by edge *type*, never by pair (a memory record's `about` beside a
  `mentions` survives), keeping a resolved import while the file still makes
  it, and leaving an unchanged edge untouched so its pair is not re-keyed.
  Owned symbols go with their file; shared stubs, call targets and entities
  are only *detached*, and the cross-source pass, which already walks every
  edge, removes the ones nothing else points at. The property tested is the
  strongest one there is: after an edit, incremental equals a fresh full sync
  of the edited tree (`tests/test_sync_idempotency.py`), and three mutants
  (no retraction, orphans kept, linked shared nodes dropped) each fail it.
- **An incremental sync did nothing about deletions. Fixed.** Found while
  writing the edit fix above: a file deleted from a folder source kept its
  artifact row, its chunks (every text search still returned it), its vectors
  and its graph nodes until somebody ran `full`. The listing already said what
  exists, so `sync/vanished.py` removes what the manifest holds and a
  *complete* listing lacks, once per sync and in batches, because the
  full-text delete is the UNINDEXED-column scan above. Two refusals carry the
  weight. `complete_listing` is opt-in per connector (every in-tree one sets
  it), because a plugin listing only what changed would otherwise read as
  having deleted everything else. And an *empty* listing over a non-empty
  index removes nothing: a vanished mount and an emptied tree look identical,
  and guessing wrong costs the whole index. Emptied directories and shared
  nodes nothing points at any more go too, so incremental after a deletion
  equals a full sync of what remains, in state rows and graph alike.
- **A stand-in that implements *part* of a mapping fails only on the backend
  nobody tests, in production.** `SqlGraph.node_map()` returns a `_LazyNodeMap`
  — a per-scan cache built for `_scan_edges`, which calls `get()` and nothing
  else. It therefore implemented `get()` and nothing else, while the in-memory
  graph's `node_map()` is the live node *dict*. Two endpoints had been written
  against the dict and crashed on the row backend, which is the **default**:
  `/graph/diagnostics` did `for node_id in nodes` (`TypeError: '_LazyNodeMap'
  object is not iterable`) and `/taxonomy` did `.items()` (`AttributeError`).
  Both are whole-graph endpoints the UI calls, both were 500 in every fleet
  deployment, and the whole offline suite was blind to it for one reason worth
  remembering: `SyncEngine.serving_graph()` hands a process that *builds* the
  graph its own resident copy, so `role: all` — every test and every standalone
  container — walks a dict and never constructs a `SqlGraph` at all. Only a
  role that serves without building (`graph`, `api`) gets the store. Found by
  running the fleet. The fix is `iter_nodes()` at both call sites, which
  streams on both backends; the *durable* half is that `_LazyNodeMap` now
  refuses `__iter__`/`items`/`keys`/`values`/`len` with a message naming
  `iter_nodes()`. Supplying those methods was the tempting fix and the wrong
  one — it would make an accidental whole-graph scan work silently on exactly
  the serving path the row backend exists to keep free of it. `_NodeView`
  (`graph.nodes`) does iterate, and that is not an inconsistency: a node view
  is a whole-graph surface, while `node_map()` is a point-lookup cache whose
  only purpose a walk would bypass. `/taxonomy` was also scanning without
  holding `reading()`, which its own accessor's docstring has always required.
- **A write path that assumes local disk is a feature that works only where it
  was written.** Manual ingestion — the drop zone, `ingest_submit`, the
  readiness probe — wrote bytes to `<state_path>/uploads` directly, which is
  right in a single container and impossible on every serving role in the
  fleet, all of which mount `/state` read-only *on purpose*. So the feature was
  a 500 on the only tier a browser or an agent can reach, and the whole
  role-split design was already telling it what to do instead: an api replica
  does not index (it publishes), does not hold the graph (it asks the service),
  and now does not write the landing zone (it forwards). The general shape is
  the one `/internal/graph/query` had already established and nobody applied
  here, because the drop zone predated roles and worked where it was written.
  Three smaller things fell out of it. **A bare `OSError` from a mount is
  unactionable**: `EROFS` in a 500 reads as a crash, so there are now two typed
  refusals, split by whether retrying can ever help. **`mkdir(exist_ok=True)`
  does not raise on a read-only mount when the directory already exists** —
  EEXIST wins over EROFS — so guarding only the `mkdir` left a second, later
  failure site that appears only on regions where a previous run created the
  directory. And **an in-process test cannot simulate "this process may not
  write" by patching the filesystem**: the first version of the end-to-end test
  patched `Path.mkdir` globally and broke the uvicorn writing tier running in
  the same process, failing with the *writer's* refusal. Two different state
  paths is the honest simulation, because two mounts is what the real thing is.

- **A default written for one connector is a filter on every other.** The
  stock `include` globs (code, Markdown, config) exist to decide which files a
  folder walk takes, and the web connector applied them to a URL *list* — so
  every `.html` and `.pdf` URL an operator named was dropped without a word,
  while `/blog/post` survived only because it had been renamed `post.txt`, and
  was then indexed as raw markup because HTML was recognised by suffix alone.
  Around it, three more doors were each shut differently: YAML with no `path`
  raised `KeyError`, the UI form got a 400 for sending the `/unused`
  placeholder its own catalog told it to send (the placeholder was honoured for
  plugin types only), and `pheasant up <url>` wrote a source its own first
  sync refused as experimental. Every connector test passed throughout,
  because each set `include=["**/*.md"]` and served a `.md`. Found by
  registering one real page each way in. `tests/test_web_page_registration.py`
  walks all of them.
- **The same pass found the rest of the web path in the same state.** The UI
  form hid the URL box in a collapsed section and saved sources whose first
  sync was refused unless someone hand-wrote `{"allow_experimental": true}`;
  MCP's `register_source` had no `urls` at all and demanded an allow-listed
  path. And `sources[].sync.interval_seconds`, documented as a per-source
  schedule, had **no reader** — so every listed page was re-requested on every
  15-minute beat, 96 times a day, whether it changed monthly or never. It
  means something now: the first interval of a per-URL schedule kept in the
  checkpoint, doubling while a page is unchanged up to
  `connector.max_refresh_seconds`, reset by a change. A page that is not due
  costs no request. Registering over MCP is also the one place a URL comes
  from something an agent *read*, so that path alone refuses non-public
  addresses (`security/url_policy.py`); an operator indexing an intranet wiki
  from YAML is doing a normal thing.

- **Leaving a `ThreadPoolExecutor` block waits for every task, so a deadline
  inside one is a suggestion.** The long-form section fill timed each future
  out correctly and then sat in `__exit__` until the slowest model call
  returned anyway. A deadline needs `shutdown(wait=False, cancel_futures=True)`.
  The same code needed `contextvars.copy_context().run` per task, because
  token accounting is a `ContextVar` and pool threads start with an empty
  context — without it, the tokens of a long answer's sections silently
  counted as zero.
- **An adapter that "helpfully" coerces input hides the refusal the service
  would have given.** The MCP facade wrapped `history` in `list(...)`, which
  turns the string `"not a list"` into ten one-character turns and a
  different, misleading refusal. Pass what arrived; the service owns the
  message. Found by the both-surfaces refusal test, not by reading.
- **A document is never shorter than the frame showing it.** The MCP App view
  first reported `documentElement.scrollHeight` as its size, which is at least
  the iframe's own height — so a host could grow the frame and never shrink it,
  and every answer kept the tallest frame it had ever had. Measure the content
  element. Found by looking at a screenshot, which no test would have done.
- **Enrichment that only upserts cannot express "this link is gone".**
  `embeds` edges are added when a page links an image, and re-indexing a page
  re-asserted the links it still had without retracting the one it had
  dropped — so an edit that deleted an image kept showing it as the page's
  figure, in every answer, forever. `GraphBuilder.add_artifact` drops the
  artifact's own `embeds` before applying enrichment now. Scoped to `embeds`
  deliberately: `references` has the same shape and the same fix would change
  what an incremental sync does to every cross-source link, which wants its
  own evidence (as the chunk leak above does). Found by running the fleet
  (`deploy/compose/ci/fleet-smoke/process_fleet.py`), whose edit check was then
  run with the fix removed to watch it fail; the offline twin is in
  `tests/test_sync_idempotency.py`. The fleet check had to assert on
  `embedded_in`, not on "no figures": an image whose own caption matches the
  question is a figure of itself, and the first version of the check blamed
  that correct answer.
- **A second consumer of evidence gets the evidence the first one got, or it
  draws a different picture.** The answer's prompt read whole documents
  (`hydrate_citations`); the diagram built beside it called `build_prompt`
  without them, so it read each passage's 500-character search preview. A
  five-step process whose steps started past character 500 came out as three
  boxes — correctly grounded, which is what made it convincing: every element
  cited a passage, and the grounding share was 100%. `visual_documents` hands
  every visual path (inline, deferred, on-demand, redraw) the same reassembly.
  Found by looking at a demo screenshot of a pipeline with two steps missing;
  `tests/test_visual_shapes.py` asserts step five reaches the prompt and fails
  with the hydration stubbed out.
- **An output cap sized for the answer is spent on thinking by a model that
  thinks.** The drawing call asked for 1,600 tokens. On the model it was tuned
  against that was plenty; on GPT-6 (and Gemini 2.5) hidden reasoning comes
  out of the same `max_completion_tokens`, so the reply was an empty 200 with
  `finish_reason: length`, `try_complete` turned that into `None`, and the
  visual said "the model did not return a diagram" — indistinguishable from a
  model that ignored the prompt. Nothing about it was specific to diagrams
  except the small cap. `OutputBudgetExhausted` names the case now so a caller
  can ask again with room. Around it, the prompt had been tuned to one model's
  habits and the check read one spelling of the grammar, so the same switch
  also broke every reply that said `source`/`target` or wrapped its JSON in a
  sentence: a strict *spelling* check is a decline that reads like a
  grounding judgement and is not one. `tests/test_visual_robustness.py`
  drives the real provider wire, so it fails if the cap comes back. The same
  cap shape sat under the planner (400), the grader (300), the rewrite (120)
  and the long-answer outline (700), and each fell back without a word. The
  grader's fallback was `{"sufficient": True}`, so a thinking model silently
  turned off every follow-up retrieval round while each step's trace read as
  a success. The room to think lives in `LLM.complete` now, because the
  alternative is re-sizing every call site for every model.
- **An `except` whose reason stopped being true catches only what it was not
  written for.** `_sync_all_queued` swallowed every publish failure at debug
  as "already queued" — right when a duplicate `INSERT` raised, and dead once
  the local queue re-armed through `ON CONFLICT` and JetStream deduped on a
  publish id. From then on the only thing reaching it was a broker refusing
  the task, and a sync with NATS's storage gone indexed nothing and reported
  success. It is an ERROR and a `queue_unavailable` result now. Found while
  running the fleet, by a log that should have said something and did not.

- **A check made inside one executor's entry point is a door the other
  executors walk around.** The corpus denylist was enforced in
  `_prepare_item`, the thread path, and the *process* executor has its own
  module-level entry point that went straight to the sha256 test -- so with
  `file_executor: process` a denylisted file was indexed and the thread
  executor refused it. The existing test that set `file_executor: process`
  used archive members, which force the thread fallback, so it never ran the
  door it named. The decision is `_decide_before_read` now, on the caller's
  thread before any executor is handed the item, and
  `tests/test_corpus_denylist_executors.py` runs every local executor.
- **A cleanup method with no caller is the unbounded growth it was written to
  prevent.** `LocalQueue.purge_completed` existed and nothing called it.
  Index tasks never needed it (content-addressed ids re-arm one row), which is
  presumably why nobody missed it -- but every *log* batch has a new id, so
  `log_tasks` kept each observation batch and its whole payload forever. The
  log maintenance pass calls it now. Grepping for a method's callers is
  cheaper than inferring from its docstring that it runs.
- **"Unreachable" must not read as "empty".** `NatsQueue.depth()` caught every
  broker error and returned zeros, the one reading an autoscaler scales *down*
  on; and before it could, the initial connect sat in nats-py's own retry loop
  (60 attempts, 2s apart) for minutes. It raises `QueueUnavailable` inside a
  bounded connect now, and every caller already treated an exception as
  unknown. JetStream had two siblings, both found against a real broker: the
  stream kept every acked task (`limits` retention, no limits), and a task
  that killed its worker was redelivered forever, because the attempt cap
  lived only in `nack`, which a crash never reaches.
- **A test whose pool has two connections can pass by picking the other one.**
  The check that a standalone read restores the connection to transactional
  mode still passed with the restore deleted: the pool handed the next write
  the *other* connection. Pinned to a pool of one, the mutant dies. The shape
  is the mutation-harness trap above, one layer up: a check needs to be seen
  failing before it is trusted.
- **"Nothing is in flight" is not "my work is stored".** The background
  embedder's first `flush()` waited for the in-flight batch and then returned
  if the queue was empty -- and with several sources sharing one indexer,
  another source could hand this source's last chunks to a background batch in
  between. The source then recorded its manifest with its vectors still out,
  and a crash there leaves chunks no incremental sync re-embeds. `flush()`
  bookkeeps sequence numbers now and returns when every chunk outstanding at
  its call has landed. A stress test over the race passed against the broken
  logic 750 times in 750, because the window is a few instructions wide;
  `tests/test_vector_background.py` forces the interleaving at the lock
  release instead, and that one fails on the old logic every time.
- **A profiler over many tiny calls overstates them, and a plausible fix can
  measure as nothing.** cProfile put glob matching at half an unchanged
  re-sync; unprofiled it was about a quarter (0.49s against 0.14s per 3,000
  paths, after compiling the glob lists). The same pass found eight file
  threads slower than one on small files (1.81s against 0.64s) and batched the
  pool's futures to cut the handoffs -- 2.02s, no better, because the cost is
  the threads contending for the GIL on the read-and-hash path, not the
  handoffs. Reverted. `max_parallel_files` is a tuning question for that
  shape, not a code change.
- **A worker fleet that refuses a source's settings is a fleet that does
  nothing, quietly.** One 8,000-page PDF took minutes on the fleet profile,
  for two reasons neither of which was the fleet. `chunk_text` found each
  chunk's line by scanning every line offset backwards -- O(chunks x lines),
  invisible on source files and 360 s of a 403 s profiled sync here, worst
  when the taxonomy's 2,000-heading cap leaves most of a document as one
  section. And remote preparation refuses taxonomy-enabled sources, which
  `fleet.yaml` turns on globally, so every file in that profile was parsed on
  the indexer with four workers idle and no log line saying so at INFO. The
  scan is a `bisect` now (byte-identical chunks, 118 s -> 29.5 s), and a long
  PDF's *extraction* -- the one step that needs no whole-document view -- is
  split across the fleet by page range (`sync/pdf_split.py`, gRPC
  `ExtractPages` or HTTP `/internal/indexing/extract-pages`) while taxonomy
  and chunking stay on the indexer. Both, with `chunk_strategy: auto`, are
  the defaults of every shipped fleet profile and of no single-container one.
  `tests/test_pdf_split.py` holds the text identical over real gRPC and HTTP
  workers, through failures and a PDF reader mismatch;
  `tests/test_chunking_scale.py` bounds lines executed per chunk.

- **A pattern that can cross a line is quadratic on a file that never closes
  it.** The first cut of `graph/code_analysis.py` read 23 languages correctly
  and took 7-10 seconds on 100 KB of hostile input (`int a b c d` repeated, an
  arrow function with no body), against 30 ms for ordinary code: an unbounded
  `[\w\s]*?` before a name, `[^;{}]*` for parameters, and a forward scan from
  every definition to a `{` that never came. Every cross-line repeat is
  bounded now, block ends come from one stack pass over the file
  (`code_scan.pairs`), and masking jumps between tokens with one compiled
  pattern instead of stepping per character (156 -> 44 ms per 100 KB). The
  test is a *ratio* (4x the input must cost under 10x the time), so the
  runner's speed cancels; the first mutant tried against it, a C-level regex
  scan to end of file, passed because memchr is fast, so the check was proven
  against the two mutants that are the real hazards. Generated files and
  minified bundles are what a codebase source indexes by default now.

- **A weight applied after saturation is a different weight.** The first
  `pg_textsearch` arm summed four per-column BM25 indexes times 8/3/2/1. It
  looked like the obvious port and inverted the parity gold set's rare-term
  query, because FTS5 adds a column's weight to *term frequency* and
  saturates the sum, so a title match is worth about twice a body match
  rather than eight times. One index over the columns repeated by weight
  reproduces FTS5's arithmetic. Reusing a tuned parameter in a different
  formula reuses the number, not what it meant.
- **A score in the select list can cost fifty times the index scan that
  already computed it.** pg_textsearch re-scores a select-list `<@>`
  standalone, re-flattening and re-tokenizing each chunk: 38 ms of a 39 ms
  query, against 0.7 ms for the scan. Its planner hook swaps in the scan's
  own score only when a select entry `equal()`s a *separate* resjunk ORDER BY
  entry, and Postgres merges two identically spelled expressions into one at
  parse time. So the two are spelled differently and fold to one constant,
  which is also why the terms are an inlined, sanitized literal: a generic
  plan does not fold parameters. `EXPLAIN (VERBOSE)` showing
  `bm25_get_current_score()` is the check, and the test that asserts it is the
  one a tidy-up would break.
- **A fallback that applies the same filters makes a broken fast path pass
  every filter test.** The first filters test for the BM25 arm survived a
  mutant that dropped its `WHERE`: the statement errored, the `tsvector`
  fallback answered correctly, and every assertion held. A test of a path
  behind a fallback has to assert that the path answered.
- **A query that says `<@>` is not a query that uses the BM25 index.** The
  pg_textsearch statement carried every filter beside its `ORDER BY … <@>`,
  including the memory policy's `LEFT JOIN memory_records`, which applies to
  every search on a region holding one memory record. With a join there the
  planner was free to fetch every passing row and sort by `<@>`, which scores
  each chunk standalone (re-tokenizing it, ~170µs a row): **9.0 s** per search
  on a 53k-chunk region, against 12 ms on the index, with the SQL still
  plainly BM25. A folder scope did the same at 640 ms. `<@>` already declares
  cost 1000, and no setting forces the index, so the scan is fenced: a
  `FROM (… ORDER BY … LIMIT ?)` subquery over `chunks_fts` alone, joined
  filters outside, widened while too few rows pass. Not a `MATERIALIZED` CTE,
  which kept the index but lost the score reuse and re-scored all 800 rows
  (274 ms). The fenced rows equal the unfenced statement's on every shape
  tried; the memory case's order changed, because the old plan's standalone
  scores carry exact lengths and the index's are quantized, so it now ranks
  exactly as a search without memory does. Found by timing the lab's own
  query shapes against a real Postgres; the offline suite has no planner.
  `tests/test_pg_textsearch.py` holds the fence's shape and the equivalence,
  and the counter makes the path visible in production.
- **A slugged id is an id two names can share.** Symbol ids slug the name
  (lowercase, leading `_` stripped), so ctypes'
  `_LARGE_INTEGER = LARGE_INTEGER = c_longlong` minted one id twice, and the
  second `symbols` insert broke the primary key and aborted the write, on
  SQLite and Postgres alike. A stdlib-sized source stopped indexing at that
  file. A colliding name now gets `-{digest}` of its exact spelling and every
  other id is unchanged; since a colliding id never reached storage, no
  migration was owed (`docs/graph_model.md` records the decision). Found by
  indexing the standard library for a performance check, not by any test.
- **A cache that stops repeats still pays once per distinct key.**
  `_LazyNodeMap` remembered each endpoint a relationship scan looked up, and
  every distinct endpoint was still its own query: up to 480 per search,
  200-420 ms of the graph arm on a 53k-chunk Postgres region. The scan knows
  its endpoints before it scores, so it `prime`s the map in one query (both
  the Python and the WASM scan). The same pass found the narrowing's type half
  scanning all 170k edges for `LOWER(type) LIKE` to test ten words; the
  vocabulary is read once per published generation and matched in Python.
- **numpy under a CPU quota bursts, then waits.** OpenBLAS starts one thread
  per *host* core, and a container limited to `cpus: 1.0` spends its period's
  quota in a burst and is throttled for the rest: the resident vector scan
  measured 9.5 ms p50 and **86 ms p95** with four threads, 29 ms flat with
  one, and under concurrent requests the tail is what everybody gets. The
  entrypoint now sizes `OPENBLAS/OMP/MKL_NUM_THREADS` to the cgroup quota (v1
  and v2) unless something set them. Found because the server-side vector
  time was three times the matmul it was made of.
- **`classes: undefined` adds and never removes.** react-cytoscapejs patches
  an element it keeps with `ele.json({ classes })`, and Cytoscape ignores an
  undefined there. So an element that once had a class kept it after the
  next render said it had none: a depth ring stayed after "Show all", and the
  first cut of the Columns layout left its bold edges and side labels behind
  on Concentric. Found by driving the real browser through Columns and back,
  then counting classes on the live canvas. `toElements` always emits a
  string now, and `""` clears.

- **A judge that reads less than the writer read calls the rest unsupported.**
  The acceptance gate first saw each cited document cut to 4,000 characters
  while the answer had been written from whole documents, so a correct answer
  scored grounded 0.34 and was sent to a 7.98 s rewrite on the first live run.
  The gate reads what the writer read now (`ACCEPT_DOCUMENT_CHARS`). The same
  shape as visuals reading 500-character previews: a second consumer of
  evidence must get the evidence the first one got.
- **An optimization that saves nothing can still cost something.** Relevance
  pruning looked free — one more question in a request already being made —
  and dropped 6–13 of 16 passages per answer. Measured, it changed answer time
  by nothing (the cost is output tokens, not input), and together with the
  low-effort draft it lost the one passage that named the mechanism a question
  asked about; either change alone kept it. Isolating the two took four arms
  of one question. It ships off.
- **A calibration set measures the labels you built, so check how you built
  them.** The first SciFact run showed "sufficient" evidence as passages cut
  at 700 characters — usually before the rationale an expert marked — and
  "accepted" answers that never said yes or no. Both lowered the probabilities
  of true positives and pushed the thresholds toward rejecting good work.
  Anchoring passages at the rationale, as retrieval would, and answering the
  question asked, moved them. A threshold optimizer is exactly as right as its
  cost model too: the label set had two negatives per positive, so equal costs
  picked 0.90 for acceptance, a rewrite for a third of good answers.
- **A beta endpoint fails like a beta endpoint.** The calibration run met a
  `503 Decision inference is unavailable` mid-batch. It is why a 5xx does not
  open the circuit (only 401/403/404 do) and why every gate's fallback is the
  path the loop had before the gate existed.
- **A config that sets a key pins it against every profile.** The agentic
  loop's intent and depth profiles apply only to keys the caller did not set,
  and `workflow_options`/`assistant.retrieval` from the config arrive as the
  caller's — so the flagship's `max_context_passages: 16` silently held every
  `long` answer to 16 passages where the long profile asks for 24, and no
  profile could widen it. Compose got its own namespaced block
  (`compose_options`) for exactly this reason; a new shape that needs different
  breadth should too, rather than a profile that will never fire.
- **A judge calibrated on one answer shape misreads another.** The accept
  gate's thresholds came from short SciFact answers. On a composed artifact it
  scored grounded p=0.01–0.06 on configurations a real validator accepted,
  every time — wiring documented parts together reads as unsupported claims —
  and acting on it rewrote a correct artifact into a fraction of itself; a
  responsive miss's rewrite dropped two requested components from another. The
  scores are still reported for compose and never acted on. Where an answer
  shape has a checkable form, check the form
  (`compose_review`) rather than trusting a judgement nobody calibrated for it.
- **An idle pooled connection can be dead, and nothing says so until it is
  used.** On Azure Container Apps the network closed every Postgres
  connection idle a few minutes, and the pool handed them out: five MCP
  writes in a row failed, one per dead connection, as a bare "Error executing
  tool" while Postgres logged nothing. `persistence/pg_liveness.py` pings a
  connection idle 30 s or more on checkout, asks for TCP keepalives, and a
  standalone read that still hits one is repeated once. A connection the
  *server* ends (restart, failover) carries SQLSTATE `57P01`, so "no
  SQLSTATE" alone was not the test for a dropped connection -- the first
  retry test passed only because its pool of two handed over the live one.
  Anything left reaches a caller as `STATE_STORE_UNAVAILABLE`, retryable,
  through both transports.
- **A record nothing reads is a record nobody knows is wrong.** Every sync
  wrote a `sync_events` row with the items it could not read, and
  `list_sync_events` had no caller outside the tests -- and ordered by
  `rowid`, which Postgres does not have, so its first real caller would have
  failed on the fleet. Ordering by `finished_at` instead exposed the next
  thing: it has one-second resolution, and a random event id made "the
  latest sync" a coin toss between two in one second, which the web
  connector tests caught one full run in two. Event ids are time-ordered now
  (`StateStore.new_sync_event_id`). A web
  collection kept 1 of 80 pages and every surface said `healthy`: the
  child's warnings went to a stderr read only on failure, and the reason sat
  in that row.
- **A job that finishes when the work is handed off says the wrong thing
  about the work.** On a fleet `start_sync_source` marks its job
  `succeeded` once the task is published, and an agent following the job did
  exactly what it was told. `wait_for_sync` is the answer for callers; the
  job's own meaning is unchanged, because it is public behaviour.
- **A heartbeat that shares the work's resources stops when the work is
  busiest, and then every reader calls the work dead.** On the Azure fleet a
  23,691-page web sync committed for another hour after its `sync_runs`
  heartbeat stopped at 00:41: `wait_for_sync` said `queued` about a sync the
  UI showed indexing, and a cancel would have been refused as "not running".
  The beat went through the sync's own connection pool, and a failed beat was
  logged at debug inside a child process whose output is read when it ends.
  `persistence/heartbeat.py` is the one mechanism now: `HeartbeatWriter`
  writes on a dedicated autocommit Postgres connection outside the pool (TCP
  keepalives, a 10 s statement timeout, replaced after a failure), and
  `Heartbeat` warns on the first failed beat and every sixth, and says when
  it recovers. The sync run and the source lease use it; the evaluation
  heartbeat no longer dies on its first failed write, and the queue claim's
  failures are warnings. `tests/test_heartbeats.py` holds a pool of one with
  an open transaction and asserts both beats still land -- each fails on the
  old code. Found by reading the row from inside the indexer container; no
  log said anything.
- **A fallback that scans is a capacity limit nobody wrote down.**
  `describe_document` found one document's in-links by asking the graph for
  in-edges, and the graph service's proxy had no such lookup, so on every api
  replica it read the *out*-edges of every document in the region instead:
  `neighbors_many`, 16 documents a call with every neighbour (chunks
  included) attached, all held in one list. Invisible at 1,300 documents;
  at 18,000 (one web collection grew) the api was OOM-killed (exit 137)
  after 218 s. The graph service answers `edges_batch` now -- endpoint pairs
  and link types, structural edges dropped on its side -- and an older
  service still gets the scan. `tests/test_inventory_relations.py` drives
  both describes through a `RemoteGraph` and fails if `neighbors_many` is
  called. The offline suite could not see it: `role: all` holds the graph.
- **A pass that drains a shared queue owes what it claims a job.** On the
  Azure fleet "Run now" on the Syncs page published a task, the indexer had
  just woken and was running its startup sync-all, and that pass drained the
  same queue -- so the requested sync ran inside a pass with no job, and the
  tray showed nothing for the four minutes it took (it was pressed twice).
  Startup syncs and beats are jobs now (`sync/background_jobs.py`), with a
  row per source. The in-process hook adapter had the same blind spot one
  level down: it took four arguments, so the engine never passed which
  source an update was about, and a several-source job filed everything
  under one placeholder row. Found beside it, the same run: `/ready` pinged
  the graph service with a fresh `stats`, whose type counts are a
  `GROUP BY` over every node -- past 2 s on a cold store during that sync, so
  a working graph service read as unreachable. A liveness question gets a
  `SELECT 1` (`ping`), never an aggregate.
- **A second facade over one process is a second copy of everything it holds.**
  The MCP server's `PheasantTools` built its own engine and `HybridSearch`,
  so on an api replica with `search.vector_store.resident` its first
  `search_context` loaded a second 478 MB vector matrix and the 2 GiB
  container was OOM-killed (exit 137): every agent's search took the region's
  api down for the minute it took to restart, while `POST /search` -- the
  app's own searcher -- worked hundreds of times beside it. Found taking MCP
  screenshots on the Azure fleet. The app hands MCP its vector searcher now
  (`create_mcp_tools(config, vector)`), and `tests/test_mcp_apps.py` holds the
  identity.
- **A setting whose default starts a process reaches every test that builds an
  app.** `artifacts.index_on_save` made every artifact a test saved through
  `create_app` spawn a real `pheasant sync` child. They outlived their tests:
  an HTTP/MCP comparison read one artifact `pending` and then `indexed`, one
  test's teardown waited ~5 minutes on its child, and a child that stalled
  held the finished CI job open for its 30-minute stall timeout (8-minute
  jobs became 35-38). The fixture config turns it off; a test that builds its
  own config has to say so too (`test_mcp_apps.py`), and the test of the
  setting uses a stub. Found from the gaps between timestamped lines in the
  CI log, then `--durations`.
- **A better judge can be worse at the question you ask it.** Decision 1.1
  matched Decision 1 on sufficiency and relevance and accepted answers that
  cite the wrong passage (accept AUC .832 against .935 on the same claims),
  because "is this supported by the passages it cites" let the support come
  from another passage. Asked about each cited passage alone
  (`assistant.decisions.citation_threshold`) it beats the older judge. The
  bars are separate because the lowest of many scores is low by chance: one
  shared bar refused 26 of 30 good answers with eight citations. Calibrate on
  answers with as many citations as real ones have. What a model accepts
  (effort levels, size field, query label) is `config/model_abilities.py`.
- **A test file name is a namespace too.** `tests/test_decision_gates.py`
  already held the `pheasant.decision` GateSet invariant, and writing the
  Decisions API tests to the same name replaced it; the new suite is
  `tests/test_decisions_api.py`. Check for the file before creating it.
- **A field named `source` is not always a source.** Graph *relationship*
  hits carried no `source_id`, so `criteria.source_of` fell back to
  `source` -- the edge's source *node* id -- and `exclude_sources` never
  dropped a relationship; the artifacts toggle's `exclude` returned a
  README's `references` edge. Both scans now report the edge's own
  `source_id` (the one `source_name` already filtered on), and `source_of`
  never reads `source` off a relationship. Found by the toggle's test, the
  first one to exclude a source the graph arm matched by an edge.
- **Work that takes minutes must not hold the page that started it.** A
  source export and an upload were requests the browser waited on, so the
  person waited too, and closing the panel or leaving the page lost the
  progress. Both are jobs now: `services/export_jobs.py` (`POST
  /sources/{name}/exports`, MCP `start_source_export`) writes the file to
  `/exports` -- the volume every api replica mounts read-write, so any
  replica serves `GET /jobs/{id}/download` -- and `api/upload_jobs.py`
  (`/sources/upload` with `background=true`) lands, registers and syncs
  after the files are received. Both are idempotent: an export is keyed by
  what it would contain (every selected document's id and sha256), so the
  same request returns the running or finished job, and an `O_EXCL` claim
  file keeps two replicas from writing one; an upload is keyed by its files'
  hashes while it runs, and `landing.store_upload` returns an existing file
  holding the same bytes under that name instead of writing `-2`. Watched
  through the jobs tray, `/jobs/{id}/events` (SSE), and
  `services/job_wait.py` (`GET /jobs/{id}/wait`, MCP `wait_for_job`, 55 s a
  call -- MCP progress notifications need an async tool, and every pheasant
  tool runs through the synchronous `anticipated` wrapper). The UI keeps
  uploads in flight and exports to save in `ui/src/state/background.ts`,
  which outlives every panel. `tests/test_export_and_upload_jobs.py`.
- **A page size for one transport is not a file size for another.** Source
  export pages by 32 MB because MCP carries the file inside its result, and
  HTTP's `download=true` sent each page as its own attachment: an uploads
  source of 48 documents arrived as seven zips, each holding a slice of the
  tree, and every test passed because the fixture fits one page. A download
  is one file now (`source_export.export_source_file`, written to a temporary
  file a document at a time and streamed, `MAX_FILE_BYTES` 2 GiB before a
  second), and the JSON answer keeps its pages; one writer serves both, so a
  source that fits one page gives the same bytes either way.
- **A filter by type silently drops the container types.** A ZIP member was
  listed only if its extension was an indexed type, and `.zip` is not one, so
  an archive inside an uploaded archive vanished with every unsupported file:
  `Remarkable_and_misc.zip` on Azure became a README and two PDFs, and the
  sync reported itself healthy. `sync/zip_archive.scan` now expands nested
  archives as folders (`outer.zip/inner.zip/a.pdf`, `MAX_ARCHIVE_DEPTH` 4,
  each inflated in memory up to `MAX_NESTED_ARCHIVE_BYTES`, entries counted
  across levels), the entry chain joined by `//` in `archive_entry_name`; a
  nested archive it cannot open, and an outer one, is listed with
  `archive_error` so the sync names it unreadable (whatever `include` says,
  since its contents are unknown); and each archive's summary (members,
  nested archives opened or not, skipped extensions) goes into the sync's
  `archives` detail and is logged at WARNING when something was left out,
  because `pheasant sync` configures no logging, so a sync child's INFO lines
  reach no log at all. `tests/test_nested_zip_archives.py`.
  Beside it: removing an uploaded archive's documents deleted nothing, since
  each member's row held it out "while the archive is there", so the archive
  stayed on the share for good and the first release to expand it would index
  inner members of an upload the person had removed. An uploaded archive with
  a removed member and no other document indexed is removed whole now
  (`sync/archived.emptied_archives`, read from rows so `admit` drops it before
  listing and `_delete_uploads` deletes the file after).
- **"Never recorded" is not "never happened".** The embedding fingerprint is
  written by the startup reconcile, and a fleet that scales to zero syncs
  nothing at startup, so the Azure region had none over 11,544 embedded
  chunks. `GET /models` said `not_indexed`, and worse, a switch to another
  embedding model read as an *introduction*: old vectors kept, no re-embed,
  new ones of another width written beside them. An unrecorded store was
  built by `models.default_embedding`, so once another entry is in force that
  is the space it is leaving (`embedding_selection.previous_space`, read by
  `reconcile_embeddings` and `ensure_space`). The status compares against the
  *selection*, not the process's config, which a replica that has not
  followed a switch yet still has pointing at the old model. Found by the
  first live check after deploying; every test region reconciles at startup.
  "Built by the default" was itself only true until the *default* changed:
  a slot created under `-large` and left by a new default (not a switch)
  read as built by `-small`, a startup reconcile recorded that over the
  3,072-wide table, and every query vector was refused for six days while
  `GET /models` said `ready` (an empty knowledge base, so nothing else
  noticed). A fingerprint is a claim and the table's width a fact:
  `embedding_selection.stored_space` lets a width the configured model does
  not produce overrule what was recorded, in `reconcile_embeddings`,
  `ensure_space` and the status (`tests/test_model_catalog.py`).
- **A missing field can be what is hiding a leak.** `Exclusion.admits`
  matched a hit's node id and its (source, path). A chunk or heading the
  graph arm reaches is its own node, with its file in `artifact_id` and no
  path, so a passage of an `@exclude`d document was admitted and cited, and
  the test asserting "no citation has that path" passed because the citation
  had no path at all. Filling `relative_path` on citations
  (`citation_targets.locate`) turned it red on CI. `admits` refuses a hit
  whose `artifact_id` is excluded now. An assertion that something is absent
  from a field needs the field to be present.
- **A DB-API method with the same name is not the same number of round
  trips.** pg8000's `Cursor.execute` waits for the server after Parse, after
  Describe and after Execute -- three round trips a statement -- and its
  `executemany` is that once per row, where psycopg sent one and pipelined.
  Invisible on loopback; at Container Apps' 10-40 ms a commit costs three
  times over. `pg_driver.Connection` writes the protocol messages itself (one
  round trip, `BEGIN` folded into the first statement, `executemany` one Sync
  per 1,000 rows) and reads with pg8000's handlers, and
  `tests/test_pg_driver.py` counts flushes so the property is asserted, not
  timed. Measured against psycopg in Linux containers: point reads and
  transactions at parity or better, a 300-row `executemany` 2-4x faster. A
  large result decodes in Python (about 1 us a value), so a 2,500-row read is
  ~1.5x psycopg's; hot-path results are tens of rows.
- **PDFium's character box is the advance *or the ink*, whichever reaches
  further.** An italic's overhang, DejaVu's `∣` and TeX's zero-width `\not`
  all came out wider than they are set, which moved the gaps the equation
  reader reads spaces and fences from. PDFium exposes no advance, so the
  native reader takes each upright glyph's advance from the builtin reader's
  `/Widths` where it read the same glyph at the same origin
  (`pdf_pages._BuiltinAdvances`). Three more of the same family, each found by
  diffing glyph dumps against MuPDF's: the text page *reorders* overlapping
  characters (the slash of `≠` must precede the `=`), so glyphs are put back
  in content-stream order via each character's text object; a synthetic
  oblique's skew is reported as an "angle", so "upright" is read off the
  matrix; and the font size excludes the matrix's scaling, so LibreOffice's
  squeezed parentheses are `size x sqrt(|det|)`. The exact TeX goldens are
  what made each visible.
- **A reader measured on Windows is a reader measured on the wrong wheel.**
  PDFium read the PostgreSQL manual at 0.6x MuPDF's speed on this Windows
  workstation and 2.1x in a Linux container -- the platform every deployment
  runs. Benchmark in the shape that ships.
- **A deployment file that imports the driver outlives the driver.** The
  Container Apps kits waited for Postgres with `python -c 'import psycopg;
  ...'` and created each slot's database the same way. With psycopg gone the
  first loop never ended, so the indexer, graph and logger failed their
  startup probes on dev while the api (which starts through the wake gate)
  came up, and the second loop, which runs in the background with its output
  discarded, would have failed silently for every new slot. Deployments call
  `python -m pheasant.deployment.database wait|ensure` now, and pheasant picks
  the driver. The general shape: a startup command is code, and it should
  depend on pheasant's surface, not on what the image happens to contain.
- **A lazy read of rows that a pending delete owns resurrects them.** The
  fleet writer's working set (`graph/working_set.py`) reads an edge pair from
  the rows the first time it is asked. A full sync removes a source's nodes
  and re-adds them in one delta, and until that delta commits the rows still
  hold the removed nodes' edges, which the commit's cascade then deletes. The
  working set hydrated them, `upsert_edge` found the edge already there and
  wrote nothing, and the cascade took it: one full sync on the hosted region
  left the source with 11 `indexes` edges for 1,505 documents, no folder
  `contains`, no `has_chunk`, and a fraction of its `mentions` and
  `references`. Every test passed, because only the row working set does the
  lazy read, and only a full sync over an existing graph puts a removed node's
  edges in its way. `_hydrate_pair` skips rows touching a node in
  `_pending_removed_nodes` now, which is what the resident graph does by
  forgetting them at once; `tests/test_row_writer.py` runs two full syncs on
  both backends and compares with the resident writer.
- **A dump from an image with extensions carries them, and their data.** A
  `pg_dump` of a pheasant database on the TimescaleDB image holds `CREATE
  EXTENSION timescaledb`, its comment, and the rows of `_timescaledb_catalog`
  (extension config tables), none of it pheasant's; restoring into an image
  without the extension fails on the first. `restore.sh` restores through a
  filtered TOC list, and the `COMMENT - EXTENSION` spelling is what the first
  filter missed.
- **A slow first answer is not the arm you suspect until a span says so.**
  The Azure region's first search after a wake took 11.9 s and was taken for
  the vector arm warming up. The vector matrix was resident in 1.7 s, before
  the api accepted a request; a vector-only search was 0.2-0.5 s. The cost
  was one graph-service statement, the graph arm's candidate fetch (up to
  2,000 `graph_nodes` rows, each its own page), at 3-7 s for every *new*
  query and ~100 ms once its pages were cached: Postgres on NFS-backed Azure
  Files with the default 128 MB `shared_buffers`, which is all `autoprewarm`
  restores after a wake. Locally, on a fast disk, the same statement was
  15-210 ms first and repeat alike, which is why the suite could not see it.
  The api now reads the search path's tables into cache at boot
  (`persistence/prewarm.py`, from `search/keep_warm.py`), and its first canned
  search runs at once rather than after a 30 s beat. Found by timing each arm
  alone on prod and reading the spans per `OperationId`.

- **A cache refreshed from committed rows is wrong while another writer's
  delta is pending.** Once a full sync released the commit lock between
  batches, another source's commit could run its cross-source pass mid-sync,
  and `ReferenceCatalog.refresh` read the dirty nodes and their out-edges from
  the rows: a re-added file and its import stubs, still pending, read as
  absent, and the pass cleared their dirty marks, so the full sync's own pass
  redrew nothing the clear's cascade had taken. One full sync on the hosted
  region lost 2,316 of 7,602 `imports` edges, every other type intact, found
  by comparing the graph baseline before and after. The catalog reads through
  the working set now; `tests/test_row_writer.py` interleaves the pass.
- **A logging handler's `flush` can run under `logging`'s own module lock.**
  `logging.config.dictConfig` shuts every handler down holding that lock, and
  uvicorn calls it at start. `telemetry/log_export.LogExport.flush` waited for
  the OTLP log exporter, whose HTTP client checks a log level -- which needs
  the same lock -- so every region with an OTLP endpoint and the SDK installed
  hung before serving its first request. No test configured an endpoint and
  then reconfigured logging; it was found by pointing a demo at a
  local collector. `flush` never waits now, `drain` (from `Tracing.flush`)
  does, and `test_reconfiguring_logging_with_an_exporter_attached_does_not_deadlock`
  runs it in a child, because a hang cannot be caught in-process.
- **One lock for every person makes every read as slow as the slowest one.**
  Builder, entity cards and composed-KB reads shared one region-wide exclusive
  advisory lock, reads included, and the Graph page's entity card held it for
  194 s on prod while it walked every document's edges: opening Builder took
  155 s behind it, and nothing logged a wait. Reads take no lock now; a write
  takes the shared region lock plus its owner's (`persistence/fluid.lock`), and
  only removing a knowledge base takes it exclusively. The card reads its own
  mentions' edges. `tests/test_composed_kb_everyday.py` holds the locks and
  times the reads. The same report found every route a composed KB refused:
  `kb_scope.bind_home` answers those as one of its origins (`fluid_cut.home`).
- **A save that needs a home must not borrow one.** A report saved in a built
  knowledge base first went to one of its origins, so everyone who could open
  that origin had it and its author could not find it. A built one now has its
  own storage (`services/composed_storage.py`, table `composed_storage`): a
  `knowledge_base_lifecycle` row of kind `composed`, made on the first save,
  upload or source, holding `<name>~artifacts`, `<name>~uploads` and every
  source registered from inside it (quick add, the wizard, web pages, captures,
  and an extension with `owns_sources`, which GTM sets). `kb_scope.resolve`
  answers it only inside `kb_scope.bound_storage`
  (`api/composed_binding.py` for HTTP, `mcp_server/kb_binding.py` for MCP), so
  no name reaches another person's; every listing of lifecycle rows leaves the
  kind out; and `fluid_cut.resolve` adds its documents to the owner's cut
  outside the digest, so an upload indexing mid-answer does not refuse it.
  `tests/test_composed_kb_storage.py`.
- **`pg_restore --clean` cannot replace a partitioned table.** It drops each
  partition's inherited key by name and PostgreSQL refuses, so once companies
  had partitions every in-place restore failed, after `/state` had already been
  moved aside. `restore.sh` drops the tables first, in the restore's own
  transaction, and moves files only once the database is back. The script's
  tests use a fake `pg_restore`; the offline drill found it.
- **PostgreSQL's `AVG` is a `numeric`, and `numeric` is not a JSON number.**
  A telemetry overview returned it as it came, the payload carried a
  string, and the Admin tab crashed calling `toFixed` on it. Every aggregate a
  surface returns is converted where it is read, and the test asserts the types.

- **A row security policy is part of every plan, and the planner guesses at
  it.** `current_setting(...) IN ('*', workspace_id)` is estimated to admit
  0.5% of rows and admits all of them, so on a policied region the BM25 scan
  looked dearer than fetching a source's rows and sorting them by `<@>`, which
  scores each chunk standalone: 18-26 s against 0.1 s on 62k chunks, 13-15 s
  on prod, with the SQL and the metric (`path="index"`) unchanged. The policy
  is a `CASE` now (estimated at half), and the lexical scan does not depend on
  estimates at all: `pg_driver.planner_settings` sends `enable_sort`,
  `enable_seqscan` and `enable_material` off with that one statement, in the
  same round trip. JIT is off for every connection, because one inflated
  estimate bought 7 s of compilation for a 20 ms query. Two siblings: `@@` is
  not leakproof, so under forced policies the GIN index was never used and
  every graph search read the whole node index (`workspace_rls.
  _indexable_text_match`, superuser only); and a `unfenced` fallback scored
  the corpus (now at most 2,000 rows). A test database is owned by a
  superuser, who bypasses policies: assert a plan as the app role
  (`tests/test_search_plans_under_row_security.py`).
- **A scope sent with every transaction is sent to databases it does not
  describe.** The fleet directory is another database, and its DDL ran as the
  request's app role; a failed open leaked a pool and was retried
  on every request. Its backend is `scoped=False`, and a failure waits 60 s.
  The scope is also a query, so `SET TRANSACTION` after it is refused:
  `Backend.begin_snapshot` opens the transaction at its isolation level.

- **On network storage a page read alone is a round trip, so count the reads
  a query waits for.** One cold graph search read ~3,500 pages of a 110k-node
  graph, half of them one primary-key lookup at a time; warm it was
  milliseconds, so only prod showed it. `graph_rows.read_ahead` fetches
  many nodes as a bitmap scan with `effective_io_concurrency`, which asks for
  heap pages before they are needed (the same rows, ~500 single reads), and
  the edge vocabulary seeks `idx_graph_edges_type` once per type (19 pages)
  where a `DISTINCT` read the whole edge table after every commit. A graph
  arm past 3 s is skipped in a hybrid search (`arms_skipped`, outcome
  `skipped`); a graph search on its own is not.
  Whatever compares or stores a search passes `complete=True`, which has no
  limit, and treats `arms_skipped` as unknown, never as a changed corpus
  (`tests/test_skipped_graph_arm.py`).
- **A substring match under a row policy reads every row, whatever index
  exists.** The relationship half of the graph arm asked `LOWER(label) LIKE
  '%word%'` of every node: 0.6-2 s a search at 227k nodes, and reading only
  the labels was no faster, because the time is the comparison. `LIKE` and
  `lower` are not leakproof, so a trigram index is never used under forced
  policies. `persistence/label_index.py` indexes the two and three letter
  pieces of each label through pheasant's own `pheasant_label_parts(text)`, marked
  leakproof because it cannot raise or say anything about a row, and matched
  with `@@`, which already is. The `LIKE` stays as the exact check, so the
  relationships are the same ones: 8 ms. A knowledge base with few edges is
  read from its own (`idx_graph_edges_source_id`) instead, because a common
  word matches thousands of labels that belong to others. Measure as the serving role, never as
  the superuser: the first plan looked right and would have changed nothing.
  Until the index is built (beside the writers) or without a superuser, a
  search reads as before (`tests/test_search_plans_under_row_security.py`).
- **`CREATE INDEX CONCURRENTLY` waits for every open snapshot, and a process
  waiting for a lock has one.** Built inside the boot migration, it waited for
  the other starting processes, which waited (`SELECT pg_advisory_lock`) for
  the schema lock its own process held. Postgres sees two sessions and no
  cycle, so every start on prod ran to the 120 s timeout. A search index is
  built by `sync/index_builder.py` now: on the indexer, after it serves, under
  a lease, cancelling itself when a process is starting or anyone waits on it.
  A migration never builds one concurrently, and a repeat start waits for no
  writer (`tests/test_concurrent_starts.py`).
- **A catalog query by name alone finds the view of that name too.** The
  dated views (schema pheasant_asof) are called `chunks` and `chunks_fts` like the tables
  they stand in for, so `pg_class.relname = 'chunks_fts'` returns two rows in
  no promised order. A new workspace's partition would then sometimes lose lz4
  (`workspace_rls._compression`). Name the schema, or use `to_regclass`. It
  passed locally and failed on CI, because the order depends on the plan.
- **A slow search can be somebody else's scan.** A text search took 9.7 s and
  its statement takes 20-45 ms once cached. Three background reads kept pushing the index out of
  Postgres's 128 MB cache: each `change_feed` reader went over all 58k
  `sync_events` every 15 s, the corpus word count read every passage every ten
  minutes, and GTM parsed each company's JSON every round. A reader now looks
  back an hour and over everything every ten minutes (a late stamp is still
  found), the word count samples `VOCAB_SAMPLE_ROWS`, GTM skips a source whose
  rows have not moved, and `PHEASANT_POSTGRES_SHARED_BUFFERS` is 320 MB. Watch
  `pg_stat_activity` while the search runs, not only its own plan.
- **A graph lookup that is a dict read here is an HTTP request on a fleet.** The
  company names under an answer read each mention with `graph.nodes.get`: 1,141
  requests one after another for 16 cited articles, 23 s after the answer was
  written, and nothing recorded it because the receipt was timed before it.
  `RemoteGraph.remote_nodes` (`nodes_batch`) takes 500 at a time, and the receipt
  now covers the whole answer. Only a region with a graph service shows this.
- **A warm-up that quietly does nothing looks like a cold disk.** `prewarm` never
  ran on a policied region: the app's role may not create `pg_prewarm`, and the
  refusal was a debug line. It also read only the partitioned parent of
  `chunks_fts`, which is empty. The owner's migration installs it now
  (`prewarm.install`), partitions are read with the BM25 index first, and a server
  without it logs a warning.
- **A background thread in a serving process sees only shared rows.** Row
  security treats a process as the system until `serve_requests()`; after it, a
  thread that names no scope reads as a request by nobody. The link recovery
  poller ran that way inside `serve --role indexer`, so a private knowledge
  base's links were owed for ever, with no log line, and its "still loading"
  card never left the phone's chat. A new background thread enters
  `workspace_scope.pool()` and `workspace_scope.system()`, as the embedding
  catch-up does, and its test calls `serve_requests()` first.

---

## 7. Pointers

- **Architecture:** `docs/architecture.md` · **Graph taxonomy:**
  `docs/graph_model.md` · **Config:** `docs/configuration.md`
- **Setup:** `docs/how-to/setup.md` (the wizard is `src/pheasant/setup_wizard.py`)
- **Exa search, query/cost log, Websets:** `docs/how-to/exa.md`
- **MCP:** `docs/mcp_tools.md`, `docs/mcp_client.md` ·
  **HTTP:** `docs/reference/http-api.md`
- **Scale:** `docs/how-to/capacity-planning.md`,
  `docs/how-to/worker-fleet.md`, `docs/how-to/indexing-performance.md`
- **Security:** `docs/security.md` — the trust model for one container, the
  fleet's three boundaries, and which startup refusals enforce them
- **Analytics/exports:** `docs/how-to/parquet-exports.md`,
  `docs/reference/export-schema.md` (the contract an outside reader gets)
  — `/exports` is a named volume an outside reader mounts; nothing is
  served over HTTP
- **Records:** `docs/artifact-records.md`, `docs/how-to/agent-records.md`
- **Observation & formation:** `docs/observation-and-formation.md` — the two planes,
  the log tier, and the two combination designs that were rejected
- **Evaluation:** `docs/knowledge-effectiveness.md` — the evidence taxonomy,
  the cohort split, the ablation matrix, the gates, and what it refuses to claim
- **Public benchmarks:** `docs/benchmarks.md` — the free set, how to read it,
  what would stop a release, and why it only reports
- **Tuning:** `docs/retrieval-tuning.md` — the stage model, why re-fusion makes
  a parameter search affordable, and the gates that keep a winner from being
  promoted by its own evidence
- **Readiness:** `docs/stress-test-readiness.md` — the capability contract, the
  probes that turn a claim into evidence, the four go/no-go gates, and the two
  capabilities this build declares it does not have
- **The agent:** `docs/how-to/talk-to-the-agent.md`, `docs/how-to/corrections.md`,
  `docs/how-to/agent-safeguards.md`, `docs/how-to/agents-share-knowledge.md`
- **Deployment:** `docs/deployment.md` (every way to run it),
  `docs/pheasant-kb/`

`tests/test_docs_current.py` fails when a route or MCP tool is undocumented, a
relative link in the docs is broken, or a page is reachable from no other.


### Upkeep

One caretaker per installation tidies, holds, repairs and reports (`upkeep/`,
`services/upkeep.py`; `GET /region/upkeep`, `/region/upkeep/run`, `/holds/*`,
`/repairs`, MCP `region_upkeep`, Admin -> Health; `docs/how-to/upkeep.md`).
**A new table or folder owes an entry in `upkeep/registry.py`** (owner, kind,
rule); an extension declares its own through `Extension.upkeep`.
`tests/test_upkeep_registry.py` fails on a missing one. Do not add a second
beat, prune or sweep: add a rule or a task. `sync/scheduler.py` only syncs.
An unused file is seen twice a day apart, then moved to `.pheasant-held/`
beside where it was for 14 days, and restoring is a rename. Only a person
removes documents, sources, notes and saved work; audit, usage and feedback
rows have no removal path. An installation with documents previews for a week.
`upkeep/pressure.py` is the one answer to "is there room": lanes, batches,
exports, history and writes (507 `DISK_FULL`) ask it. `deployment/watchdog.py`
ends a process whose own `/health` stops answering. Tests get a roomy fake
machine from `conftest._roomy_machine`.

### Artifact transition

`artifacts/` is the canonical home of scoped assertions and retrieval policies.
The `memory/` package, the `/memory` routes and the `memory_*` tools are gone.
Calls use `/artifacts/records`, `record_artifact`, and
`artifact_policy`; old persisted IDs and `memory_*` derived tables stay stable.
`artifacts.learning` owns the prior formation, steering, compaction, synthesis
and validity policies (`config.memory` aliases the same object).

Legacy source adoption is additive and in place; the original definition is
recorded once. No shipped config declares `agent-memory` any more: the first
record creates `artifact-records` under `/state`, and a process that does not
index (an api replica, `/state` read-only) hands the record file, and a
retirement's rename, to the indexer through `artifact_outbox`
(`services/artifact_records.indexer_writes`, `sync/artifact_projection`). A
region that has `agent-memory` keeps it through its registry row and writes
`/memory` in place. Published versions/receipts live independently of durable jobs.
The scheduler prunes terminal job history after `artifacts.job_retention_days`
(default 30); published outputs survive until deprecated/replaced. **Clearing a
job dismisses it** (`durable_jobs.dismissed_at`): gone from every listing, still
read by its id until that retention. The tray's Clear used to delete the row,
and on production a person clearing it 14 s after an agent's
`compose_artifact` finished turned the agent's `get_job` into "Unknown job"
(the store is authoritative for a finished job, so the process's own copy was
not consulted; `job_publication.lookup` now falls back to it).
`tests/test_jobs.py`. Saved base
ranking bundles can be applied after reconfiguration and job deletion. Evidence
numbering/rendering is centralized in `services/artifact_evidence.py`; preserve
original code file bytes and carry local-to-global maps. See
`docs/how-to/artifact-migration.md` and `tests/test_artifact_transition.py`.
