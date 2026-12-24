# Knowledge packs: build plan

Plan for the Knowledge packs proposal, revision 4, checked against main `05900f0a` (2.10.0). The proposal was read against 2.9.1, before #219. The test list is `docs/plans/knowledge-packs-criteria.md`. Branch `feat/knowledge-packs`.

The proposal is built in five steps: (1) the setting on each source, export, open and copy; (2) mount, subscribe, roll back; (3) serve inside one region; (4) serve between regions; (5) merge. This file details step 1 and fixes the shapes the later steps rely on.

Settled by the owner and not reopened: a served knowledge base answers from the index only, with no route to a live source, connector or credential; it works for any knowledge base with virtual parts; embedding mismatches never refuse a knowledge base.

---

## 1. Where main and the proposal differ

| The proposal says | Main at 2.10.0 | What this build does |
|---|---|---|
| A composition holds no files of its own | Since #219 it has its own sources (`launch~artifacts`, `launch~uploads`, `launch~<name>`) in a storage knowledge base only its maker sees | They are one more part, labelled "added here". Only the maker can export them, and only encrypted. Without recipients they are left out and named |
| Opening a pack into a composition is refused | A composition can hold sources | Still refused in step 1. A pack opens as its own knowledge base, which is then added as a part |
| Table answers, entity cards, guides and source export refuse a composition | Entity cards answer from the "home" knowledge base, so they can describe documents that were not selected. Tables, guides and export are still refused or unscoped | Each reads the selected documents |
| One missing part makes the whole composition `UNKNOWN_KNOWLEDGE_BASE` | Unchanged | The other parts answer; the missing one is named to the maker |
| Pack layers include `vectors.lance`, `graph_nodes`, `graph_edges` | The graph is a deterministic function of a parsed document, and `_sync_source` already rebuilds it | No graph layer. See 2.1 |
| Layers are LanceDB files | A Lance dataset is a folder of files with its own parser | Vectors are one flat float32 file. See 2.2 |

## 2. Design

### 2.1 A pack opens through the ordinary sync

A pack holds parsed documents: each document's row, its chunks, its headings and its vectors. Opening one creates a pooled knowledge base whose sources have type `pack`, and a normal sync of each source reads the documents from the pack instead of a folder or a site.

This replaces the row import the proposal sketched, for these reasons:

- The content guard, the size limit, the commit fence, partitions, lanes, cancelling, resuming, job progress and the document ledger already sit on that path. A killed open resumes as an incremental sync.
- The graph is rebuilt from the text here. No node or edge is accepted from outside, so a pack cannot plant one, and nothing about an unselected document can leave through a graph attribute (CMP-7, CMP-11, CMP-12).
- Ids are minted under the new source name, so none has to be rewritten.
- Step 2 becomes a second sync against a newer pack: unchanged documents are skipped by sha256 and vanished ones removed.

What it gives up: graph facts that only an extension can make (GTM provenance nodes) do not travel. Documents and their public addresses do.

### 2.2 The file

One tar, extension `.pkpack`, members in a fixed order:

| Member | Content |
|---|---|
| `manifest.json` | JSON-LD: format version, name, publisher, licence, terms, created time, sections, sources, embedding spaces, counts, and the sha256 and size of every other layer |
| `signature.json` | Ed25519 signature over sha256(`manifest.json`), public key, key fingerprint |
| `documents.parquet` | One row per document: ordinal, source key, path, type, mime, size, sha256, mtime, branch, headings, OKF frontmatter, chunk plan, public address, masked flag, access list |
| `chunks.parquet` | One row per passage: document ordinal, index, text, heading path, lines, pages |
| `vectors-N.f32`, `vectors-N.sha` | One pair per embedding space: float32 rows, and the sha256 of the text each row belongs to |

The pack digest is sha256(`manifest.json`); it covers every layer. An unfinished pack has no signature and cannot be opened.

An encrypted pack is the same tar inside an envelope: a header naming recipients by key, then AES-256-GCM in 1 MiB frames. The content key is wrapped for each recipient with X25519 and HKDF-SHA256. A recipient is a workspace's pack address (`pkaddr1...`), with an optional person: then only that person can open it there.

The region's signing and opening keys are generated once and sealed with the vault's AES-GCM key.

