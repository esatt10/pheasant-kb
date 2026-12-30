# Company workspaces

A workspace is one company's share of a region. It holds that company's
pooled knowledge bases, their sources, documents, chunks, vectors, graph,
sync history, settings and usage, and nothing it holds is visible to any
other workspace. Many companies share one api, indexer, worker fleet,
database, queue and vector store; no workspace adds a database, a queue or
a search engine.

A region with one workspace behaves exactly as before: the configured
knowledge base is the **default workspace**, whose id is
`config.knowledge_base_id`, and everything already stored belongs to it.

## How isolation is enforced

- **Rows.** With `storage.row_security: true` (the pheasant-kb default),
  every content, sync and settings table carries `workspace_id` (and
  `kb_id`), and PostgreSQL `FORCE ROW LEVEL SECURITY` admits only the rows
  of the workspace a transaction names. The application connects through a
  non-owner role (`pheasant_app`), so the policies apply to it too. Each
  transaction names its workspace with a per-transaction setting sent in the
  same round trip as its first statement.
- **No workspace reads nothing.** A request that resolves to no workspace (a
  person from a tenant no workspace is bound to, a suspended workspace) is
  bound to the empty workspace, and every policy refuses it.
- **Text search per workspace.** `chunks_fts` is list-partitioned by
  workspace, each partition with its own BM25 index, so a company's scores
  come from its own documents' statistics and its searches read only its
  partition.
- **Indexes under the policies.** PostgreSQL uses an index for a filter on a
  policied table only when the filter's operator is marked leakproof, and the
  full-text match (`@@`) is not. The migration marks its two functions
  (`ts_match_vq`, `ts_match_qv`) `LEAKPROOF` in pheasant's database: they
  return a boolean and never quote a row in an error, so no refused row is
  revealed. That takes a superuser, which the shipped Postgres gives pheasant;
  on a server where pheasant's role is not one, the start logs the statements
  to run once, and until then a graph search reads the whole node index.
  Finding a word inside a relationship's label works the same way, through
  pheasant's own function `pheasant_label_parts`; its index is built after the
  start, beside the writers, and searches read every label until it exists.
- **Scoped arms.** The text and graph arms filter a multi-source scope inside
  their own queries, as the vector arm already did, so a small knowledge base
  is not cut from a shared top-k.
- **The operator pool.** Background work (syncs, the beat, migrations) and an
  operator admin run in the pool, which reads every workspace. Settings that
  govern the shared machinery -- the kill switch and spend limit, model
  prices, the embedding model, the default sync cadence and the session
  policy -- are pool settings only an operator admin changes.

## Sign-in: one tenant, one workspace

An Entra tenant binds to at most one workspace. A person signing in from it
is served in that workspace and nowhere else, and `group:organization` in a
document's sharing means that tenant only: a guest from a connected tenant
that is not the workspace's own does not inherit it.

A tenant that no workspace is bound to is served by no workspace, not by the
default one. If the directory of workspaces cannot be read, requests are
refused with `503 WORKSPACE_DIRECTORY_UNAVAILABLE` and can be retried.

## What a company's Admin can do

| Inside their own workspace | The operator only (`OPERATOR_REQUIRED`) |
|---|---|
| Sources, documents, syncs, reports, watches | Creating, placing and suspending workspaces |
| Granting and removing access for their tenant | Connecting organizations, disabling people, session policy |
| Connecting accounts and keys | The region's configuration, model keys, prices, embedding model |
| Their usage, jobs and audit events, exports included | Spend limit, kill switch, telemetry, upkeep |
| Their knowledge bases' visibility and members | Evaluation and retrieval tuning, which rank for everyone |

`security/operations.py` is the list, and HTTP and MCP both ask it. A person of
a company also sees `GET /config` without addresses, paths, sources or raw
YAML.

**Connected accounts** belong to the workspace. A source reads with its own
company's account and never with a token from the region's environment. A
browser sign-in finishes in the workspace that started it, once, and only while
the person who started it still has the role and the workspace is active.

**Audit events** carry the workspace that acted. Events from before this
release name no workspace, so only an operator sees them.

## Suspending a workspace, and what stays

Suspending stops every read and every new sign-in for the company at once on
the process that did it and within 5 seconds on the others. Nothing is
deleted. What the region still holds for a suspended workspace: its documents,
passages, vectors, graph, versions and history, reports and watches, sealed
connections, access grants, usage totals and audit events, plus every backup
taken while it was active. Usage totals and audit events cannot be deleted by
design. Removing each knowledge base purges its content after
`knowledge_bases.purge_grace_hours`; there is no single operation yet that
removes a company and reports what is left.

## Create and connect a workspace (operator admin)

| Step | HTTP | MCP |
|---|---|---|
| Choose its fleet stack | `POST /workspaces/placement {workspace_id}` | `workspaces(action="place")` |
| Create it, bound to a tenant | `POST /workspaces {workspace_id, name, tenant_id}` | `workspaces(action="create")` |
| Give it a knowledge base | `POST /knowledge-bases {name, workspace}` | `create_knowledge_base(workspace=)` |
| Make that its home | `PATCH /workspaces/{id} {home_kb}` | `workspaces(action="update")` |
| Let the tenant sign in | `POST /access/organizations {tenant_id, workspace}` | `connect_organization(workspace=)` |
| Suspend it | `PATCH /workspaces/{id} {status: suspended}` | `workspaces(action="update")` |

`GET /workspaces/current` (MCP `workspaces`) tells any caller which workspace
it is served in; the web UI shows its name in the top bar.

## Fairness

- **Indexing.** Queue subjects are `<subject>.w.<workspace>.p.NNN` for a
  workspace other than the default (whose subjects are unchanged), and the
  indexer claims workspaces in turn, then knowledge bases within one, so a
  company syncing a large source does not hold the queue for the others. The
  commit mutex stays: one writer per knowledge base.
- **Search.** Admission to the search path queues by workspace and serves
  workspaces in turn; within one workspace it is first come, first served.

## Placement across a fleet

`fleet.unit_capacity` (80) workspaces fit one stack. `fleet.placement:
fill_first` puts a new workspace on the fullest stack with room, so stacks
fill one at a time; `spread` picks the emptiest. Placement is recorded in the
fleet directory, and creating a workspace records the stack it was created
on. When every stack is full, placement answers `409 WORKSPACE_NO_CAPACITY`.

## Usage per workspace

`usage_daily` carries `workspace_id`, and three meters join the existing
ones: searches, chunks indexed (passages written by syncs, re-indexing
included) and chunks stored (sampled once a day). `GET /usage`, MCP
`get_usage` / `export_usage` (`workspaces.csv`) and Admin > Usage > By
workspace show them; an operator sees every workspace, anyone else their own.

## Known limits

- The `tsvector` fallback cannot use its GIN index under row security, so a
  search that falls back to it scans its workspace's rows.
- Shared graph nodes that belong to no source (a shared entity, an external
  reference stub) belong to the default workspace; a company's graph walks
  do not reach them.
- A pool (operator) BM25 search ranks each workspace's partition with its own
  statistics, then merges.
- A workspace's content lives in pooled knowledge bases (`<kb>~<source>`
  sources); the configured knowledge base's sources are the default
  workspace's.
