# Knowledge bases on one region

A region can hold many knowledge bases at once. Each one has its own sources,
documents, artifacts and answers, and all of them share the region's api,
indexer, workers, database, queue and vectors. Creating one provisions
nothing: it is a row, and it is usable the moment the call returns.

This is the *pooled* way to have several knowledge bases. The other is a
[fleet](hosted-regions.md), where each knowledge base is a whole stack of its
own. Use a fleet when a knowledge base needs compute, people or a spend limit
of its own. Otherwise, use the pool.

## The configured knowledge base

The region's own knowledge base (`pheasant.name`) stays exactly as it was.
Its id is `config.knowledge_base_id`, its sources keep their names, and every
surface that names no knowledge base answers from it. A region with no pooled
knowledge base behaves byte for byte as it did before this feature existed.

To call it something else, set `pheasant.display_name` rather than changing
`pheasant.name`: the id keys every stored row, so a new `name` starts an empty
knowledge base beside the old one's data. With `display_name: kb-personal` on a
region whose `name` is `pheasant-kb`, the switcher and every listing show
`kb-personal`, the id stays `pheasant-kb`, and `kb-personal` names it on every
surface (`/k/kb-personal/`, the header, MCP). A pooled knowledge base cannot
take that name.

## Create one

| Surface | How |
|---|---|
| Web UI | The knowledge base menu in the top bar, then **New knowledge base…**, or Admin → Knowledge bases → **New knowledge base**. Give it a name, how long to keep it and, optionally, sources one per line. **Create and switch** opens it. |
| MCP | `create_knowledge_base(name, ttl_days=…, sources=[…])`. Where the region is not in a fleet, `placement` defaults to `pool`. |
| HTTP | `POST /knowledge-bases` with `{"name": "q3-launch", "ttl_days": 7, "sources": ["https://…"]}`. |

A name is 3 to 48 letters, digits or hyphens (it is slugged, so `Q3 Launch`
becomes `q3-launch`). `sources` takes what the Add box takes: a path, a URL or
`gdrive:…`. `template: copy` with `copy_from` re-registers another knowledge
base's sources in the new one (they are indexed again, not shared).
`visibility: owner` hides it from everyone but its creator and Admins.

Creating, changing and removing need `sources.manage`. Changing a knowledge
base someone else created needs `security.manage` too.

## Who can open what

Each pooled knowledge base is open to one of three groups:

| `visibility` | Who can open it |
|---|---|
| `everyone` | Everyone with access to this region |
| `members` | Its owner, its members and the region's Admins |
| `owner` | Only its owner and the region's Admins |

The configured knowledge base is always `everyone`; the region's grants
(Admin → People and access) decide who that is.