`cryptography`, `numpy` are core dependencies and `duckdb` is the `analytics` extra the image already installs. No new dependency.

### 2.3 What may leave

`services/portability.py` holds one rule per source, read by export and later by serve:

| Source | Pack | Serve |
|---|---|---|
| Folders, files, uploads, saved artifacts, public web pages, repositories with no credential | yes | yes |
| Anything with a connection, an API key or headers; a private repository; Drive; SharePoint | no | yes |
| Live | no, name and type only | no, and cannot be changed |
| Opened from someone else's pack | only if its terms allow | same |

`sources[].sharing.pack` and `.serve` are `auto`, `yes` or `no`. A source's owner or an Admin changes them. Then, per document: held by the guard stays, masked travels masked, private belongs to its owner and needs encryption, a restricted access list stays unless the owner includes it, and a saved artifact needs every document it cites to be in the pack.

The export says what was left out and why. The pack says only that it is partial.

### 2.4 Compositions

`fluid_cut.resolve` already gives a fixed list of documents, each with the ordinary knowledge base it lives in. Export groups that list by origin into sections and applies 2.3 to each source. A document reachable through two parts goes out once, under a part that allows it. Rules, exclusions, topic searches and group names are never written. Another person's part needs their agreement: `pack_approvals` holds one row per owner, part and audience.

### 2.5 Models

A pack records, per embedding space: model, provider, size, and the vectors of 16 fixed sentences. Opening embeds those 16 here. A space matches when the sizes are equal and every cosine is at least 0.995. For a signer other than this region, 64 random passages are embedded and compared as well.

A matching space is offered to the vector writer as a donor by text hash; equal text already embedded in the workspace is reused first, which exists today. Anything left is embedded after the knowledge base opens. With no model the knowledge base is text only. When the spend limit stops the rebuild, the beat resumes it.

The region changing its own model (EMB-9) and a second index for packs that keep their model are step 2.

### 2.6 Status

`portability` on a knowledge base: `status` (`ready`, `catching_up`, `text_only`, `needs_you`, `partial`), `parts`, `vectors`, and `next` with the action and who can take it.

## 3. Where each piece lives

| Piece | Location |
|---|---|
| Format, signing, sealing, reading, model check | `src/pheasant/packs/` (layer 1) |
| Pack source for the sync engine | `packs/connector.py`, chosen in `sync/connectors.connector_for_source` |
| Tables `pack_versions`, `pack_signers`, `pack_keys`, `opened_packs`, `pack_approvals` | `persistence/pack_tables.py`, in `REQUIRED_COLUMNS` and `private_scope.METADATA_ONLY` |
| Operations | `services/portability.py`, `services/packs.py` (export), `services/pack_open.py` (inspect, open, attach), `services/pack_errors.py` |
| HTTP, MCP | `api/pack_routes.py`, `mcp_server/pack_tools.py` |
| UI | `ui/src/packs/` |

HTTP: `GET`/`POST /knowledge-bases/{kb}/packs`, `GET /knowledge-bases/{kb}/packs/{digest}/download`, `POST /knowledge-bases/packs/inspect`, `POST /knowledge-bases/packs/open`, `GET /knowledge-bases/packs/address`, `GET`/`POST /knowledge-bases/packs/signers`, `PUT /sources/{name}/sharing`, `POST /sources/{name}/attach`, `GET`/`POST /knowledge-bases/{kb}/packs/requests`.

MCP: `export_knowledge_base_pack`, `inspect_pack`, `open_pack`. They are not in the agent profile, so an agent's default list does not grow. Trusting a signer and agreeing to share a part are HTTP only and need a signed-in person.

## 4. A copied source

It keeps its original type and settings in `pack.origin`, without address, credential or connection. It is paused and detached: status "needs path" or "connect your own account". Attaching gives it a path or address and runs its first listing. If that listing lacks documents the pack held, nothing is deleted; the list is returned and a person confirms.

## 5. Slices

1. `sharing` setting and the portability rule, on HTTP, MCP and in the overview.
2. Format, keys, signing, sealing, limits.
3. Export for an ordinary knowledge base, as a job.
4. Inspect, trust, open as a copy, model check, catch-up.
5. Compositions: export, own sources, approvals, missing part, the refused reads.
6. Attach and confirm.
7. UI.
8. Tests through HTTP and MCP; docs; the criteria list filled in.

