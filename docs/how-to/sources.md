# How to configure sources

Sources are the inputs pheasant indexes. They live under `sources:` in your
`pheasant.yaml` and can also be registered at runtime over MCP
(`register_source`) and later promoted to durable config
(`promote_runtime_source_to_config`).

Three routes reach the same place, so pick whichever fits:

- **One field.** **+ Add source** in the UI, `POST /sources/quick-add` or
  MCP `add_source` takes a path, a git URL, a glob or a connector name,
  detects what it is, names it, registers it and syncs it. Nothing else to
  fill in. Registration is immediate and the first sync runs in the
  background (see [HTTP API reference](../reference/http-api.md#sync)): the
  form closes right away, and the **Syncs** page shows the run until it
  finishes; `GET /sources/{name}/wait` (MCP `wait_for_sync`) answers when it
  has. The api only records a repository URL and publishes the sync task; the writable indexer clones or fast-forwards it under
  `/workspace` before indexing. The API does not need write access to
  `/state` or `/workspace`.
- **The form.** **Sources → Advanced…** in the UI exposes every field on this
  page, with the type list read from `GET /sources/types` so installed
  connector plugins appear automatically.
- **The file.** Everything below.

## Source types

| Type | Indexes |
|---|---|
| `repository` | A git repository (branch/commit-aware, dependency graph) |
| `markdown_folder` | A folder of Markdown notes, an Obsidian vault included (wiki links and `![[embeds]]` resolve) |
| `document_folder` | Mixed supported text, documents, images, audio and ZIPs |
| `single_file` | One file, including a ZIP or tar archive of mixed supported files |
| `web_collection` | A set of web URLs |
| `memory` | Agent-memory records (see [Agent memory](agent-records.md)) |
| `gdrive` | Google Drive docs + text files (`connector.api_key_env`, default `GDRIVE_TOKEN`) |
| `sharepoint` | OneDrive and SharePoint: the sites, libraries, folders, lists (with attachments) and pages its `urls` name — see [OneDrive and SharePoint](sharepoint-onedrive.md) |
| `api` | Experimental — an HTTP API source |

Third-party connector plugins add further types by name — see the
[Connector SDK](../reference/connector-sdk.md).

**Retired types.** `obsidian_vault` loads as `markdown_folder` (with a one-time
warning), so an existing config or registered source keeps working. `s3`,
`notion`, `slack`, `confluence` and `imap` were removed: a source of one of
those types still loads, and its sync is refused with what to do instead.

Filesystem-backed sources can also index archives with nested folders of
supported files: ZIP, and tar plain or compressed (`.tar`, `.tar.gz`, `.tgz`,
`.tar.bz2`, `.tar.xz`). Paste an archive's path into **+ Add source**, upload an
archive, or add `"**/*.zip"` (or `"**/*.tgz"` ...) to a folder source's
`include` list. Each member keeps a stable `archive.zip/path/to/file`
identity. See [document ingestion](document-ingest.md)
for filtering and limits.

UI uploads appear under their source (normally `uploads`). The Sources page and
the Ask page's Taxonomy show the ZIP filename beneath that source. An upload-owned
folder indexes all supported file types, including ZIPs, after a restart even
if its generated source entry omitted an `include` list. Removing a source
clears its indexed content and, for a UI-owned upload folder, its uploaded
files. The removal remains in effect across restarts until the source is
explicitly registered again; an old source entry in generated YAML does not
silently revive it.

Source removal also reconciles linked agent memories. A memory supported only
by the removed source is archived and leaves search. A memory also supported
by a source that remains gets a corrected record with a note that the old
source was deprecated and removed. Unlinked memories are left alone.

## Web pages

List the URLs; nothing else is required. `path` may be omitted — the
connector never opens it. In a config file the connector needs the explicit
experimental opt-in (the UI, quick add and the MCP tool imply it):

```yaml
ingestion:
  extractor:
    html_text: true            # index page text, not markup (see Document ingest)
sources:
  - name: fde-web
    type: web_collection
    urls:
      - https://example.com/blog/forward-deployed-engineering
      - https://example.com/about.html
      - https://example.com/reports/2025-annual-report.pdf
    connector:
      allow_experimental: true
```

Every listed URL is fetched. The stock `include` globs (code, Markdown,
config) are written for walking a folder and are **not** applied to a URL
list; an `include` you set yourself still is, and a URL it filters out is
logged rather than dropped silently. Excludes (including the credential
patterns) always apply.

A page served as `text/html` is extracted as HTML even when its URL has no
extension. With `html_text: true` that means its text, without tags,
`<script>` or `<style>` bodies. A listed `.pdf` (or other document
format) is extracted like a local one.

### Discover pages from seeds

In the web collection form, turn on **Discover linked pages on these public domains and their subdomains**. Use the site's home page as a seed to cover the domain, and add known hosts or pages as additional seeds. A sync reads sitemaps and follows links up to eight hops by default. Use the normal source schedule or run incremental syncs to continue walking the discovered links.

For HTTP registration, set `connector.crawl` to `true` on a `web_collection`. In MCP, pass `crawl=true` to `register_source`. The same source keeps its discovery checkpoint and page freshness history across syncs and restarts. Each incremental pass fetches up to 250 pages and checks up to eight sitemaps. Use `connector.crawl_depth` and `connector.crawl_max_urls` to configure the collection's depth and URL capacity. Discovered pages stay in the inventory until the collection's crawl scope changes. Use document archival to hold individual pages out of the index.

### JavaScript application pages

Some sites send a script, not the page: the HTML is an empty shell, often
just "Please enable JavaScript", and the browser fetches the content from an
API afterwards. pheasant does not run page scripts, so for those sites it
reads the content from the site's own API instead. That is a *site adapter*,
and it is on by default (`connector.site_adapters`):

- **Terraform Registry provider docs.** A URL such as
  `https://registry.terraform.io/providers/hashicorp/azurerm/latest/docs/resources/ai_foundry`
  is indexed as that page's Markdown source, read through the registry's
  public API. `latest` follows the provider's current release, as the URL
  does in a browser. The artifact is `….md`, so it is chunked by heading and
  shown in the Markdown view, and its link still opens the registry page. A
  page the registry does not list is reported as that page's read error, and
  whatever was indexed before is kept.

A shell from a site with no adapter is still indexed (it is what the server
sent), but the sync logs a warning naming the page, and the checkpoint lists
it under `script_shells`. Index that site's documentation source instead,
such as its repository, or [add a site adapter](site-adapters.md) for it.

### How web pages stay fresh

The scheduler beat (`sync.scheduler.interval_seconds`, 15 minutes) is shared
by every source, but each page has its **own** revalidation schedule, kept in
the source's checkpoint:

- a page is first re-checked after `sync.interval_seconds` (default one hour);
- each check that finds it unchanged **doubles** the wait, up to
  `connector.max_refresh_seconds` (default three days);
- a check that finds it changed **resets** it to the minimum, so a page being
  edited is watched closely;
- a `Cache-Control: max-age` the server sends is honoured as a floor, and
  `no-cache` as "use the minimum";
- a page that is not due costs **no request**, and a due check is conditional
  (`ETag` / `Last-Modified`), so an unchanged page usually costs a `304`.

So a stable page is fetched about twice a week and a page under active
editing about hourly, instead of 96 times a day. `sync_source` with
`mode: full` ignores the schedule and re-checks everything now; setting
`sync.interval_seconds: 0` checks every page on every beat. Each sync's
checkpoint reports `revalidated` (requests made) and `deferred` (pages left
alone because they were not due).

A web source indexed by an earlier release is re-read **once**, automatically,
on its first sync after upgrading. Its fingerprint carries the web text
pipeline, so pages stored as raw markup, or skipped by the old include
globs, are re-derived. Turning `html_text` on or off re-reads web sources the
same way; folder sources are not affected.

### Other ways to add web pages

- **Sources → + Add source** in the UI takes a pasted URL, and
  **Sources → Advanced… → Web pages** takes a list;
- `POST /sources` with `"type": "web_collection"` and `"urls"` (the opt-in is
  implied, and `path` may be `"/unused"`);
- the MCP `register_source` tool with `source_type: "web_collection"` and
  `urls`. Over MCP only public addresses are accepted unless
  `security.allow_agent_private_urls: true`, because an agent can be steered
  by what it reads into asking the region to fetch an internal endpoint.

A pasted URL (UI quick add, MCP `add_source`) names its collection after the
site, and **every page of one site joins that collection**: adding
`https://developers.openai.com/api/docs/models`, then
`https://developers.openai.com/chatgpt`, gives one `developers-openai-com`
source holding both, browsed as folders that follow each URL's path
(`developers.openai.com/api/docs/models.txt`, `developers.openai.com/chatgpt.txt`).
A page already listed is not added twice.

### Adding and removing pages later

| | Add | Remove |
|---|---|---|
| UI | **+ Add source** with one URL (joins the site's collection), or **edit** on the source and add lines to *Page URLs* | **edit** and delete lines, or **Remove** on a page in the taxonomy view (archived: held out of every sync, reinstatable) |
| HTTP | `POST /sources/{name}/urls` with `add: [...]` (or quick add one URL) | `POST /sources/{name}/urls` with `remove: [...]`, or `POST /documents/archive` |
| MCP | `edit_source_urls` with `add` | `edit_source_urls` with `remove`, or `archive_documents` |

`add` and `remove` take one URL or a list, keep every other page as indexed,
and say what changed (`added`, `removed`) and what did not need to
(`already_listed`, `not_listed`). The source then syncs: an added page is
fetched and a removed one leaves the index. A collection cannot be emptied
this way; remove the source instead.

`POST /sources` and MCP `register_source` are different on purpose: they name
the source and set **its whole configuration**, URL list included, so calling
one with a name that exists replaces that source. Use them to create a
collection or rewrite it, and `edit_source_urls` to change its pages. (The UI's
*Advanced…* form, which creates through `POST /sources`, refuses a name that
is already taken.)

### Names that would collide

Quick add names a source after what was pasted, so two
different things can derive one name. Neither ever replaces the source already
there: a second folder called `docs` becomes `docs-2`, a second repository
called `tools` becomes `tools-2` with a checkout of its own, and a second
folder of one GitHub repository (`…/tree/main/src` beside `…/tree/main/docs`)
becomes `repo-2`. Pasting the same folder, repository folder or file again is
the source that is already there, re-added with whatever was set on it since.
Only a web or API page *joins* an existing source, because the shared name is
its site.

## A minimal source

```yaml
sources:
  - name: my-repo            # stable id; appears in stable node IDs
    type: repository
    path: /workspace         # must resolve under an allowlisted root
    enabled: true
    include:
      - "**/*.py"
      - "**/*.md"
    exclude:
      - "**/.git/**"
      - "**/__pycache__/**"
    chunking:
      enabled: true
      strategy: semantic     # or heading_or_page for documents
      max_chars: 4000
      overlap_chars: 400
    sync:
      on_startup: true
      on_file_change: debounce
      interval_seconds: 900
```

## Include / exclude

- `include` is a list of glob patterns. A file must match at least one to be
  indexed.
- `exclude` removes matches. Secrets (`.env*`, private keys, `.pem`/`.key`) are
  excluded by default via `security.default_exclude_secrets`; keep those
  patterns in `exclude` too for defense in depth.
- **Extension globs control more than filtering.** Admitting an image extension
  (`**/*.png`) builds the image captioner; admitting an audio extension
  (`**/*.wav`) builds the transcriber. See
  [Multi-modal ingest](multimodal-ingest.md).

The reference `pheasant.example.yaml` ships a thorough `exclude` list (`.git`,
`node_modules`, `dist`, `build`, virtualenvs, state/exports) — copy it as
a baseline.

## Sync modes

Run a sync with `pheasant sync`:

```bash
pheasant sync --config pheasant.yaml --source my-repo --mode incremental
pheasant sync --config pheasant.yaml --all --mode full
```

| Mode | Behavior |
|---|---|
| `incremental` | Uses connector checkpoints + content hashes to skip unchanged artifacts, and removes files (and URLs, Drive files, ZIP members) the source no longer has: their rows, chunks, vectors and graph nodes. An edit retracts the imports, calls and symbols it took out. A source that suddenly lists *nothing* removes nothing (a vanished mount looks the same); run `full` if it really is empty. The default. |
| `full` | Rebuilds artifact, chunk, graph, manifest, and checkpoint state for a source. |
| `validate_only` | Checks connector health and readability without writing index artifacts or manifests. |
| `repair` | Rebuilds missing or invalid state from manifests and database rows. (Also available as `pheasant repair`.) |

Indexing is **idempotent**: re-syncing unchanged content produces the same state
(content `sha256` + stable IDs), so a no-op sync skips everything.

## When syncs run automatically

The `sync:` block on each source, plus the global `sync:` block, control
automatic syncing:

- **On startup** — `sync.on_startup: true` (and `sync.startup.full_validation`).
- **On file change** — the watcher (`sync.watcher`) debounces filesystem events.
  Watcher reliability varies across Docker mount types; keep the scheduler on as
  a fallback.
- **On git commit / branch switch** — `sync.git` re-indexes or validates.
- **On a schedule** — `sync.scheduler.interval_seconds` (default 900s).

## Validate before you run

```bash
pheasant validate pheasant.yaml      # config shape + allowlist + paths
pheasant doctor --config pheasant.yaml   # runtime environment checks
pheasant config show --effective --config pheasant.yaml   # resolved config
```

See the full key-by-key reference in [Configuration](../configuration.md).