**See it in one place.** Admin → Knowledge bases → *Who can open what* lists
every knowledge base the caller can see with who can open it, its owner and
members, and a warning wherever a setting does not do what it reads as doing:
a `members` knowledge base with no members and no person as owner (one made
with the region's API token) opens for Admins alone. For an Admin it also
lists each person and group the region knows and the knowledge bases each can
open. The same map is `GET /knowledge-bases/access` and MCP
`list_knowledge_bases(access=true)`; one knowledge base's entry is
`manage_knowledge_base(action="access")`.

**Change it in one step.** Visibility, owner and members change together:
`PUT /knowledge-bases/{id}/access` with any of `visibility`, `owner` (a
sign-in name or email to hand it to), `add_members` and `remove_members`, or
MCP `manage_knowledge_base(action="set_access", …)`, or the card's controls in
that view. Every part is checked before anything is written, so a mistyped
member leaves it as it was, and repeating a change changes nothing more. Its
owner or an Admin may change it; each change is in the audit trail. Creating
one in the switcher's **New knowledge base…** offers the visibility and its
first members, and the switcher marks a knowledge base that is not open to
everyone with a lock.

## Use one

Every operation reads the knowledge base it applies to in this order:

1. an explicit `knowledge_base` argument (MCP tools that take one, HTTP routes
   with `kb_id` in the path);
2. the request's binding: a `/k/<kb>/` prefix on the path, or the
   `X-Pheasant-Knowledge-Base` header (an empty header binds nothing);
3. the configured knowledge base.

So an agent can pass `knowledge_base` to each tool, and an HTTP client can
send the header or prefix its URLs, and nothing else changes. The web UI
keeps the open knowledge base in the browser and sends the header with every
request; switching in the top bar resets what the page has loaded.

Inside a pooled knowledge base, sources are stored as `<kb>~<name>` and every
surface shows them as `<name>`. Search, answers, documents, the taxonomy
view, sync, exports, quality and archive all see only that knowledge base's
sources. The configured knowledge base never sees pooled sources. A source
name from another knowledge base is refused as `UNKNOWN_SOURCE` (404), and an
unknown or removed knowledge base as `UNKNOWN_KNOWLEDGE_BASE` (404).

The graph views (`/graph`, its neighbours, slices, paths and diagnostics)
show a pooled knowledge base the nodes and edges of its own sources, and the
configured one everything else; a shared entity with no source of its own
shows in the configured view only. The summary on the Graph page is kept per
published graph and knowledge base, so an unchanged graph is summarized once.
The whole-graph exports (`/graph/export/*`) and a `/taxonomy` that names no
source are still refused inside a pooled knowledge base with
`KNOWLEDGE_BASE_SCOPE_UNSUPPORTED` (409); name one of its sources. A composed
knowledge base can be exported: it gives the nodes of its selected files.

To send a knowledge base to someone else as one file, see
[Knowledge packs](knowledge-packs.md).

### An MCP URL per knowledge base

An agent connects to the knowledge bases it should act on, by URL:

| URL | Serves | `knowledge_base` on a tool |
|---|---|---|
| `/mcp` | the region, as always | optional, the configured one by default |
| `/k/<kb>/mcp` | one knowledge base | optional and filled in; naming another is `KNOWLEDGE_BASE_NOT_SERVED_HERE` (403) |
| `/mcp/workspace` | every knowledge base you can see | left out of a search: all of them (below); required on any other tool that acts on one (`KNOWLEDGE_BASE_REQUIRED`, 422) |
| `/mcp/workspace?kb=a,b` | a selection | as the workspace, over `a` and `b` only; a selection of one behaves as that knowledge base's URL |

The instructions an agent receives on `initialize` say which of these it
connected to. Profiles compose with each (`/k/<kb>/mcp/agent`,
`/mcp/workspace/agent`), and `GET /mcp/info` lists the URLs as
`knowledge_base_urls`, with a client config for each. A stdio server takes
the same choice as `pheasant mcp --knowledge-base <kb>` or
`--workspace [a,b]`, and `pheasant client-config` writes it.

### Searching several knowledge bases at once

`search_context` and `search_context_batch` with no knowledge base on the
workspace URL, or `POST /search` and `/search/batch` with
`knowledge_bases: ["*"]` (or names), run **one** retrieval over the chosen
knowledge bases' sources, not one per knowledge base
(`services/workspace_search.py`). It fetches up to three times
`max_results` (at most 100), and each knowledge base holds
`ceil(max_results / n)` of the results, in rank order, then gives back what it
does not use. Every hit names its `knowledge_base`, and `workspace` says which
were searched, each one's share and how many hits each returned. It spans at
most 50 knowledge bases, reads no live sources, and runs as the region (each
knowledge base's own settings, such as web research, apply only when it is
searched by name). A knowledge base the caller cannot see is `404`.

## Lifetime

A knowledge base is *long-lived* (no expiry) or *short-lived* (`ttl_days`).

| Status | Meaning |
|---|---|
| `active` | Readable and writable. |
| `archived` | Read-only, its sources paused. Set by **Archive**, or by the scheduler beat when `expires_at` passes on one that is not pinned. **Restore** makes it active again. |
| `purge_scheduled` | **Remove** was asked. Read-only until `purge_after` (`purge_grace_hours`, 14 days by default); **Keep it** (`cancel_purge`, `POST …/cancel-removal`) puts it back to `archived`, and **Restore** then makes it active. |
| `purged` | Its sources were removed the way any source removal goes (local, or a queued `delete_source` task on a fleet). The row stays as the record. |

The beat that archives and purges runs wherever the scheduler runs. A purge
that fails part way stays `purge_scheduled`, and the next beat removes what is
left. Pinning a knowledge base keeps it from expiring.

An Admin (`security.manage`) can skip the grace period: **Remove now**
(`POST /knowledge-bases/{id}/remove-now` with `{"confirm": "<id>"}`, MCP
`manage_knowledge_base(id, "remove_now", confirm=id)`) removes its sources at
once through the same purge the beat runs. The knowledge base's id must be sent
again as `confirm`, because nothing brings it back; without it the answer is
`422 REMOVAL_CONFIRMATION_REQUIRED` and nothing changes. Each one is an
`audit_events` row (`knowledge_base.removed_now`) naming its sources and the
grace period it skipped. On a fleet the source removals are queued
`delete_source` tasks, so the answer can read `purge_scheduled` with
`finished: false` until the indexer has removed them and the next beat marks it
`purged`.

MCP: `manage_knowledge_base(knowledge_base, action)`, where `action` is
`describe`, `update`, `archive`, `restore`, `remove`, `remove_now` or
`cancel_removal`.
HTTP: `GET`/`PATCH`/`DELETE /knowledge-bases/{id}` and
`POST /knowledge-bases/{id}/archive|restore|cancel-removal|remove-now`.

## See all of them

`GET /knowledge-bases` (and MCP `list_knowledge_bases`) lists every knowledge
base the caller may see, the configured one included, each with its kind,
status, documents, bytes, sources, last sync, owner and expiry.
`GET /knowledge-bases/overview` (`list_knowledge_bases(overview=true)`,
`security.manage`) adds the last seven days' requests per knowledge base,
totals, what expires soon and the settings. Admin → Knowledge bases shows it.

Each entry also carries `storage`: its passages, the bytes its vectors take on
disk and in memory (vectors × dimensions × 4, or one byte with
`resident_dtype: int8`), an estimate of its share of the database's content
tables (their size shared by passage count), the embeddings it avoided in the
last 30 days because a passage with the same text was already embedded, and,
for a pooled one with `pooled_limit_gb` set, how much of that limit it uses.
Model spend stays the region's: the monthly limit reads it that way, and
splitting it would let one knowledge base's share hide another's.

## When to add capacity

Two measures say which part is short, and neither is a guess:

- `pheasant_index_queue_depth` stays above zero for more than a few minutes:
  syncs wait for preparation. Add workers (`PHEASANT_WORKERS`).
- `pheasant_commit_authority_saturation` stays above 0.8: the one indexer is
  busy committing, and more workers will not help. Move the busiest knowledge
  bases to their own region (`pheasant shard plan --emit`).

An autoscaler rule on the first and an alert on the second are enough; the
api scales on requests as before.

## Settings

`knowledge_bases` in the config (see [configuration](../configuration.md)):
`enabled`, `default_ttl_days`, `purge_grace_hours`, `max_pooled`,
`pooled_limit_gb`. A running
server reads them per call.

### Workspace or knowledge base

Every runtime setting the region keeps declares its scope
(`services/setting_scopes.py`), and `GET /settings/scopes?knowledge_base=<id>`
lists them with the values in force:

| Scope | Sections | Who it reaches |
|---|---|---|
| Knowledge base | web research (`mode`, `keep`, `max_pages`, `results_per_search`), answer reuse (`mode`, `ttl_seconds`), live sources (`enabled`, `default`), artifacts (`auto_save`, `index_on_save`) | The knowledge base the change names. A pooled one keeps only the keys it overrides and inherits the rest from the workspace. |
| Workspace | session policy, kill switch and spend, model prices, default models, model routing, the embedding model, sync schedule, and every other key of the sections above | Every knowledge base on the region. |

A change goes to the knowledge base the request is bound to (`/k/<kb>/…`, the
`X-Pheasant-Knowledge-Base` header, or the `knowledge_base` argument on MCP).
With none named, or for the configured knowledge base, it changes the
workspace value, which is what it did before pooled knowledge bases existed.
Send `"scope": "workspace"` from a pooled knowledge base to change the
workspace value instead; a workspace-wide key sent for one knowledge base is
refused (`422`) with the reason. `null` for a key puts a pooled knowledge base
back on the workspace value, and an override equal to the workspace value is
not kept.

## What it does not do yet

- Isolation is by query scope in the services, not by database row-level
  security. Treat the knowledge bases on one region as one trust domain: they
  share its people and roles.
- They share one indexer and its commit stream. A long sync in one delays the
  others, as two sources in one knowledge base always have. Taking turns
  between knowledge bases needs a queue subject per knowledge base, because
  JetStream counts a delivery held back as an attempt.
- Usage is counted per region, and the spend limit is the region's.
- Two knowledge bases that add the same repository each index it.

## Composed and task knowledge bases

Saved compositions from Knowledge
Builder and leased task workspaces (`task--<id>`) can be listed and read like
ordinary knowledge bases by negotiating `composition_v1` (on unless the region sets
`PHEASANT_FLUID_PILOT=0`):

- Send `X-Pheasant-Capabilities: composition_v1` (or `?composition_v1=true`).
  Clients that do not negotiate it see only native knowledge bases and receive
  `422 COMPOSITION_UNSUPPORTED` if they name a composed or task ID directly.
- **Admin → Knowledge bases** lists the ones you made under *Virtual knowledge bases*, with what
  each reads, **Edit** (Knowledge Builder) and **Delete**. `GET /knowledge-bases/overview` has them
  in `virtual`, and `DELETE /knowledge-bases/{id}`, MCP `manage_knowledge_base` with `remove`, and
  the [Agent](talk-to-the-agent.md) remove one. It goes at once, without the grace period; what it
  read stays as it was. Only the person who made one can see or delete it, so an Admin sees just
  how many other people have (`virtual_of_others`). One that another is built from is kept until
  that one is gone.
- Otherwise composed and task knowledge bases are read-only (`422 READ_ONLY_COMPOSITION`
  on writes, `PATCH`, or `save: true`). They hold no sources, cursors,
  or writers of their own — each read resolves to the caller's current
  authorized document cut.
- In the web UI, the switcher and Workspace page mark composed KBs with `◇` and
  leased tasks with `⏱` plus expiry. Ask's answer settings offer **Ask several
  knowledge bases together**, show an explicit union scope pill, and link to
  **Build one from these**, which opens them in Knowledge Builder.
- `/boards` now opens **Knowledge Builder**. The Graph page has no
  canvas view; an old `?mode=canvas` link opens the graph, with a **Back to
  Ask** button when it came from Ask.