Deferred and refused with `PACK_MODE_UNAVAILABLE` until its step: merge (5).

## 6. Risks

- **A person's agreement is per audience.** A file has no named company unless it is encrypted, so an unencrypted pack's audience is "anyone with the file" and owners are asked about exactly that.
- **A pack cannot be recalled.** The export says so.
- **`/exports` holds packs.** They are kept until deleted, count against that volume, and are listed with their size.

## 7. Step 2 as built

**Series.** `pack_series` holds one row per published knowledge base and `pack_releases` one per version. A manifest names its series, version and previous digest. An update file (format 2) carries the new manifest, the changed documents and passages, and only the vectors the base lacks; applying it must reproduce the digests the manifest states per section.

**Latest record.** `latest.json` is signed: version, digest, updates, redactions, handovers, issued and expires (7 days). A subscriber refuses a lower version. The feed is the region itself, a static https folder, or files opened by hand. Downloads go to public addresses only, follow no redirect and resume.

**Switch.** Download, verification, model check and kept questions all happen first. The switch then runs as the pack source's own sync, under its lease and the commit mutex, in one transaction: rows, passages, graph, manifest, version. Vectors for the new version are written before it and the old ones removed after it.

**Redaction.** The publisher rewrites its kept versions and issues the next. A subscriber applies the list from the latest record before anything else. A subscriber who published onward repeats it for its own series.

**Own index.** `search/pack_index.py` reads the vectors in the opened pack's folder with that model's query embedding. Its hits join the vector arm by position. `VectorIndexer` writes none of those passages to the region's store.

**Not in this step.** The region's own model change still rebuilds in place (EMB-9).

## 8. Step 3: serving inside one region

No network and no token. A grant lives with the serving side; accepting its invitation gives the asking workspace a *link*, a name it can search like any knowledge base. One function, `services/served_gate.cross`, stands between the two.

**Tables** (`persistence/served_tables.py`; all in `REQUIRED_COLUMNS` and `METADATA_ONLY`):

| Table | Holds |
|---|---|
| `served_grants` | Knowledge base, sources, limits, end date, who made it, status, the asking workspace once it accepts |
| `served_links` | Name in the asking workspace, its grant, whether a workspace-wide search includes it |
| `served_tickets` | A random ticket per grant and passage |
| `served_releases` | Which passages of which part a company has received in the last 30 days |
| `served_minutes` | Questions per company and part per minute |
| `served_crossings` | One row per question and side, joined by the crossing id |

**Grant states.** `draft` (an agent prepared it) → `invited` → `accepted` → `active` → `ended`. `paused` is worked out on each call: the owner's account is disabled, the knowledge base is archived, or no part is left. A colleague's grant names a person, so it has no invitation and is active once a signed-in person confirms. Confirming and widening need a signed-in person. Narrowing and ending do not.

**One crossing**, on every call:

1. Read the grant fresh. A wrong company or knowledge base reads as unknown.
2. Count the question against each part and company for this minute.
3. Bind the serving workspace, a grant principal and no identity roles. Search text and vectors over the granted sources only. No graph, no live, no web, no past date, no memory, no usage tracking.
4. Drop private documents, documents with an access list, and saved artifacts that cite something not granted. A composition is resolved as its owner, and `pack_scope` applies each part's own rule and agreement.
5. Build a new record per passage from an allow-list and mint its ticket.
6. Count the passages released, in one transaction per company and part. Past the limit only passages already received come back.
7. Write one row on each side.

**The asking side** (`services/served.py`) sends one text per turn: the person's own words, with secrets masked by `security/egress`. It is sent before the answer is planned and every later search in that turn reads the same reply, so nothing found in any knowledge base can reach a question. Follow-ups add the person's previous question, never a rewrite. Results join by rank.

**Everything else is refused.** `kb_scope.resolve`, which every operation passes, refuses a link by name. HTTP refuses it earlier with a path list.

**Where this differs from the page.** The graph arm is off for served questions: a graph hit is a node and its relationships, and the projection has no field for either. A served record may carry `part`, the label a composition's owner chose. The owner is told about the 80% mark in the grant list and the audit trail. Text that crosses is masked again even when the serving side's guard is off.
