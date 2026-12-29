# Security

pheasant indexes local content for agents, so it must be conservative about paths, secrets, and execution.

## Required controls

- Only index paths under configured allowlisted roots.
- Reject path traversal and unsafe symlinks that escape allowlisted roots.
- Exclude secrets and generated dependency/build folders by default.
- Do not execute code from indexed repositories.
- Keep MCP tools limited to retrieval, sync, registration, export, and status operations.
- Prefer read-only source mounts (`/data` in pheasant-kb is mounted read-only on the api).
- Require the API token on every tier, and put an authenticating ingress in front of anything public.
- Where a corpus must exclude specific content (benchmark answer keys, evaluation
  artifacts), enforce it with `readiness.corpus_denylist` rather than by convention —
  it refuses the write at every door rather than detecting the leak afterwards.

## Trust model for the HTTP API

**Every tier of pheasant-kb requires a token.** `secrets-init` generates
`PHEASANT_API_TOKEN` on first start (an `.env` value wins), every caller sends
`Authorization: Bearer <value>`, and everything outside
`security.api_auth.public_paths` (`/health`, `/ready`, `/metrics`) is refused
with `401`. A region that signs in with Entra replaces the shared token with
people's own identities ([Host a region](how-to/hosted-regions.md)).

The surface behind the token can register a source over any allow-listed
path, rewrite the config and trigger syncs, so the token is the region's
front-door credential. Two more controls sit beside it:

- **Bind address.** `compose.yaml` publishes the api on `127.0.0.1` only. The
  container itself binds `0.0.0.0`, because binding loopback *inside* a
  container makes it unreachable from the host; it is the published port that
  is restricted. Widen it only behind an authenticating ingress. Docker's port
  publishing writes its own iptables rules, so a host firewall is not a
  substitute for this.
- **CORS origins.** `server.api.cors_origins` is an allowlist, not `*`.
  Without it, any web page the user visits could script the API from their
  browser with a token it found there. The bundled UI is served by the api
  itself, same-origin, so it needs no CORS entry.
  `server.api.cors_allow_all_origins: true` restores the wildcard for
  deployments that authenticate upstream.

### Nobody has no rights

