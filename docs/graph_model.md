# Graph Model

pheasant uses a directed multi-graph model, compatible with `networkx.MultiDiGraph`, so multiple relationship types can connect the same pair of nodes.

## Node types

| Type | Purpose |
|---|---|
| `knowledge_base` | Root graph node for one pheasant instance/config domain. |
| `source` | Configured source root. |
| `source_type` | A hub grouping every source of one kind — `repository`, `gdrive`, `web_collection`, `document_folder`. The type was always an *attribute* of each source node, which meant it could be read but never navigated: nothing connected two Confluence spaces to each other. The hub makes that a structure you can see and walk. Hung off the knowledge base **alongside** sources (`kb contains source_type contains source`), never between them, so a source stays one hop from the root and nothing already visible at the default depth is pushed past the horizon. Attributes: `source_type`. |
| `repository`, `branch`, `commit` | Git-aware repository context. |
| `directory`, `file`, `document`, `markdown_note` | Indexed filesystem artifacts. |
| `memory_record` | One agent-memory record (Step 33.7). Still an ordinary Markdown artifact indexed by the ordinary pipeline — the type exists because the graph previously could not say which of its notes an agent had *remembered*. Attributes: `scope`, `subject`, `asserted_at`, `kind`. Its stable ID is unchanged (`file:{source}:{relpath}:branch=none`); only the type attribute is new, so a graph written before 2026-08-11 types these `markdown_note` until its next sync. |
| `heading`, `chunk` | Retrieval and document structure units. `heading` carries a document's structural outline (chapter/section/§ code) and is emitted when a source sets `taxonomy.enabled` — **note it went unemitted from the initial build until 2026-08-06**, so a graph written before then contains none. Attributes: `level`, `number`, `title`, `kind`, `heading_path`, `start_line`, and since 2026-11-21 `order` (its position among the document's sections, from 0) and `page` (when the document has pages). A `chunk` carries `chunk_index`, `start_line`, `end_line` and, for a document read with its pages (a PDF read by PDFium), `page_start` and `page_end`; the `chunks` table has the same two columns. See [Document structure](#document-structure). |
| `symbol` | Code symbols, constants, and call targets extracted from language-aware passes. |
| `entity` | Named systems, products, people, or CamelCase/Title Case mentions. One node per (source, spelling): a **mention**. |
| `canonical_entity` | The registry entry several mentions share (`graph/entity_registry.py`, since 2026-12-15): ``The Kestrel Gateway`` in one source and ``KestrelGateway`` in another refer to one. Matched by rule, strongest signal first: an extension's id (`company_id`, GTM's catalog), an email, a web domain, then the normalized name. Attributes: `entity_key` (`name:` \| `domain:` \| `email:` \| `company:` \| `seed:` + the value) and its label, the best spelling of everything that refers to it now. Bookkeeping, not content: no search returns one. See [Entity registry](#entity-registry). |
| ~~`concept`~~ | **Retired 2026-08-03.** Concept extraction produced 87.2% of a 162k-node graph and 98.6% of its edges while contributing nothing measurable: the retrieval expansion path never fired, the facts panel filled every slot with terms like "limit" and "request info", and the similarity pass it fed emitted zero edges. See `graph.enrichment._add_concept`. |
| `external_reference` | Imported modules, URLs, wiki links, document links, and citations. The OKF pass adds stubs for provenance and computation targets the region does not hold (`reference_type` `okf_source` / `okf_executor` / `okf_attester` / `okf_computation`, `resource_kind` `url` \| `scope` \| `unresolved_path`), so two concepts derived from one wiki page meet at one node. |
| `okf_bundle` | An [Open Knowledge Format](how-to/okf-bundles.md) bundle **detected** inside a source (`graph/okf.py`); emitted since 2026-10-03. Hung off its source by `contains`. Attributes: `okf_root`, `detection` (`explicit` \| `index` \| `conformant_tree`), `okf_version`, `concept_count`, `type_counts`, `trust_counts`, `status_counts`, `attested_computations`, `broken_links`. ID `okf_bundle:{source}:{root or .}`. |
| `okf_type` | One OKF concept `type` within one bundle (`Metric`, `BigQuery Table`, `Attested Computation` …): `bundle contains okf_type contains concept`, the same hub shape as `source_type`. The concept edge carries `concept_id` (the spec's path-minus-`.md`), `status` and `trust_tier`. |
| `tag` | An OKF concept's frontmatter tag, scoped to its bundle (`tag:{source}:{root}:{slug}`); concepts reach it by `tagged_with`. Documented from the initial build, **unemitted until 2026-10-03**. |
| `dependency`, `topic`, `query`, `agent_action` | Optional classification, retrieval audit, and feedback-loop nodes. |

## Edge types

| Type | Purpose |
|---|---|
| `contains`, `indexes`, `has_chunk`, `has_heading` | Hierarchy and indexing relationships. `has_heading` links an artifact to every section it contains; a section `contains` its subsections. Both were documented but unemitted until 2026-08-06. |
| `next_chunk`, `section_has_chunk`, `next_heading` | Where a passage or section sits in its document, since 2026-11-21: a chunk to the next chunk, a section to every chunk holding its own text, a section to the next section in document order. See [Document structure](#document-structure). |
| `mentions`, `derived_from` | Artifact-to-entity/symbol links and reverse provenance. In an OKF bundle, `derived_from` is a concept's `sources[]` entry (`relation: okf_source`) carrying the per-source credibility signals as written (`source_key`, `author`, `usage_count`, `last_modified`, `usage_window`) and `citations` — how many footnotes cite that source's `id`. |
| `imports`, `calls` | Repository/code relationships. |
| `references` | Markdown links, URLs, wiki links, citations, and other external references. |
| `embeds` | A document to an image it shows (`![alt](img.png)`, `![[img.png]]`, `<img src alt>`). Two edges per link, like `references`: one to the `external_reference` stub (`reference_type: image_link`, the author's `alt` on the stub) at enrichment, and one to the resolved `image` artifact in the global post-pass (`graph.media_links.resolve_image_edges`), carrying `reference`, `alt`, `cross_source` and `enrichment_pass: image_resolution`. Resolution tries the path relative to the document, then a path-suffix match preferring the document's own source. Remote and `data:` images are not links to anything this region holds and stay `references`. What an answer's **figures** are read from (`graph.figures`). |
| ~~`similar_to`~~ | **Retired 2026-08-03** with the concept layer it keyed off. Not a silent loss: a live 2,132-file graph contained zero of these edges, so the pairwise pass that produced them was doing a full artifact-by-artifact scan every sync and emitting nothing. |
| `links_to`, `tagged_with` | Markdown/document relationships, **unemitted until 2026-10-03**, now drawn inside OKF bundles. `links_to` carries `relation`: `body_link` (a concept's Markdown link, resolved against the document and then the bundle root), `index_entry` (an `index.md` listing, with `title`/`description`/`section`) or `log_entry` (a `log.md` mention, with every dated `entries` item and `last_date`). It sits *beside* the resolver's `references` edge for the same link rather than replacing it. |
| `indexed_by` | An OKF bundle document to its **nearest** `index.md` (the closest one in its own folder or above, inside the bundle; `relation: nearest_index`). Attributes: `index_path`, `levels` (folders up), `listed` and `listed_via` (`file` \| `folder` \| null), the entry's `title`, `description` and `section`, and what they state, read without a model: `statement` (`superseded` \| `deprecated` \| `stale` \| `draft` \| `current` \| null), `matched`, `stated_date`. Repository boilerplate (`README.md` ...) and the index and log files themselves get none. Retrieval follows it one hop (`graph/okf_index.py`). New 2026-11-20. |
| `executed_by`, `attested_by`, `computed_by` | An OKF `Attested Computation` to its `executor.resource` (with `receipt`), `attester.resource`, and `computation` file. New 2026-10-03. |
| `about` | What an agent-memory record is *about* (Step 33.7): the record to the corpus artifact, symbol, heading or entity it refers to. Attributes: `record_id`, `match_signal` (`reference` \| `symbol` \| `heading` \| `entity`, strongest first — a record takes the first that fires), `matched` (what actually matched) and `confidence`. Capped per record, so total `about` edges stay bounded by `records x targets`. A lexical/BM25 rung was deliberately **not** materialized: the search index answers that at query time, and materializing it is how the concept layer reached 98.6% of all edges. |
| `belongs_to_branch`, `at_commit`, `supersedes` | Git and version lineage. In an OKF bundle, `supersedes` is drawn from a `status: deprecated` concept to the **one** current concept of its own type it links to (`rule: deprecated_links_to_current_of_same_type`); with two candidates it declines. `supersedes` was documented from the initial build but **unemitted until 2026-08-11**, when Step 33.7 began drawing it between agent-memory records — before that a correction existed only as a frontmatter string resolved in Python, and the graph could not answer "what replaced this". |
| `subsumes` | A near-duplicate cluster's medoid to the records it absorbed (compaction Phase 3): the canonical record to each demoted (`tier=cold`) member. Attributes: `enrichment_pass`. Drawn straight from `memory_records.subsumed_by`, **not** through the `about` ladder — that ladder is corpus-only by design (a memory must not be matched against symbols/headings/entities extracted from *another* memory), and a subsumption is memory-to-memory by definition. Deliberately distinct from `supersedes`: a subsumed record is redundant but still *true*, so `subsumed_by` never feeds `effective_valid_until` — conflating the two would silently expire facts that are still valid. See `docs/artifact-records.md` §8 and `pheasant.artifacts.compaction`. |
| ~~`generated_note`~~ | **Retired 2026-08-16** with the Obsidian projection it described. Like `heading`/`has_heading` before 2026-08-06, it was documented from the initial build and **never emitted** — no graph written by any release contains one. |
| `retrieved_by`, `modified_by` | Agent audit. |
| `refers_to` | A mention (`entity`) to its `canonical_entity`, one per mention. Attributes: `signal` (`company_id` \| `email` \| `domain` \| `name`, or `seed:<signal>` when a seed matched) and `enrichment_pass: entity_registry`. Never ranked (`graph.provenance.UNRANKED_EDGE_TYPES`), like the provenance edges. |

## Document structure

An indexed GTM catalog profile has `derived_from` edges to file-owned
`gtm_evidence` nodes. Each node identifies the publisher domain, evidence
kind and date, and the field keys that cite it. The company document's ACL
applies to its evidence nodes. A new revision retracts citations it dropped.

Since 2026-11-21 (`graph/provenance.py`) a document's chunks and sections are
ordered and linked in the graph, not only in the rows:

- `next_chunk`: chunk *i* to chunk *i + 1* of the same document. A chunk's
  predecessor is its incoming `next_chunk`.
- `section_has_chunk`: a `heading` to every chunk holding any of the section's
  own text, which runs from its line to the line before the next heading of any
  level. A chunk packed across two sections belongs to both, and text before
  the first heading belongs to none. The enclosing section is still `contains`.
- `next_heading`: a heading to the next heading in document order, whatever its
  level. `order` on the heading is the same position as a number.
- Pages: `page_start`/`page_end` on a chunk and `page` on a heading, read from
  where each page starts in the extracted text. Only PDFs read by PDFium have
  them (the builtin and sandboxed PDF readers, and every other format, have
  none). An empty page holds no line, so no chunk is on it. The text is
  byte-identical to what the reader produced before pages were kept, so chunk
  ids, hashes and every index are unchanged.

**None of it ranks.** Relationship search skips the three edge types (in the
row store's narrowing too), node search skips the attributes, and the node
index never holds them; answer facts treat the edges as structural, answer
expansion does not start from a chunk or a section, and a search's `expand`
skips the edges unless they are named in `edge_types`.
`tests/test_chunk_provenance.py` holds every one of those against the same
corpus with the structure removed. A walk (`get_graph_neighbors`) from a chunk
or a section does follow them; from a document, folder or source it reaches
the same nodes in the same order as before, because every new edge points at
a node the walk has already reached.

Decision note: additions to the vocabulary, not a change to any ID (rule 3).
Every chunk and heading id is what it was. A graph written before this has
none of it until each document is indexed again, so a region adopts it with a
`full` sync (or as its documents change); nothing is migrated, and the
`chunks` columns arrive empty. On the same re-index, sections a document no
longer has are now removed from the graph, where before they stayed beside
their replacements until a full sync.

## Stable IDs

Stable IDs must include source identity and enough path/hash/context to support idempotent upserts:

```text
<node_type>:<source_id>:<stable_path_or_hash>:<optional_context>
```

Examples:

```text
source_type:local-pheasant:repository
source:local-pheasant:pheasant-codebase
file:pheasant-codebase:src/pheasant/cli.py:branch=main
chunk:pheasant-codebase:src/pheasant/cli.py:sha256=abc123:chunk=0004
heading:contracts:msa.pdf:sha256=1f4b2c9d0e7a3b58
symbol:pheasant-codebase:src/pheasant/cli.py:PheasantCli.main
commit:pheasant-codebase:6f2a9c1
```

For an unbounded enrichment value such as a generated URL or citation, normal
IDs remain unchanged until they reach the storage-safe limit. Longer values
keep their source and prefix context and end in a deterministic
`:sha256=<digest>` suffix; the original reference remains in node attributes.

**Decision (2026-12-12): sources of a pooled knowledge base.** A knowledge
base created on a region's shared resources
([how-to](how-to/knowledge-bases.md)) stores each source as
`<kb>~<name>`, so its ids read `file:<kb>~<name>:<path>:branch=<b>`. The
grammar is unchanged: `~` is one more character of `<source_id>`, which no
configured source name may contain together with a pooled knowledge base's
id. Every id of the configured knowledge base is unchanged, so no migration
is owed. Surfaces show the name without the prefix (`registry/kb_names.py`).

## Web collection paths

A listed URL's relative path is `{host}/{path}`, each segment reduced to
`[A-Za-z0-9._-]`, with `.txt` added when the path has no suffix; the
artifact ID is `file:{source}:{relpath}:branch=none` as for any file. Two URLs
can reduce to one path: a page listed with and without its trailing slash, or
titles in a script the reduction turns into `_`. Each URL on a shared path then
ends `-{digest}` before its suffix, the digest being the first 8 hex characters
of the sha256 of its exact URL (`web_connector._distinct_paths`). Decision
note: an addition to the grammar, not a change. Every path no other URL shares
is exactly what it was. A shared path never named one page -- each sync
rewrote it with whichever URL came last, and a `full` sync failed on its
duplicate chunk ID -- so the stored artifact under it drops out of the listing
and the next sync removes it, as for any page taken off the list. No migration
is owed (rule 3).

## Required provenance

Nodes and search results should record source ID, knowledge base ID, relative path, content hash, indexed timestamp, branch, commit, and parser/rule provenance when available.

**Decision (2026-12-15): canonical entities.** Mention ids are unchanged:
`entity:<kb>:<source>:<slug>` stays one node per source and spelling, and a
new `canonical_entity:<kb>:<kind>:<value>` node joins them through
`refers_to`. The value is the key's own text when the id slug would leave it
as it is (`canonical_entity:<kb>:name:kestrelgateway`), and otherwise the slug
plus ten hex characters of the value's sha256
(`canonical_entity:<kb>:name:check-7e4d47c411` for `^CHECK`), because the
slug lowercases and dashes characters and two keys must never share a node.
Nothing existing changes id, so no migration is owed; a region gains the
nodes on its next sync of each source.

## Entity registry

`graph/entity_registry.py` runs after the cross-source pass on every sync
(`enrich.entities_seconds` on the sync's span): over every mention of the
source on a `full` sync, over the mentions its changed documents name
otherwise. The name rule folds what is spelling and keeps what is meaning:

- folded: a leading article, preposition or determiner (``The``, ``On``,
  ``Every``), a possessive, CamelCase against spacing (``ServicePrincipal``),
  case, punctuation, dotted initials (``J.P.``), a trailing legal suffix
  (``Inc``, ``GmbH`` ...), an acronym's plural (``APIs``), and the number of
  the last word of a name of several words (``Logic Apps``);
- kept: a one-word name's number (``Window`` is not ``Windows``) and one word
  in capitals (``CHECK`` is a keyword or a heading, ``Check`` a word).

Extensions contribute **seeds** (`Extension.entity_seeds`: GTM's catalog
companies with their names and websites), so ``microsoft.com`` and
``Microsoft`` meet at the catalog's company; an alias two seeds share joins
neither. Measured on 277 hand-labelled pairs (`tests/fixtures/entity/pairs.json`,
from a real region's labels plus company, domain and address forms):
precision 107/107, and 107 of 139 true duplicates merged (77%). What it
misses is written down there: vendor prefixes (``Key Vault`` / ``Azure Key
Vault``), verbs extraction left on (``Enable Application Insights``),
abbreviations (``AWS``), and ``&`` against ``and``.

Every canonical entity a pass touches is *settled*: named by the best
spelling among everything that refers to it now (words before run-together,
shortest, then alphabetical, so not by sync order) and removed once nothing
does, so an incremental sync leaves what a full one would
(`tests/test_entity_registry.py`). The card (`services/entities.py`; HTTP
`GET /entities`, MCP `get_entity`) is read through the caller: a mention
counts only when a document the caller may read mentions it, the spellings
come from those alone, and an entity with none is `UNKNOWN_ENTITY` (404,
never 403).

## Enrichment passes

pheasant runs deterministic enrichment during sync:

- Code pass: extracts imports, classes, functions, constants and call targets.
  Python is read with the standard library's `ast`; 22 further languages are
  read by deterministic patterns over text with comments and strings masked
  out (`graph/code_analysis.py`), with no grammar dependency and no model.
  Each symbol carries its `language`. Call targets are keyed by name per
  source; a non-Python call target's ID also carries its language
  (`symbol:{kb}:{source}:call:{language}:{name}`), so a Go `Open` and a Rust
  `open` stay apart. Python's call-target ID is unchanged.

  A defined symbol's ID is `symbol:{kb}:{source}:{path}:{name}-{line}`, with
  the name slugged (lowercased, leading `_` stripped). Two *different* names on
  one line can therefore slug alike: ctypes' `_LARGE_INTEGER = LARGE_INTEGER`.
  The first keeps the plain ID and each later one ends `-{line}-{digest}`,
  the digest being the first 8 hex characters of the sha256 of its exact
  name. Decision note: this is an addition to the grammar, not a change.
  Every ID that does not collide is exactly what it was, and an ID that
  collides was never stored, because the second insert broke the `symbols`
  primary key and aborted the file on both backends. So no persisted graph
  needs a migration (rule 3). A repeat of the same name on the same line is
  one symbol.

  | Language | Imports recorded as | Resolves to a file |
  |---|---|---|
  | JavaScript / TypeScript (incl. `.vue`, `.svelte`) | `js_import` | Relative specifiers, with implied suffixes, `index.*` and TypeScript's `./x.js` → `x.ts`. Packages do not. |
  | Go | `go_import` | Every non-test `.go` file in the package directory, matched on at least two trailing path segments (one is the standard library). |
  | Rust | `rust_mod`, `rust_use` | `mod x;` by the 2018 module rules; `use crate::…`. Not `std`, external crates, `self::`/`super::`. |
  | Java / Kotlin / Scala / Groovy | `jvm_import` | By package path, preferring the importer's own language. Not wildcards. |
  | C / C++ / Objective-C | `c_include`, `c_system_include` | Quoted includes, relative to the file then by suffix. Not `<…>`. |
  | C# | `csharp_using` | Never: a namespace names no file. |
  | Ruby | `ruby_require`, `ruby_require_relative` | Both. |
  | PHP | `php_include`, `php_use` | Includes; `use` by PSR-4 path (vendor prefix optional). |
  | Swift | `swift_import` | Never: modules name no file. |
  | Dart | `dart_import` | Relative and `package:` imports. Not `dart:`. |
  | Zig | `zig_import` | `@import("x.zig")`. Not `std`. |
  | Haskell | `haskell_import` | By module path. Calls are not extracted: application needs no parentheses. |
  | Elixir | `elixir_module` | `alias`/`import`/`use`/`require` by snake-cased path. |
  | Erlang | `erlang_include`, `erlang_module` | Both. |
  | Clojure | `clojure_ns` | `:require` namespaces (`-` → `_`). |
  | Lua | `lua_require` | `a.b` → `a/b.lua` or `a/b/init.lua`. |
  | Shell | `shell_source` | `source`/`.` of a relative path. Calls are not extracted. |
  | Protocol Buffers | `proto_import` | By path. |

  Pattern reading errs towards a missing edge over an invented one: a call
  through a variable, a macro or dynamic dispatch is not seen.

  An edit is retracted, not just added to: when a file is re-indexed, the
  imports (with their resolved file edges), calls and symbols its new text no
  longer implies are removed, in every language including Python, and shared
  import stubs, call targets and entities nothing points at any more go with
  them (`graph/retraction.py`). After an edit, an incremental sync leaves the
  same graph a full sync of the edited tree draws. Document `references` are
  not retracted yet.
- Markdown/document pass: extracts headings, links, wiki links, URLs, citations and named mentions.
- Internal reference resolution: a post-sync pass that turns a file's imports
  and document links into edges pointing at **the file they resolve to**,
  by longest-suffix path match (`agent_framework._workflows._checkpoint` →
  `.../agent_framework/_workflows/_checkpoint.py`). Deterministic and
  rule-based — no LLM. Same-source targets carry
  `enrichment_pass: internal_resolution`; cross-source ones keep
  `cross_source_resolution`.

  This is the file-to-file connectivity the graph advertised and did not have.
  Resolution used to skip same-source targets on the belief that intra-source
  enrichment already covered them; it did not, so a single-source knowledge
  base — the common case — had **zero** file→file import edges while carrying
  1,871 `imports` edges that all terminated at a bare module name.

Graph-derived terms are also written to the state database so hybrid search can surface multiple relevant files for a cross-file query, even when no single chunk contains every query term.

Search runs in three modes. `text` queries the full-text index (pg_textsearch BM25) over chunk content and paths. `graph` matches directly against the live graph — node labels, types and attribute values, plus relationship types and endpoint labels — so enrichment outputs (symbols, entities, external references) and the relationships between them are first-class search targets, not just the chunk text they were derived from. `hybrid` (the default) runs both and merges the results, de-duplicating by node and re-ranking by score. The retrieval mode and the maximum result count are both caller-adjustable.

## Typed artifact adoption and citation targets

Canonical `artifact` sources produce `artifact_record` document nodes, using
the same source/path stable IDs as legacy `memory_record` nodes. Registration
adopts legacy definitions in place and enables the artifact taxonomy policy.
Derived `memory_*` projection tables and historical edges remain compatible.
Saved artifact index pages reference evidence with source-qualified
`pheasant://document/<source>/<path>` targets. Resolution requires both source
and path, so equal filenames from separate sources cannot silently cross-link.