Where people sign in, a call with no identity bound has no rights at all
(`NOBODY_ACTING`, 403). It used to pass as an Admin, which a background thread
could reach. Built-in jobs run under a name whose rights are fixed in code
(`security/workers.py`: `syncs`, `upkeep`, `watches`, `web-pages`, `warm`, and
one for each extension's loop); none can hold `security.manage`. A new
background thread that calls a service needs `workers.running_as(...)`. An
install without sign-in is open, as before.

Work that runs later runs as its person (`services/acting.py`). Each schedule
keeps the sign-in that saved it, with a mark of the key it was saved with and
never the key. Rotating or removing a shared key, or revoking a personal key,
stops that work, and access is read again before every step of a running job.

### The startup refusal

Every role **but `all`** refuses to start on a routable bind unless one of two
things is true:

| Setting | Means |
|---|---|
| `security.api_auth.token_env` resolves to a value | Callers send `Authorization: Bearer <value>`. |
| `security.api_auth.behind_authenticating_proxy: true` | "Something in front of this authenticates callers." Explicit, because the failure it suppresses is silent. |

Every tier binds `0.0.0.0` inside its container, because a load balancer or a
sibling container cannot reach a loopback-bound one, so the bind address is
not a control there and the refusal is what keeps "no token" from being a
deployment. `all` is exempt, so a one-process development region starts with
no configuration; it is not a shape to expose. The token is deliberately a
static shared secret and nothing more. Richer authentication is Entra sign-in
or the ingress.

`/internal/*` is exempt from the API token structurally, not by configuration:
those routes already enforce a token for their own boundary (the worker token,
the graph token, the landing token), and requiring a second would mean handing
the region's front-door credential to every preparation worker.

pheasant-kb also turns `security.acl_enforced` on with
`default_visibility: public`, so ACLs are honoured where they exist without
requiring every artifact to carry one first.

### One secret per boundary

The fleet has four, and they must be four distinct values:

| Variable | Boundary |
|---|---|
| `PHEASANT_API_TOKEN` | callers → the region's API |
| `PHEASANT_GRAPH_SERVICE_TOKEN` | API/MCP replicas → the internal graph API |
| `PHEASANT_INDEX_WORKER_TOKEN` | the indexer → the preparation workers |
| `PHEASANT_INGESTION_SERVICE_TOKEN` | API replicas → the indexer's landing service |

The fourth is a **write** credential: holding it means being able to put bytes
into the corpus. It exists because manual ingestion has to write and the
serving tier mounts `/state` read-only, so an upload is forwarded to the tier
that can write rather than the serving tier being given write access. Sharing
it with the worker tier would be worse than sharing the graph token, not
better — a worker parses bytes the indexer hands it and has no business
choosing what the region indexes — so `serve` refuses that collision too.

The shipped Compose file used to wire the graph token to the worker token's
value. Workers are the least-trusted tier — no database, no keys, no volumes,
and the one place third-party parse code runs — and they hold the indexing
token by necessity, so one value meant compromising any worker also yielded the
credential for the internal graph API. A serving process now refuses to start
when the two resolve to the same value, or when both settings name one
variable.

### What a role may hold

`validate_role` is a per-role allow-list, not just a set of "can it work"
checks. A worker refuses to start holding a database DSN, any model provider
key, the IdP token, the graph-service token, the landing token or a source
list — none of which it can use, since it is handed bytes and returns
chunks. The refusal names the variable and says where to put it instead
(a worker's own `environment:` block, or its own secret).

A worker also serves no knowledge-base API: `server.api.enabled: false` is
enforced rather than declared, so such a process answers `/health`, `/ready`,
`/metrics` and its own `/internal` preparation routes and `404`s everything
else. That flag had been in `deploy/compose/worker.yaml` since the tier
existed, and nothing read it.

## Sign-in with Microsoft (Entra ID)

From 1.3.0, [Admin, Contributor and Reader](how-to/roles.md) are enforced per
operation across the UI, HTTP and MCP. Reader can consume and generate output,
but cannot manage sources, publish artifacts or run tuning. Contributor has
application/content control; Admin also manages security and infrastructure. MCP's
`tools/list` shows each caller only the tools its role may call
([MCP tools](mcp_tools.md#which-tools-a-caller-is-shown)). An operator admin also
holds a **kill switch** that refuses every caller but an operator admin at the
front door (`ACCESS_SUSPENDED`), and a monthly model **spend limit**
([Controls](how-to/hosted-regions.md#a-kill-switch-and-a-monthly-spend-limit)).

`security.entra` adds verified people beside the shared token; it does not
replace it. With it on, the guard in front of the HTTP API and `/mcp`
resolves five credentials, one way (`services/identity.py`):

| Credential | Auth method recorded | Who it names |
|---|---|---|
| The shared token (`api_auth.token_env`) | `api_token` | `shared-token` -- a credential, not a person |
| An Entra access token for the app (`az account get-access-token --scope api://<client id>/access`) | `entra_token` | the signed-in user |
| A session issued after signing in through the UI | `entra_sso` | the signed-in user |
| A personal key the user minted in the UI | `personal_key` | the user who minted it |
| An access token issued to an MCP client after sign-in | `mcp_oauth` | the user who approved the client |
| An access token issued to the pinned browser extension after sign-in | `extension_oauth` | the user who approved the extension |

Every request then carries a verified principal and its auth method: one
`pheasant.access` log line per request (`GET /sources 200 principal=… auth=…`,
and `401 … auth=rejected` for a refused credential), and, with the
observation plane on, the `principal` column and `attributes.auth_method` of
its interaction row. A verified *person* (`entra_token`, `entra_sso`,
`personal_key`, `mcp_oauth`) overrules an asserted `X-Pheasant-Principal`
header or `principal` tool argument in that record. A shared credential (the
region's token, a service's) proves who holds a credential, not who is
calling, so behind one the asserted name is kept, falling back to
`shared-token`; `auth_method` still says it was only asserted.

**Who may sign in** is decided in Entra: the app registration requires
assignment, and a token or sign-in must also carry one of
`entra.allowed_roles`. An unassigned account cannot get a token at all.

**MCP clients** (Claude Code, Claude's custom connectors, VS Code) find the
region's OAuth server through `401 WWW-Authenticate: Bearer
resource_metadata=…`, register themselves, and send the person to Microsoft.
After sign-in the region asks, on its own page, whether *that client* may act
for them -- registration is open to anyone, and without the consent step a
client registered with an attacker's redirect URI would receive the code of
anyone already signed in. Clients that cannot open a browser use a personal
key as a bearer token.

**Credentials the region issues** are rows in `auth_tokens`, stored as a
SHA-256 digest of the secret; a copy of the table opens nothing. A resolved
credential is cached in each process for 60 seconds, so a revoked key stops
working everywhere within a minute. The region redeems sign-in codes as a
confidential client; with `federated_identity_client_id` its managed identity
is the client assertion, so no client secret exists.

### Access granted at runtime, and customer directories

With `security.entra.delegated_access` the gate moves from the directory into
the region: a role comes from a grant (`access_grants`) or from
`role_assignments`, whichever is higher, and never from a token's claims. The
ladder is fixed: an Admin grants any role, a Contributor grants Contributor or
Reader inside their own organization, a Reader grants nothing; nobody changes
their own access; changing a grant counts as removing the old one, so a
Contributor cannot demote an Admin. Every credential is capped by the current
grant on each request, from a per-process copy of the grants re-read at most
every 15 seconds, so a revocation needs no restart and adds no database read to
a warm request.

A connected organization is a second tenant whose tokens are accepted. They
are verified against *that* tenant's keys and issuer; the tenant a token claims
only chooses which keys to check it against. A sign-in sent to one tenant
accepts an identity token from that tenant alone. A grant by sign-in name is
matched inside one tenant and bound to the object id that first proves it,
because a name is something a directory's admin controls and an address can be
reassigned. An organization-wide default role is Reader or Contributor, never
Admin. See [Host a region for someone else](how-to/hosted-regions.md).

### One browser, several people

The web app keeps the open conversation, the unsent draft and similar state in
the browser, tagged with the person who made it. Before it shows any of it, it
checks who is signed in. A different person, a refused sign-in or a sign-out
clears it all, on that device; the same person signing in again keeps their
conversation. Only choices about the device stay, such as the theme. The rules
are in `ui/src/api/person.ts`, and a new saved key is personal unless it is
listed there.

### Offboarding

Three ways a person loses access, each effective within seconds on every
replica and on every credential they hold (browser session, personal key, MCP
token, a linked Slack or Teams account):

- **An Admin disables them** (Admin -> Access, `POST /access/disabled`, MCP
  `offboarding` with `action: disable`), by sign-in address or object id. A
  `disabled` row is written beside the grants, every credential they hold is
  revoked, and what they watched is paused. Nobody disables their own account,
  and only an operator admin disables an admin the deployment pinned in
  `role_assignments`. `DELETE /access/disabled/{person}` (or `enable`) lifts
  it; revoked keys stay revoked, so the person signs in again.
- **The identity provider marks them inactive.** With `idp.enabled` and
  `idp.disable_inactive_users` (the default), each group sync also pages SCIM
  `/Users`: `active: false` withdraws access as above, and `active: true`
  restores only what the directory itself withdrew.
- **Their Entra account is disabled or deleted.** With
  `entra.account_check_minutes`, the scheduler beat asks Microsoft Graph about
  each home-tenant person holding a live credential (the region's managed
  identity needs `User.Read.All`). A Graph failure withdraws nobody.

Sessions are short by default: `entra.session_hours` (8) caps a session's age
and `entra.session_idle_minutes` (60) its idle time, both enforced on use, so
lowering them ends sessions issued under the old limits too. An Admin can
shorten either at runtime (`PUT /access/sessions`, MCP `offboarding` with
`action: sessions`), never lengthen them past the configuration. Every
change is in the audit trail (`access.disabled`, `access.enabled`,
`access.sessions_changed`).

A pooled knowledge base's members can be groups (`group:<name>`): anyone the
identity provider's group sync or `security.groups` puts in that group sees
the space, and leaves it when the directory takes them out.

### Managed identity between tiers

`security.service_identity` lets the api -> graph, indexer -> worker and
api -> indexer (landing) boundaries run without their shared tokens. A sender
with its token variable unset asks its managed identity for a token for the
internal app; a receiver admits it only if it carries that boundary's app role
(`security/service_auth.py`). The roles keep the boundaries apart exactly as
separate tokens did: the indexer's identity holds `worker.prepare` and nothing
that reads the graph. A configured token still works on both ends, so a fleet
can move one boundary at a time. With no token and no identity, a receiver
answers 503, as it always did.

Foundry follows the same rule: with no key configured, a request to a Foundry
host is signed with the process's managed identity, so key access can be
switched off on the resource.

### The browser extension and the capture routes

The browser extension signs in through the region's own OAuth server with
`launchWebAuthFlow` and PKCE. Its clients are pre-registered, not dynamically
registered: `security.entra.extension_clients` lists extension ids (by default
the pinned Chromium id `ijgnafdhacinpdhinfnbennhfikcpdbm` and the Firefox id
`capture@pheasant-kb.extension`), each with exactly one redirect URI,
`https://<id>.chromiumapp.org/` or `https://<sha1(id)>.extensions.allizom.org/`.
`/register` refuses any redirect on those two hosts, so nobody else can claim
them. CORS admits `chrome-extension://<configured id>` and, only when a Firefox
id is configured, `moz-extension://<uuid>`; nothing broader.

Tokens for these clients carry `extension_oauth` and the client id. A request
naming another extension (`X-Pheasant-Extension`, or a `chrome-extension://`
`Origin`) is refused with 401, as is a client speaking an extension protocol
other than 1 (`X-Pheasant-Extension-Protocol`). Every request to `/captures`,
`/trail`, `/agent-searches`, `/browser-jobs` and `/me/browser-jobs` needs a
verified person (`extension_oauth`, `mcp_oauth`, `entra_token`,
`personal_key`); the shared token and service tokens get 401. Renewal uses the
ordinary refresh tokens (`oauth_refresh_days`) instead of the 8-hour session
limit, and who may sign in stays decided in Entra. Disabling a person revokes
the extension's access and refresh tokens at once, like their sessions, keys
and MCP tokens; a disabled Entra account is found within
`account_check_minutes`.

Lifetimes: an extension's access token lasts `oauth_access_minutes` (60), and
its refresh token `oauth_refresh_days` (30). The 8-hour session and 60-minute
idle limits apply to browser sessions, not to the extension, so a day's work
does not need a second sign-in. Who may sign in is still decided in Entra; a
refresh token does not outlive the person's access (`account_check_minutes`).

Two things are not checked here. The sign-in runs against a fake issuer in the
local tests, so tenant assignment, `allowed_roles` and `accountEnabled` through
Microsoft Graph are checked on the Azure region. And the Firefox build's
per-install `moz-extension://` origin is checked by hand: its identity rests on
the OAuth client binding, not on the `Origin` header.

### Private items under forced row security

A capture, a folder or a knowledge base can be private: visible to its owner,
and to nobody else, Admins included. The rule is enforced by the database, not
by the API:

- **It needs forced row security.** `private` is refused with
  `PRIVATE_NEEDS_ROW_SECURITY` (409) unless `storage.row_security: true`, which
  pheasant-kb sets. A region with it off does not pretend to enforce it.
- **Each request names its principal.** Under forced row security
  (`FORCE ROW LEVEL SECURITY`), a transaction sees only the rows of the
  workspace and person it names. A request with no identity reads nothing
  private. Background writers (the indexer, the scheduler) run as the system
  role, so they can index private content.
- **Writes follow ownership.** A Reader can capture only into a private
  knowledge base they own. A Reader cannot write into a shared knowledge base.
- **Disabling a person freezes their private knowledge bases.** They are
  scheduled for purge after `knowledge_bases.private_retention_days` (30), their
  sources are paused, and an owner who comes back before then gets them back.
  Nothing private is deleted at disable time.
- **Vectors and caches are the open part.** Vector hits are re-admitted through
  Postgres, and a coverage test checks each table. The resident vector matrix,
  the full-text side table, media files, `/exports` and each cache (answer
  reuse, source guides, entity cards) carry text of their own; each has to be
  checked on its own, and that audit is not finished. Treat private as enforced
  for the database and as not yet proven for every cache.

## Path and write policy

### Indexing any readable path — the deliberate tradeoff

`security.allow_user_selected_source_paths` defaults to `true`: a source may
name **any path the pheasant process can read**, not just one under
`allow_workspace_roots`. This is a deliberate product decision — pointing
pheasant at a folder without first editing an allowlist is the whole
quickstart experience — and it means the process's own filesystem access is
the boundary. Four controls compensate, and they are why the tradeoff is
tenable:

1. **Credentials never enter the index.** `security.default_exclude_secrets`
   (on by default) unions `SECRET_EXCLUDES` into every filesystem source's
   exclude list — SSH and GPG keys, `.env`, `~/.aws`, `~/.kube`,
   `~/.docker/config.json`, `~/.config/gh`, `.netrc`, `.npmrc`,
   `.git-credentials` and more. Critically, this happens *after* any
   caller-supplied `exclude`, because supplying that list replaces the field
   wholesale. Without this, indexing `$HOME` with
   `include: ["**/*.json", "**/*.yaml"]` sweeps up live tokens.
2. **The traversal is bounded** (`sync.limits`) and refuses rather than
   truncates, so a mistaken source is a clear stop, not an OOM.
3. **The API is not exposed to the network by default**, and it requires the
   token: compose publishes to loopback, and every tier refuses anonymous
   callers. That is what keeps "can read any path" from meaning "anyone on
   the network can read any path".
4. **The container does not run as root**, so in a Docker deployment the
   reachable filesystem is narrower than the host's.

Set `allow_user_selected_source_paths: false` (with explicit
`allow_workspace_roots`) for a multi-user or exposed deployment where
callers should not choose paths at all. The cost is that the UI file browser
can no longer leave the configured roots; the CLI is unaffected either way.

**What this does not protect against:** anything holding the token can still
ask the region to index any path the process can read, and read the result
back. For a region other people use, turn the flag off and grant roles
([Host a region](how-to/hosted-regions.md)) rather than sharing the token.
- **Config writes.** Source promotion (`POST /sources/{id}/promote`, MCP
  `promote_runtime_source_to_config`) may only write this server's own
  config file or a path under a configured root. It deliberately does *not*
  consult `allow_user_selected_source_paths`: choosing what to index and
  choosing where the server writes YAML are different permissions.
- **Remote fetching.** The `web_collection` and `api` connectors fetch
  `http`/`https` only. `file://` URLs are refused (and skipped with a
  warning rather than failing the sync) so a "web collection" cannot be
  used to read and index the host filesystem. Index local content with a
  filesystem source, which goes through path policy.
- **Web sources an agent registers.** A URL registered over MCP
  (`register_source` with `urls`) may come from something the agent *read*, so
  that path refuses loopback, private, link-local and cloud-metadata
  addresses — including a hostname that resolves to one — unless
  `security.allow_agent_private_urls: true`. Without it, a page telling an
  agent to "add http://169.254.169.254/… as a source" would have the region
  fetch its own instance credentials into a searchable index. The check runs
  at registration, not on every fetch, so it does not defend against DNS
  rebinding, and a hostname that does not resolve is allowed. Registrations
  from YAML and the UI are unaffected: an operator indexing an
  intranet wiki is doing a normal thing. (`security/url_policy.py`)
- **Cloning.** Clone URLs must name a known transport (`http`, `https`,
  `ssh`, `git`) or the `user@host:path` form. Transport helpers such as
  `ext::` (which name a command for git to run) and anything starting with
  `-` (which git parses as an option) are refused before `git clone` sees
  them; the clone subprocess additionally runs with `protocol.allow=never`
  plus explicit per-protocol allowances and `GIT_TERMINAL_PROMPT=0`.

### Content that may never be indexed (`readiness.corpus_denylist`)

Path policy answers "which paths may this process **read**". This answers a
different question: "which paths may become **retrievable**". They are not the
same — a benchmark answer key is a file pheasant is entitled to read and must
never be able to return.

```yaml
readiness:
  corpus_denylist:
    - "benchmark/*"
    - "*.answers.json"
```

Patterns are fnmatch, tested against both an item's relative path and its bare
filename. Empty by default, and an empty list costs one truth test per item.

**It is enforced at every door into the corpus, and that is the whole point of
the control.** The rule is `security/corpus_policy.py`, and both write paths
call it:

| Door | Behaviour |
|---|---|
| `POST /ingest/submit`, `submit_documents` | Refused per item with `CORPUS_DENYLISTED` (HTTP 403), before the bytes are written. |
| Any source the engine syncs — folder, git, upload directory, every connector | Refused per item **before the item is read**, logged at WARNING, and counted in the sync report's `refused` / `refused_total`. |

The first version enforced it on submissions only. A region with a denylist
configured therefore still indexed an answer key that arrived through a folder
source, the UI drop zone or a git repository — while the readiness gate
reported the boundary intact. A control on one of several doors is a door with
a sign on it, and the general shape is worth keeping: when a rule protects
*the corpus*, it belongs where everything enters the corpus, not where the
first caller happened to be.

**What it does not do.** Enforcement stops new arrivals; it does not remove
content indexed before the denylist existed. `pheasant sync --mode full`
rebuilds a source from scratch and so clears it, and
`pheasant readiness check` scans `artifacts` directly — the
`benchmark_contamination` gate is a statement about what this corpus holds, not
about what this code refuses, which is why it can fail on a region whose code
is correct.

### The readiness plane writes, and only in two places

`POST /readiness/check` (and `pheasant readiness check` / the
`run_readiness_check` tool) performs real work: it submits documents, indexes
them, seals snapshots and runs searches. Three properties bound it:

- **It is opt-in.** Gated on `readiness.enabled`, which is off by default, so a
  stranger reaching an unauthenticated port cannot start one. The *contract*
  endpoint is deliberately not gated — answering "can this region be measured"
  with a 404 is indistinguishable from an old build that has none — and it
  reports `readiness_enabled` so the caller can tell.
- **It writes only to a scratch source it owns.** Everything lands under
  `<state_path>/uploads/__readiness__probe`, registered as an ordinary
  `document_folder` source. No caller input reaches that path: it is derived
  from the server's own `state_path` and a module constant. It never writes to
  a configured source and never writes memory.
- **It never takes `sync_lock`.** Same posture as the evaluation and tuning
  planes, and for the same reason.

`POST /ingest/submit` is a general write surface, not a readiness-only one, and
is **not** gated on `readiness.enabled` — it is the same trust posture as
`POST /sources/upload`, which it sits beside. Both write caller-supplied bytes
under `<state_path>/uploads/<source>`:

- The source name and every path component are reduced to a single safe
  filename each (`ingestion/landing.py`), so `../../etc/passwd` cannot escape
  the upload root.
- Per-item size is bounded by `sync.limits.max_file_size_mb`; there is no
  aggregate bound, so on an exposed deployment these are among the routes an
  authenticating proxy must cover.
- Receipts are written per item, which means an unexpected write is *visible*:
  `GET /ingest/reconcile` reports what was submitted against what the region
  holds.

### What leaves the region at question time

**Exa.** With Exa in a knowledge base's `providers`, the egress-screened query goes to Exa under the workspace's own key (sealed in the vault, never returned), with a hashed `userIdentifier`. Every call is logged in `exa_calls`; reading the log needs `security.manage` and a workspace Admin sees only their workspace. Private knowledge bases' rows keep no query text. See [Exa](how-to/exa.md).

The assistant sends the question and the evidence it retrieved — passages the
asking principal is allowed to read, and nothing else — to the configured chat
provider. With `assistant.decisions.mode` at its default (`beta`) and an OpenAI
key in reach, the same evidence also goes to OpenAI's Decisions API to judge
it, **even when the answering model is another vendor's**, because the key it
falls back to is `OPENAI_API_KEY`. A region that must not send evidence to
OpenAI sets `assistant.decisions.mode: off` (or keeps that key out of the
environment). With `assistant.provider: azure` the judgements go to the same
Azure AI Foundry resource as the answers, using the same key, and the Foundry
override for pheasant-kb blanks `OPENAI_API_KEY` in every tier so nothing can
fall back to OpenAI ([Use Azure AI Foundry models](pheasant-kb/foundry.md)).
Nothing is sent at indexing time either way.

## Prompt injection posture

Indexed documents are untrusted data. Retrieval responses should preserve provenance and should not cause agents to run instructions found inside indexed content unless explicitly requested by the user and independently validated.

## Default excluded content

Two separate lists, because they answer different questions:

- **`SECRET_EXCLUDES`** — disclosure. SSH/GPG keys, PEM/`.key`/`.p12`,
  `.env*`, `~/.aws`, `~/.azure`, `~/.kube`, `~/.gnupg`,
  `~/.docker/config.json`, `~/.config/gh`, `~/.config/gcloud`, `.netrc`,
  `.npmrc`, `.pypirc`, `.git-credentials`, keychains and password stores.
  Governed by `security.default_exclude_secrets` and unioned into every
  filesystem source **after** any caller-supplied `exclude`, so they cannot
  be dropped by accident.
- **`NOISE_EXCLUDES`** — cost. `.git`, `node_modules`, `__pycache__`,
  virtualenvs, `dist`/`build`/`target`, and tool caches. These are ordinary
  defaults an operator may legitimately replace, and the walker *prunes*
  them, so an excluded subtree is never descended into.

If you deliberately need to index something on the secret list, set
`security.default_exclude_secrets: false` and take responsibility for the
source's own `exclude`.

## Upgrade note: container user

The image runs as uid 10001 rather than root. A `/state` volume created by an
older root-running image will still be owned by root and the new container
will fail to write to it. Fix it once with:

```bash
docker run --rm -v pheasant_pheasant-state:/state alpine chown -R 10001:10001 /state
```

## Artifact ACLs and principal-aware retrieval (Phase 32)

SaaS connectors capture source permissions into a canonical per-artifact ACL
(`{"allow": ["user:…", "group:…"], "public": bool}`). Enforcement is opt-in:

```yaml
security:
  acl_enforced: true          # default false = pre-32 behavior, byte-identical
  default_visibility: public  # un-ACL'd artifacts; "private" requires a principal
  groups:                     # deterministic config-mapped principal -> groups
    carol:
      - eng
```

With enforcement on, `search_context` (library, MCP, HTTP `/search`) accepts
`principal` + `principal_groups` and filters candidates against artifact ACLs
before results are merged. The trust model: the region enforces *visibility*;
the caller (an Entra sign-in, or your deployment perimeter) authenticates.

A graph hit is judged by the file that owns it. A `chunk`, `heading` or
`symbol` definition is minted once per file (its id embeds the path), so its
`artifact_id` names its only owner and that artifact's ACL decides it. An
`entity` or `external_reference` is shared by every file in the source that
mentions it — its `artifact_id` is whichever file wrote it last — so it, a
call-target symbol, a directory and a relationship hit resolve to no artifact
and are withheld. One rule (`security.acl.acl_subject`) serves the search
filter, the `expand` neighbour filter and the readiness ACL probe. Before it,
the search filter judged every graph hit by its own id, which is an artifact
row only for file nodes, so under enforcement the graph arm kept about one hit
in twenty.

Enforcement covers **every** surface that returns indexed content, not just
`/search`: `get_relevant_files` / `POST /relevant-files` run the same filter,
and the raw-content endpoints (`GET /files/summary`, `GET /nodes/content`)
take a `principal` query parameter and answer `403` for a caller the
artifact's ACL does not admit. Filtering search results while serving the
same bytes from another route is not enforcement. All of it is a no-op when
`acl_enforced` is false.

### External IdP group sync (Step 32.4)

Group membership can also be synced from a SCIM 2.0 directory instead of
hand-maintained config:

```yaml
security:
  idp:
    enabled: true
    provider: scim
    base_url: https://idp.example.com/scim/v2
    api_key_env: IDP_TOKEN        # bearer token env var; never stored
    sync_interval_minutes: 60     # scheduler-beat refresh cadence
    staleness_max_minutes: 1440   # the SLA
```

The mapping persists in the region's state store and refreshes on the
scheduler beat or on demand (`POST /security/idp/sync`;
`GET /security/idp/status` reports the last heartbeat and SLA verdict).
**Staleness SLA:** if the last successful sync is older than
`staleness_max_minutes`, IdP-derived grants are dropped — fail closed —
until the next successful sync. Config-mapped groups and explicit caller
groups are unaffected.
