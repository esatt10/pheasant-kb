"""Every pheasant retrieval capability, as one typed object.

This is the toolbelt a question-answering workflow is handed. It is
deliberately **framework-agnostic** — no LangGraph, no LangChain, no LLM —
so the same surface backs the built-in single-shot workflow, the LangGraph
agent, and anything a user registers of their own. A workflow that wants a
different agent framework re-uses this rather than re-deriving how to reach
pheasant's index.

It covers the full retrieval surface, not just "search":

* ``search`` — the hybrid self-search in every mode (``text`` / ``graph`` /
  ``vector`` / ``hybrid``), the same call the MCP ``search_context`` tool
  and ``POST /search`` make.
* ``neighbors`` / ``slice`` — typed graph traversal, so a workflow can walk
  from a hit into related material that lexical search never surfaces.
* ``documents`` — cited chunks joined back up into the **files** they came
  from, in order, with line spans, headings and artifact metadata. Search
  scores chunks; questions are answered by files, and a 500-character chunk
  preview is how you get an answer that names exactly the right file and
  says nothing about it.
* ``metadata`` — the cheap half of that: what the index knows *about* a set
  of files without reading them, for the grade step deciding whether to
  search again.
* ``content`` — full indexed text for a single node.
* ``facts`` — one-hop subject–predicate–object triples off the graph.
* ``figures`` — the images cited documents show (``embeds`` edges), numbered
  for ``[fig:n]`` markers.
* ``capabilities`` — what this region can do right now *and how it is
  shaped*: sources and their types, directory layout, languages, the
  vocabulary its own documents use, the symbols its code defines. A planner
  handed a row count writes generic queries; one handed the structure writes
  queries that hit the lexical index exactly.

Every method is read-only and side-effect free.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
from functools import wraps
from typing import Any

from pheasant.assistant.document_assembly import (
    LARGE_FILE_BYTES,
    _chunk_label,
    _descriptor_selection,
    _is_code,
    _reassemble_selected,
    _selected_output_length,
    question_anchors,
    question_terms,
)
from pheasant.assistant.providers import note_model_used
from pheasant.graph.traversal import neighbors as _graph_neighbors
from pheasant.graph.traversal import slice_ as _graph_slice
from pheasant.ingestion.content_types import ARTIFACT_TYPES
from pheasant.search import corpus_shape
from pheasant.search.criteria import path_scope, path_within
from pheasant.search.text_store import QUERY_STOPWORDS

logger = logging.getLogger(__name__)

VALID_MODES = ("hybrid", "text", "graph", "vector")

#: Nodes one expansion walk may visit. An answer keeps a handful of documents
#: per hit, but an unbounded walk enumerated everything within `depth` hops --
#: and two hops off a web page goes through entities like "netsuite" that every
#: page of the source mentions: 24,970 neighbours for one entity, tens of
#: thousands of nodes per hit, four hits per round. On the Azure fleet that held
#: the graph service on Postgres reads until it failed its liveness probe, and
#: every compose answer fell over with it. Bounded, the walk reads each hub's
#: first pairs in key order (`persistence/graph_frontier.py`), and the kept
#: documents are the walk's BFS prefix, the ones an unbounded walk would have
#: offered first.
EXPAND_MAX_NODES = 200

#: Node ids graph expansion does not walk from (chunk and section nodes); see `_expand`.
_NOT_EXPANDED = ("chunk:", "heading:")

#: How long an answer waits for its expansion, once, before going on without
#: it. Expansion adds evidence the direct hits did not find, so it is
#: best-effort like facts and figures; with the client's 30 s and one retry a
#: slow walk cost every agentic round a minute (measured on the Azure fleet).
EXPAND_TIMEOUT_SECONDS = 10.0


def _timed_request_stage(name: str):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            started = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                from pheasant.request_budget import record_active_timing

                record_active_timing(name, time.perf_counter() - started)

        return wrapped

    return decorate


#: ``(kb, artifacts, chunks)`` → :class:`RetrievalStructure`. The corpus's
#: shape only changes when a sync does, so deriving it per question would be
#: a fixed tax on every plan step for an answer that did not move.
_STRUCTURE_CACHE: dict[tuple, Any] = {}


def _top_directories_sql(state: Any) -> str:
    """Directory roll-up: the twelve largest top-level folders."""

    return (
        "SELECT CASE WHEN strpos(relative_path, '/') > 0 "
        "THEN substr(relative_path, 1, strpos(relative_path, '/') - 1) "
        "ELSE '(root)' END AS dir, COUNT(*) AS n "
        "FROM artifacts WHERE relative_path IS NOT NULL "
        "GROUP BY dir ORDER BY n DESC LIMIT 12"
    )


@dataclass
class Passage:
    """One retrieved piece of evidence, normalized across search modes."""

    node_id: str | None
    chunk_id: str | None
    title: str
    relative_path: str | None
    source_id: str | None
    type: str | None
    score: float
    snippet: str
    mode: str
    # The section this evidence sits in, for sources that extract a taxonomy.
    # The answering prompt already labels each block with it; carrying it here
    # is what lets a citation say *which section* answered rather than only
    # which file.
    heading_path: str | None = None
    # The *kind* of source this evidence came from (repository, gdrive, …),
    # carried for the same reason as heading_path: a citation that can only
    # name a file cannot say whether the claim came out of the codebase or out
    # of a Slack thread, and that is usually what decides how much to trust it.
    source_type: str | None = None
    # Set when this evidence is a remembered assertion rather than a document
    # (Step 33.6). Carried here for the same reason as heading_path: the
    # answering prompt and the citation both need to say so, and neither can
    # infer it from a path that merely happens to start with a scope directory.
    memory: dict | None = None
    raw: dict = field(default_factory=dict, repr=False)
    artifact: dict | None = None
    # What the passage's nearest OKF index says of it (`graph/okf_index.py`):
    # carried so the prompt can say a document is listed as superseded or
    # stale even when the document's own frontmatter has not caught up.
    okf: dict | None = None

    def key(self) -> str:
        return str(self.chunk_id or self.node_id or self.title)


# Semantic edge types a graph walk can follow. The structural three
# (contains / indexes / has_chunk) are deliberately omitted: they say "this
# file is in this folder", which is never the reason to traverse.
TRAVERSABLE_EDGES = ("mentions", "references", "imports", "calls", "similar_to")


@dataclass
class RetrievalStructure:
    """How this knowledge base is *shaped*, not merely how big it is.

    A planner told only "2,132 indexed files" writes generic queries against
    a corpus it is guessing about. A planner told the corpus is a **git
    repository** of Python under ``python/packages/``, whose own recurring
    vocabulary is "workflow", "executor", "checkpoint", writes queries that
    land on exact identifiers and real paths — which is what the lexical
    half of the index rewards.

    Every field is read straight off the index: SQL aggregates and the
    graph's maintained type counts. No LLM, no sampling, no guessing, so the
    same corpus always describes itself the same way.
    """

    sources: list[dict] = field(default_factory=list)
    content_types: list[tuple[str, int]] = field(default_factory=list)
    languages: list[tuple[str, int]] = field(default_factory=list)
    top_directories: list[tuple[str, int]] = field(default_factory=list)
    node_types: dict[str, int] = field(default_factory=dict)
    concepts: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.sources or self.content_types or self.top_directories)

    def as_lines(self) -> list[str]:
        """The structural half of the planner's context."""
        lines: list[str] = []
        if self.sources:
            lines.append("Sources:")
            for source in self.sources:
                kind = source.get("type") or "source"
                lines.append(f"  - {source['name']} ({kind}, {source['artifacts']} files)")
        if self.top_directories:
            lines.append(
                "Layout — top directories by file count: "
                + ", ".join(f"{path}/ ({count})" for path, count in self.top_directories)
            )
        if self.content_types:
            lines.append(
                "File types: "
                + ", ".join(f"{name} ({count})" for name, count in self.content_types)
            )
        if self.languages:
            lines.append(
                "Code languages: "
                + ", ".join(f"{name} ({count})" for name, count in self.languages)
            )
        if self.node_types:
            ordered = sorted(self.node_types.items(), key=lambda kv: -kv[1])
            lines.append(
                "Knowledge graph nodes: "
                + ", ".join(f"{name} ({count})" for name, count in ordered)
            )
            lines.append(f"Traversable edges: {', '.join(TRAVERSABLE_EDGES)}")
        if self.concepts:
            lines.append(
                "Recurring vocabulary in this corpus (use these words): " + ", ".join(self.concepts)
            )
        if self.symbols:
            lines.append("Prominent code symbols: " + ", ".join(self.symbols))
        return lines


@dataclass
class Document:
    """A file reassembled from its chunks, with the metadata that frames it.

    Search scores chunks; questions are answered by files. This is the
    join-back: ordered chunk text under one heading, plus what the index
    already knows about the artifact it came from.
    """

    node_id: str
    text: str
    relative_path: str | None = None
    source_id: str | None = None
    type: str | None = None
    language: str | None = None
    size_bytes: int | None = None
    git_branch: str | None = None
    chunk_count: int = 0
    included_chunks: int = 0
    line_span: tuple[int, int] | None = None
    symbols: list[str] = field(default_factory=list)
    truncated: bool = False
    #: Chunks of an excerpt added because they match the question (not cited).
    question_chunks: int = 0

    def describe(self) -> str:
        """One line of provenance, for the prompt header above the text."""
        bits: list[str] = []
        if self.type:
            bits.append(str(self.type))
        if self.language and self.language != self.type:
            bits.append(str(self.language))
        if self.line_span:
            bits.append(f"lines {self.line_span[0]}-{self.line_span[1]}")
        if self.chunk_count:
            if self.truncated:
                bits.append(f"{self.included_chunks} of {self.chunk_count} chunks shown")
            else:
                bits.append(f"complete file, {self.chunk_count} chunk(s)")
        if self.source_id:
            bits.append(f"source: {self.source_id}")
        if self.git_branch:
            bits.append(f"branch: {self.git_branch}")
        line = " · ".join(bits)
        if self.symbols:
            line += "\ndefines: " + ", ".join(self.symbols)
        return line


@dataclass
class RetrievalCapabilities:
    """What this knowledge base can answer with, right now."""

    knowledge_base: str
    sources: list[str]
    modes: list[str]
    vector_enabled: bool
    vector_count: int
    chunk_count: int
    artifact_count: int
    node_counts: dict[str, int]
    structure: RetrievalStructure = field(default_factory=RetrievalStructure)

    def as_prompt_context(self) -> str:
        """A compact description a planner LLM can reason over."""
        lines = [
            f"Knowledge base: {self.knowledge_base}",
            f"Indexed files: {self.artifact_count}; passages: {self.chunk_count}",
        ]
        structural = self.structure.as_lines()
        if structural:
            lines.extend(structural)
        else:
            # No structure available (no state store) — fall back to the flat
            # source list rather than saying nothing about the corpus.
            lines.append(f"Sources: {', '.join(self.sources) if self.sources else '(none)'}")
        lines.append(f"Search modes available: {', '.join(self.modes)}")
        if self.vector_enabled:
            lines.append(f"Semantic (vector) index: {self.vector_count} vectors built")
        else:
            lines.append("Semantic (vector) index: not enabled — lexical + graph only")
        return "\n".join(lines)


class PheasantRetriever:
    """Read-only access to a knowledge base's full retrieval surface."""

    def __init__(
        self,
        *,
        search: Any,
        knowledge_base: str,
        graph: Any = None,
        state: Any = None,
        config: Any = None,
        memory: Any = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
        exclusion: Any = None,
        source_names: list[str] | None = None,
        exclude_sources: list[str] | None = None,
        attachments: Any = None,
        live: Any = None,
        annotate_okf: bool = True,
    ) -> None:
        self.search_engine = search
        # Live sources this question asks beside the index (a
        # `federation.arm.LiveQuery`), on every hybrid search of the loop.
        self.live = live
        self.annotate_okf = annotate_okf
        # Files attached to this question and not yet indexed
        # (`services.attachments.Reader`): read now, and offered beside every
        # search's hits so each search of the answering loop sees them.
        self.attachments = attachments
        self.knowledge_base = knowledge_base
        self.graph = graph
        self.state = state
        self.config = config
        # Step 33.10 — how memory takes part in *this* question. Held on the
        # retriever rather than passed per call: an answering loop issues many
        # searches and every one of them must see the same policy, or a chat
        # turn could half-honour a toggle the user set.
        self.memory = memory
        # Scope this answer to (or away from) kinds of source — the same
        # reasoning as `memory` above: an answering loop issues many searches
        # and every one of them has to see the same scope, or a single turn
        # could half-honour it. Applied in `search`, so every workflow and
        # every `multi_search` fan-out inherits it without threading a
        # parameter through each call signature.
        self.source_types = list(source_types) if source_types else None
        self.exclude_source_types = list(exclude_source_types) if exclude_source_types else None
        self.source_name = source_name
        # Several sources at once: a post-filter every search applies and every
        # graph or document read re-checks (`_artifact_allowed`), like the
        # source-type scope above.
        self.source_names = set(source_names) if source_names else None
        # Sources to leave out (the artifacts toggle's `exclude`), held and
        # re-checked like `source_names`.
        self.exclude_sources = set(exclude_sources) if exclude_sources else None
        # One file or folder of the source (the taxonomy view's "search only
        # here"), held for the same reason: every search and every graph or
        # document read in this answer must stay inside it.
        self.path_prefix = path_scope(path_prefix) or None
        self.exclusion = exclusion or None  # documents `@exclude` left out
        self.principal = principal
        self.principal_groups = list(principal_groups or ())
        # Per-request memo: an agent loop re-issues overlapping queries, and
        # paying twice for the identical (query, mode, limit, source) tuple is
        # pure waste — pheasant's index does not change mid-answer.
        self._cache: dict[tuple, list[Passage]] = {}
        self._metadata_cache: dict[tuple, dict[str, dict[str, Any]]] = {}
        self._document_cache: dict[tuple, dict[str, Document]] = {}
        self._source_type_cache: dict[str, str] | None = None
        self._source_name_cache: dict[str, str] | None = None
        self._memory_context: tuple[Any, dict[str, dict[str, Any]]] | None = None
        self._acl_identity_cache: set[str] | None = None
        self._arm_failures: list[dict[str, str]] = []
        self._withheld = 0  # most documents sharing kept back from one search
        self._diagnostic_lock = threading.Lock()

    def _artifact_allowed(
        self,
        artifact_id: str,
        *,
        source_id: str | None = None,
        artifact_type: str | None = None,
        relative_path: str | None = None,
    ) -> bool:
        """Reapply caller scope before graph or cached content becomes evidence."""
        if self.state is not None and (
            self.source_name
            or self.source_names
            or self.exclude_sources
            or self.source_types
            or self.exclude_source_types
        ):
            self._load_source_mappings()
        raw_source = str(source_id or "")
        canonical_source = (self._source_name_cache or {}).get(raw_source, raw_source)
        if self.source_name and self.source_name not in {raw_source, canonical_source}:
            return False
        if self.source_names and not self.source_names & {raw_source, canonical_source}:
            return False
        if self.exclude_sources and self.exclude_sources & {raw_source, canonical_source}:
            return False
        if self.path_prefix and not path_within(relative_path, self.path_prefix):
            return False
        if self.exclusion and not self.exclusion.admits(
            {"node_id": artifact_id, "source_id": raw_source, "relative_path": relative_path}
        ):
            return False
        source_type = (self._source_type_cache or {}).get(raw_source) or (
            self._source_type_cache or {}
        ).get(canonical_source)
        if self.source_types and source_type not in self.source_types:
            return False
        if self.exclude_source_types and source_type in self.exclude_source_types:
            return False

        if self.state is not None:
            from pheasant.artifacts.policy import (
                MemoryPolicy,
                admits,
                load_memory_index,
                utc_now_iso,
            )

            if self._memory_context is None:
                configured_memory = getattr(
                    getattr(self.config, "memory", None), "default_policy", None
                )
                policy = MemoryPolicy.parse(
                    self.memory if self.memory is not None else configured_memory
                )
                self._memory_context = (policy, load_memory_index(self.state))
            policy, memory_index = self._memory_context
            memory_record = memory_index.get(artifact_id)
            if not admits(policy, memory_record, now=utc_now_iso()):
                return False

        security = getattr(self.config, "security", None)
        if security is not None and getattr(security, "acl_enforced", False):
            if self.state is None:
                return False
            from pheasant.security.acl import expand_principal, is_allowed

            if self._acl_identity_cache is None:
                identities = expand_principal(
                    self.principal, self.principal_groups, getattr(security, "groups", None)
                )
                if identities is not None and self.principal:
                    from pheasant.security.idp import fresh_idp_groups

                    identities |= fresh_idp_groups(self.state, self.principal, security.idp)
                self._acl_identity_cache = identities or set()
            identities = self._acl_identity_cache
            acls = self.state.artifact_acls([artifact_id])
            if artifact_id not in acls or not is_allowed(
                acls[artifact_id],
                identities,
                default_public=getattr(security, "default_visibility", "public") != "private",
            ):
                return False
        return True

    def _load_source_mappings(self) -> None:
        if self._source_type_cache is not None or self.state is None:
            return
        self._source_type_cache = {}
        self._source_name_cache = {}
        try:
            for row in self.state.rows("SELECT id, name, type FROM sources"):
                source_id_value = str(row["id"] or "")
                source_name_value = str(row["name"] or "")
                source_type_value = str(row["type"] or "")
                if source_id_value:
                    self._source_type_cache[source_id_value] = source_type_value
                    self._source_name_cache[source_id_value] = source_name_value
                if source_name_value:
                    self._source_type_cache[source_name_value] = source_type_value
                    self._source_name_cache[source_name_value] = source_name_value
        except Exception:
            pass

    def _cached_passage_allowed(self, passage: Passage, source_name: str | None = None) -> bool:
        """Recheck scope when request-local search results are reused."""
        artifact_id = str(passage.node_id or "")
        if not artifact_id or not self._artifact_allowed(
            artifact_id,
            source_id=passage.source_id,
            artifact_type=passage.type,
            relative_path=passage.relative_path,
        ):
            return False
        requested_source = source_name or self.source_name
        if requested_source:
            self._load_source_mappings()
            raw_source = str(passage.source_id or "")
            canonical = (self._source_name_cache or {}).get(raw_source, raw_source)
            if requested_source not in {raw_source, canonical}:
                return False
        return True

    # ---------------------------------------------------------------- search

    @_timed_request_stage("retrieval_search")
    def search(
        self,
        query: str,
        *,
        mode: str = "hybrid",
        limit: int = 8,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> list[Passage]:
        """Run the hybrid self-search and normalize the hits."""
        query = (query or "").strip()
        if not query:
            return []
        mode = mode if mode in VALID_MODES else "hybrid"
        cache_key = (
            query,
            mode,
            limit,
            source_name,
            principal,
            tuple(sorted(set(principal_groups or ()))),
            str(self.memory),
            tuple(self.source_types or ()),
            tuple(self.exclude_source_types or ()),
            tuple(sorted(self.source_names or ())),
            tuple(sorted(self.exclude_sources or ())),
            self.path_prefix,
            id(self.exclusion),
            id(self.live),
        )
        if cache_key in self._cache:
            return self._with_attachments(
                query,
                mode,
                limit,
                [
                    passage
                    for passage in self._cache[cache_key]
                    if self._cached_passage_allowed(passage, source_name)
                ],
            )

        # The same over-fetch the two surfaces do, for the same reason and
        # through the same parameter. This path had none at all: it filtered
        # by source type *after* retrieval and returned whatever survived, so
        # a grounded answer built on a type-filtered corpus silently had fewer
        # passages to work from than the caller asked for — the failure mode
        # is a thinner answer, which reads as the corpus being thin.
        filtering = bool(
            self.source_types
            or self.exclude_source_types
            or self.source_names
            or self.exclude_sources
        )
        resolve = getattr(self.search_engine, "ranking_parameters", None)
        fetch = resolve().overfetch(limit, filtering=filtering) if callable(resolve) else limit
        payload = self.search_engine.search_context(
            self.knowledge_base,
            query,
            mode,
            fetch,
            source_name,
            graph=self.graph,
            principal=principal,
            principal_groups=principal_groups,
            security=getattr(self.config, "security", None),
            memory=self.memory,
            **(
                {"path_prefix": self.path_prefix, "exclude": self.exclusion}
                if self.path_prefix or self.exclusion
                else {}
            ),
            **({"live": self.live} if self.live is not None and mode == "hybrid" else {}),
        )
        failed_arms = payload.get("arm_failures") or []
        self._withheld = max(self._withheld, int(payload.get("withheld") or 0))
        if mode in {"hybrid", "vector"} and "vector" not in failed_arms:
            # Named on the step whether the query's vector came from the
            # provider or the embedding cache: the arm ranked with this model.
            vector = getattr(self.search_engine, "vector", None)
            note_model_used(getattr(getattr(vector, "embedder", None), "model", None))
        if failed_arms:
            with self._diagnostic_lock:
                self._arm_failures.extend(
                    {"query": query, "mode": mode, "arm": str(arm)} for arm in failed_arms
                )
        hits = payload.get("results", [])
        if self.annotate_okf:
            from pheasant.graph.okf_index import annotate as okf_annotate

            okf_annotate(hits, self.graph)  # each hit's nearest OKF index, one hop
        if filtering:
            from pheasant.search.criteria import apply_retrieval_criteria

            hits = apply_retrieval_criteria(
                hits,
                source_types=self.source_types,
                exclude_source_types=self.exclude_source_types,
                source_names=sorted(self.source_names) if self.source_names else None,
                exclude_sources=sorted(self.exclude_sources) if self.exclude_sources else None,
            )[:limit]
        passages = [self._passage(item, mode) for item in hits]
        self._cache[cache_key] = passages
        return self._with_attachments(query, mode, limit, passages)

    def _with_attachments(
        self, query: str, mode: str, limit: int, passages: list[Passage]
    ) -> list[Passage]:
        """The attached files' best passages for ``query``, then the search's.

        Held outside the search cache: the reader keeps its own (by content
        hash), and an attachment is the asker's own file, so it is offered
        whatever source scope the question carries.
        """
        if self.attachments is None:
            return passages
        hits = self.attachments.hits(query, limit=max(2, limit // 2))
        if not hits:
            return passages
        extra = [self._passage(item, mode) for item in hits]
        keys = {passage.key() for passage in extra}
        return extra + [passage for passage in passages if passage.key() not in keys]

    def multi_search(
        self,
        queries: list[str],
        *,
        modes: list[str] | None = None,
        limit: int = 8,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        on_fanout: Callable[[dict[str, Any]], None] | None = None,
        query_label: str = "query",
    ) -> list[Passage]:
        """Fan out over queries × modes and merge, de-duplicated.

        Ordering is deterministic: results keep their best score, ties break
        on first appearance, so the same plan over an unchanged index
        produces the same evidence in the same order.
        """
        modes = [m for m in (modes or ["hybrid"]) if m in VALID_MODES] or ["hybrid"]
        if "hybrid" in modes:
            # Hybrid already runs text, vector, and graph in parallel. A
            # configured list such as ["hybrid", "vector", "graph"] must not
            # issue those same arms a second time. Staged retrieval requests
            # standalone graph/vector first by omitting hybrid for that pass.
            modes = ["hybrid"]
        merged: dict[str, Passage] = {}
        # Every (query, mode) is an independent read, and the vector arm waits
        # on a remote embedding — running them one after another made the plan
        # cost the sum of its parts. Results are merged in the original
        # deterministic order below, so concurrency changes the latency and
        # nothing else.
        pairs = [
            (query_index, query, mode)
            for query_index, query in enumerate(queries)
            for mode in modes
        ]

        def run(pair: tuple[int, str, str]) -> tuple[list[Passage], dict[str, Any]]:
            query_index, query, mode = pair
            started = time.perf_counter()
            passages = self.search(
                query,
                mode=mode,
                limit=limit,
                source_name=source_name,
                principal=principal,
                principal_groups=principal_groups,
            )
            return passages, {
                "mode": mode,
                "phase": "search",
                "query_index": query_index,
                "query_label": (
                    f"{query_label} {query_index + 1}" if query_label == "query" else query_label
                ),
                "duration_seconds": time.perf_counter() - started,
                "passages": len(passages),
            }

        # Only the arms that actually benefit are run concurrently. Text
        # searches are SQLite reads that release the GIL and parallelize well
        # (measured 3.45s → 0.16s over four queries); vector searches are
        # numpy similarity scans that do not, and racing them made things
        # *worse* (5.10s → 8.65s). So: everything else in a pool, vector in
        # sequence. The vector embeddings are batched and overlapped with
        # those other searches; the LanceDB scans remain sequential.
        concurrent = [pair for pair in pairs if pair[2] != "vector"]
        sequential = [pair for pair in pairs if pair[2] == "vector"]
        batches: list[list[Passage]] = []
        fanout_timings: list[dict[str, Any]] = []
        # Hybrid includes its own vector arm. Include it here so multi-query
        # plans batch embedding requests instead of embedding each arm alone.
        vector_queries = list(
            dict.fromkeys(
                query
                for _index, query, mode in pairs
                if mode == "vector" or (mode == "hybrid" and len(queries) > 1)
            )
        )
        vector_searcher = getattr(self.search_engine, "vector", None)
        embed_queries = getattr(vector_searcher, "embed_queries", None)
        batch_vector_embeddings = (
            callable(embed_queries)
            and bool(vector_queries)
            and (
                len(vector_queries) > 1
                or "hybrid" in modes
                or ("vector" in modes and "hybrid" not in modes)
            )
        )

        def collect(results: list[tuple[list[Passage], dict[str, Any]]]) -> None:
            for passages, timing in results:
                batches.append(passages)
                fanout_timings.append(timing)

        def embed_batch() -> float:
            started = time.perf_counter()
            embed_queries(vector_queries)
            return time.perf_counter() - started

        # Start the embedding batch before the other submitted work so hybrid
        # arms can join its in-flight futures, while lexical and graph work
        # proceeds in parallel.
        embed_in_pool = batch_vector_embeddings
        if len(concurrent) > 1 or embed_in_pool:
            # SQLite benefits strongly from broad read fan-out.  Postgres text
            # ranking is CPU work inside the database; sending four planner
            # queries at once made each one take minutes on a two-core local
            # container and left the stream parked on its last "plan" event.
            # Two keeps network/vector overlap without turning query latency
            # into CPU contention. One extra slot lets the batched embedding
            # request overlap with text retrieval.
            search_workers = 2
            pool_workers = min(len(concurrent), search_workers) + int(embed_in_pool)
            with ThreadPoolExecutor(max_workers=max(1, pool_workers)) as pool:
                embedding_context = copy_context()
                embedding_future = (
                    pool.submit(embedding_context.run, embed_batch) if embed_in_pool else None
                )

                contextual_pairs = [(copy_context(), pair) for pair in concurrent]

                def run_in_context(item: tuple[Any, tuple[int, str, str]]):
                    context, pair = item
                    return context.run(run, pair)

                collect(list(pool.map(run_in_context, contextual_pairs)))
                if embedding_future is not None:
                    try:
                        embedding_seconds = embedding_future.result()
                        fanout_timings.append(
                            {
                                "mode": "vector",
                                "phase": "embedding",
                                "query_count": len(vector_queries),
                                "duration_seconds": embedding_seconds,
                            }
                        )
                    except Exception as exc:
                        from pheasant.request_budget import DeadlineExceeded

                        if isinstance(exc, DeadlineExceeded):
                            raise
                        fanout_timings.append(
                            {
                                "mode": "vector",
                                "phase": "embedding",
                                "query_count": len(vector_queries),
                                "failed": True,
                                "error_type": type(exc).__name__,
                            }
                        )
                        logger.warning(
                            "batched query embeddings failed; hybrid retrieval will "
                            "continue with non-vector evidence",
                            exc_info=True,
                        )
        else:
            collect([run(pair) for pair in concurrent])
        collect([run(pair) for pair in sequential])
        if on_fanout is not None:
            for timing in fanout_timings:
                try:
                    on_fanout(timing)
                except Exception:  # telemetry must never fail retrieval
                    logger.debug("fanout timing callback failed", exc_info=True)
        for batch in batches:
            for passage in batch:
                existing = merged.get(passage.key())
                if existing is None:
                    merged[passage.key()] = passage
                    continue
                # Found more than one way — that is a relevance signal, and it
                # holds whichever mode scored higher (often they tie, since the
                # modes share one corpus). Record the union of modes, keep the
                # strongest score.
                modes_seen = _merge_modes(existing.mode, passage.mode)
                winner = passage if passage.score > existing.score else existing
                winner.mode = modes_seen
                merged[passage.key()] = winner
        # Sort by score, then by key so ties are stable across runs.
        return sorted(merged.values(), key=lambda p: (-p.score, p.key()))

    def _passage(self, item: dict, mode: str) -> Passage:
        chunks = item.get("chunks") or []
        snippet = ""
        for chunk in chunks:
            text = (chunk.get("text_preview") or "").strip()
            if text:
                snippet = text
                break
        if not snippet:
            snippet = str(item.get("summary") or item.get("label") or "").strip()
        provenance = item.get("provenance") or {}
        return Passage(
            node_id=item.get("node_id"),
            chunk_id=item.get("chunk_id"),
            title=str(
                item.get("title")
                or item.get("relative_path")
                or item.get("label")
                or item.get("node_id")
                or "untitled"
            ),
            relative_path=item.get("relative_path"),
            source_id=item.get("source_id") or provenance.get("source_id"),
            type=item.get("type"),
            score=float(item.get("score") or 0.0),
            # An attachment's chunk is the whole of what is known of it until
            # it is indexed, so it is not cut to a search preview.
            snippet=snippet[: 4000 if item.get("origin") in ("attachment", "live", "web") else 900],
            mode=mode,
            heading_path=(item.get("heading_path") or provenance.get("heading_path")) or None,
            source_type=(item.get("source_type") or provenance.get("source_type")) or None,
            memory=item.get("memory") or None,
            artifact=item.get("artifact") or None,
            okf=item.get("okf") or None,
            raw=item,
        )

    # ----------------------------------------------------------------- graph

    def neighbors(
        self,
        node_id: str,
        depth: int = 1,
        edge_types: list[str] | None = None,
        max_nodes: int | None = None,
    ) -> list[dict]:
        """Breadth-first neighbours of a node (same shape as the MCP tool)."""
        if self.graph is None:
            return []
        return _graph_neighbors(self.graph, node_id, depth, edge_types, max_nodes).get(
            "neighbors", []
        )

    def slice(self, node_id: str, depth: int = 1, limit: int = 40) -> dict:
        """Connected sub-graph around a node."""
        if self.graph is None:
            return {"node_id": node_id, "depth": depth, "nodes": [], "links": []}
        return _graph_slice(self.graph, node_id, depth, None, limit)

    @_timed_request_stage("graph_expansion")
    def expand(
        self, passages: list[Passage], *, depth: int = 1, per_node: int = 4
    ) -> list[Passage]:
        """Follow the graph out of each passage into related documents.

        This is the capability a purely lexical RAG loop does not have: a
        question whose answer lives in a document that shares no vocabulary
        with the query is still reachable through a shared concept or an
        import/call edge. Returned passages carry ``mode="graph-expand"`` so
        a caller can tell derived evidence from direct hits.

        Best-effort, like :meth:`facts`: expansion adds evidence, so a graph
        that cannot answer leaves the direct hits to stand alone rather than
        failing the answer they were retrieved for.
        """
        from pheasant.graph.query_service import GraphQueryError

        if self.graph is None:
            return []
        try:
            return self._expand(passages, depth=depth, per_node=per_node)
        except GraphQueryError as exc:
            logger.warning("graph expansion unavailable; answering without it: %s", exc)
            return []

    def _expand(self, passages: list[Passage], *, depth: int, per_node: int) -> list[Passage]:
        seen = {p.node_id for p in passages if p.node_id}
        found: list[Passage] = []
        # A walk from a chunk or a section node reaches no document by any
        # edge: their out-edges are order and section membership
        # (`graph/provenance.py`), which stay inside their own document, and
        # before those existed a chunk had none at all. Walking them would
        # spend EXPAND_MAX_NODES reads to keep nothing, so they are not roots.
        # Read off the node id the walk would start from, never the passage's
        # `type`: a text hit is typed `chunk` and rooted at its document.
        passages = [p for p in passages if not str(p.node_id or "").startswith(_NOT_EXPANDED)]
        remote_many = getattr(self.graph, "remote_neighbors_many", None)
        expanded: dict[str, list[dict]] = {}
        if callable(remote_many):
            node_ids = list(dict.fromkeys(p.node_id for p in passages if p.node_id))
            if node_ids:
                responses = remote_many(
                    node_ids=node_ids,
                    depth=depth,
                    max_nodes=EXPAND_MAX_NODES,
                    timeout_seconds=EXPAND_TIMEOUT_SECONDS,
                    retries=0,
                )
                expanded = {
                    node_id: response.get("neighbors", [])
                    for node_id, response in zip(node_ids, responses, strict=True)
                }
        for passage in passages:
            if not passage.node_id:
                continue
            added = 0
            entries = (
                expanded[passage.node_id]
                if callable(remote_many)
                else self.neighbors(passage.node_id, depth, max_nodes=EXPAND_MAX_NODES)
            )
            for entry in entries:
                node = entry.get("node") or {}
                node_id = str(entry.get("node_id") or "")
                if not node_id or node_id in seen:
                    continue
                # Only documents carry answerable prose; concept/chunk nodes
                # are navigation, not evidence.
                if node.get("type") not in ARTIFACT_TYPES:
                    continue
                source_id = str(node.get("source_id") or "") or None
                if not self._artifact_allowed(
                    node_id,
                    source_id=source_id,
                    artifact_type=str(node.get("type") or "") or None,
                    relative_path=str(node.get("relative_path") or "") or None,
                ):
                    continue
                seen.add(node_id)
                found.append(
                    Passage(
                        node_id=node_id,
                        chunk_id=None,
                        title=str(node.get("label") or node_id),
                        relative_path=node.get("relative_path"),
                        source_id=node.get("source_id"),
                        type=node.get("type"),
                        # Derived evidence ranks below any direct hit.
                        score=max(0.0, passage.score * 0.4),
                        snippet=str(node.get("summary") or "")[:600],
                        mode="graph-expand",
                        raw=node,
                    )
                )
                added += 1
                if added >= per_node:
                    break
        return found

    def figures(self, citations: list[dict], limit: int = 8) -> list[dict]:
        """Images the cited documents show, numbered against ``citations``.

        Best-effort: a graph that cannot answer degrades the answer to one
        without figures, never to an error.
        """
        from pheasant.assistant.answering import number_figures
        from pheasant.graph.figures import collect_figures, with_full_captions

        node_ids: list[str] = []
        for citation in citations:
            node_id = citation.get("node_id")
            if node_id and node_id not in node_ids:
                node_ids.append(str(node_id))
        try:
            found = with_full_captions(self.state, collect_figures(self.graph, node_ids, limit))
        except Exception:  # pragma: no cover - figures are never load-bearing
            logger.debug("could not collect figures", exc_info=True)
            return []
        return number_figures(found, citations)

    @_timed_request_stage("graph_facts")
    def facts(self, node_ids: list[str], limit: int = 12) -> list[dict]:
        """Best-effort one-hop triples; a stalled graph must not stall answers."""
        from pheasant.assistant.chat import collect_facts
        from pheasant.graph.query_service import GraphQueryError

        try:
            return collect_facts(self.graph, node_ids, limit)
        except GraphQueryError as exc:
            logger.warning("graph facts unavailable; continuing without them: %s", exc)
            return []

    # --------------------------------------------------------------- content

    def content(self, node_id: str, max_chars: int = 6000) -> str | None:
        """Full indexed text for a node, when a preview is not enough."""
        if self.state is None:
            return None
        owner = self.state.rows("SELECT artifact_id FROM chunks WHERE id=? LIMIT 1", (node_id,))
        artifact_id = str(owner[0]["artifact_id"]) if owner else node_id
        artifacts = self.state.rows(
            "SELECT source_id, type, relative_path FROM artifacts WHERE id=? LIMIT 1",
            (artifact_id,),
        )
        if not artifacts or not self._artifact_allowed(
            artifact_id,
            source_id=str(artifacts[0]["source_id"] or ""),
            artifact_type=str(artifacts[0]["type"] or ""),
            relative_path=str(artifacts[0]["relative_path"] or ""),
        ):
            return None
        rows = self.state.rows("SELECT text FROM chunks WHERE id=? LIMIT 1", (node_id,))
        if rows:
            return str(rows[0]["text"])[:max_chars]
        rows = self.state.rows(
            "SELECT GROUP_CONCAT(text, '\n\n') AS content FROM "
            "(SELECT text FROM chunks WHERE artifact_id=? ORDER BY chunk_index)",
            (node_id,),
        )
        content = rows[0]["content"] if rows else None
        return str(content)[:max_chars] if content else None

    @_timed_request_stage("evidence_metadata")
    def metadata(self, node_ids: list[str]) -> dict[str, dict[str, Any]]:
        """What the index knows *about* these files, without reading them.

        The cheap half of :meth:`documents` — three indexed queries and no
        chunk text — because it is wanted at a different moment. The grader is
        deciding whether to search *again*, and the shape of what came back is
        most of that decision: eight markdown notes under ``docs/`` in answer
        to "how do I call this" is a miss even when every snippet reads
        plausibly, and no amount of snippet text says so. Feeding path, type,
        language, size and the symbols each file defines into the grade step
        turns that into something it can see and name in ``next_query``.
        """
        if self.state is None or not node_ids:
            return {}
        wanted = list(dict.fromkeys(node_id for node_id in node_ids if node_id))
        if not wanted:
            return {}
        cache_key = tuple(wanted)
        cached = self._metadata_cache.get(cache_key)
        if cached is not None:
            return {
                node_id: dict(value)
                for node_id, value in cached.items()
                if self._artifact_allowed(
                    node_id,
                    source_id=str(value.get("source_id") or ""),
                    artifact_type=str(value.get("type") or ""),
                    relative_path=str(value.get("relative_path") or ""),
                )
            }
        placeholders = ",".join("?" * len(wanted))
        params = tuple(wanted)
        out: dict[str, dict[str, Any]] = {}
        try:
            for row in self.state.rows(
                "SELECT id, relative_path, source_id, type, size_bytes, git_branch "
                f"FROM artifacts WHERE id IN ({placeholders})",
                params,
            ):
                artifact_id = str(row["id"])
                if not self._artifact_allowed(
                    artifact_id,
                    source_id=str(row["source_id"] or ""),
                    artifact_type=str(row["type"] or ""),
                    relative_path=str(row["relative_path"] or ""),
                ):
                    continue
                out[artifact_id] = {
                    "relative_path": row["relative_path"],
                    "source_id": row["source_id"],
                    "type": row["type"],
                    "size_bytes": row["size_bytes"],
                    "git_branch": row["git_branch"],
                    "symbols": [],
                    "language": None,
                    "chunk_count": 0,
                    "lines": None,
                }
            for row in self.state.rows(
                "SELECT artifact_id, COUNT(*) AS n, MAX(end_line) AS last_line FROM chunks "
                f"WHERE artifact_id IN ({placeholders}) GROUP BY artifact_id",
                params,
            ):
                entry = out.get(str(row["artifact_id"]))
                if entry is not None:
                    entry["chunk_count"] = int(row["n"])
                    entry["lines"] = int(row["last_line"]) if row["last_line"] else None
            for row in self.state.rows(
                "SELECT artifact_id, name, language FROM symbols "
                f"WHERE artifact_id IN ({placeholders}) ORDER BY artifact_id, start_line",
                params,
            ):
                entry = out.get(str(row["artifact_id"]))
                if entry is None:
                    continue
                if row["language"] and not entry["language"]:
                    entry["language"] = str(row["language"])
                if row["name"] and len(entry["symbols"]) < 8:
                    entry["symbols"].append(str(row["name"]))
        except Exception:  # pragma: no cover - context is a bonus, never a blocker
            return out
        self._metadata_cache[cache_key] = {node_id: dict(value) for node_id, value in out.items()}
        return out

    def document_names(self, limit: int = 300) -> list[str]:
        """The file names in this answer's scope, or ``[]`` past ``limit``.

        For a planner that must name each component exactly: a component's own
        page is usually named after it (``api_management_api_policy``), and a
        planner that does not know the page exists searches its description
        instead and misses it. Past ``limit`` documents a scope is a corpus
        rather than a vocabulary, so nothing is returned. Each name passes the
        scope and ACL rule evidence passes (``_artifact_allowed``), and the
        scan stops at the first name over the limit.
        """
        return list(self.document_index(limit))

    def document_index(self, limit: int = 300) -> dict[str, str]:
        """``{file name: artifact id}`` for :meth:`document_names`, same rules.

        The first document of each name wins, in path order. Also how the
        compose review finds a component's own reference page that the
        answer's window did not include.
        """
        if self.state is None:
            return {}
        index: dict[str, str] = {}
        try:
            rows = self.state.rows(
                "SELECT id, relative_path, source_id, type FROM artifacts ORDER BY relative_path"
            )
            for row in rows:
                path = str(row["relative_path"] or "")
                if not path or not self._artifact_allowed(
                    str(row["id"]),
                    source_id=str(row["source_id"] or ""),
                    artifact_type=str(row["type"] or ""),
                    relative_path=path,
                ):
                    continue
                stem = path.replace("\\", "/").rsplit("/", 1)[-1].split(".", 1)[0]
                if stem and stem not in index:
                    index[stem] = str(row["id"])
                    if len(index) > limit:
                        return {}
        except Exception:  # an aid, never a blocker
            return {}
        return index

    @_timed_request_stage("evidence_hydration")
    def documents(
        self,
        node_ids: list[str],
        *,
        anchors: dict[str, list[str]] | None = None,
        max_chars: int = 6000,
        code_max_chars: int = 24_000,
        large_file_bytes: int = LARGE_FILE_BYTES,
        budget_chars: int = 60_000,
        allowances: dict[str, int] | None = None,
        question: str | None = None,
    ) -> dict[str, Document]:
        """Reassemble whole files from their chunks, with metadata attached.

        Search retrieves *chunks* — that is what scoring works over — but a
        question like "what does this repository do" or "how do I use this
        tool" is answered by the **file**, not by one 500-character window
        into it. This walks back up: the chunks of each cited artifact are
        re-joined in ``chunk_index`` order, each labelled with the line span
        and heading path recorded at index time, and wrapped in the file's
        own metadata (path, type, language, size, the symbols it defines).

        Three batched queries regardless of how many documents are asked
        for — a per-node loop over ``content()`` was 2 queries *each*.

        How much of each file comes back is decided by **what the file is**,
        from ``artifacts.size_bytes`` — the original on-disk size — rather
        than by how long the reassembled text happens to run:

        * **Code and config** (``_is_code``) is never treated as large. A
          Python module with its imports cut off, or half a YAML file, is not
          a smaller answer but a wrong one, and it is exactly what makes a
          model invent the symbol it could not see. These are capped only by
          ``code_max_chars``, which is a guard against a vendored bundle, not
          a policy for anything a person wrote.
        * **Prose over ``large_file_bytes``** is excerpted to the matched
          neighbourhood: the chunks search hit, their immediate neighbours,
          and chunk 0 for orientation. Spending the rest of the budget on
          unrelated chunks of a 400 KB document dilutes the evidence instead
          of adding to it.
        * **Everything else** is assembled whole up to ``max_chars``, and if
          it still does not fit, claimed head → matched chunks → outward.

        Omitted stretches are marked inline, so the model can see it is
        reading an excerpt and say so rather than assume it saw the file.

        ``budget_chars`` caps the whole batch; documents are funded in the
        order given, which callers should keep as citation order so the
        best-scoring hit is never the one that gets starved.

        ``allowances`` replaces ``max_chars`` per document (prose only; code
        keeps ``code_max_chars``): how a caller says a document it cited many
        times should be read further than one it cited once.

        ``question`` lets a document that will be **excerpted** be searched
        for the question inside itself (``document_assembly.question_anchors``):
        up to ``QUESTION_ANCHORS`` of its own chunks join the excerpt beside
        the cited ones. Search cites one chunk per file, chosen by how the
        whole corpus scores the question, and on a page whose every chunk
        matches the question's common words that is often not the chunk that
        answers it — the excerpt then read the wrong part and the answer said
        the page did not cover the subject. One statement per excerpted
        document, counts only; a file read whole is unaffected.
        """
        if self.state is None or not node_ids:
            return {}
        wanted = list(dict.fromkeys(node_id for node_id in node_ids if node_id))
        if not wanted:
            return {}

        cache_key = (
            tuple(wanted),
            tuple((key, tuple(value)) for key, value in sorted((anchors or {}).items())),
            max_chars,
            code_max_chars,
            large_file_bytes,
            budget_chars,
            tuple(sorted((allowances or {}).items())),
            question or "",
        )
        cached_documents = self._document_cache.get(cache_key)
        if cached_documents is not None:
            return {
                node_id: document
                for node_id, document in cached_documents.items()
                if self._artifact_allowed(
                    node_id,
                    source_id=document.source_id,
                    artifact_type=document.type,
                    relative_path=document.relative_path,
                )
            }

        placeholders = ",".join("?" * len(wanted))
        params = tuple(wanted)
        meta = {
            str(row["id"]): row
            for row in self.state.rows(
                "SELECT id, relative_path, source_id, type, size_bytes, git_branch "
                f"FROM artifacts WHERE id IN ({placeholders})",
                params,
            )
        }
        meta = {
            artifact_id: row
            for artifact_id, row in meta.items()
            if self._artifact_allowed(
                artifact_id,
                source_id=str(row["source_id"] or ""),
                artifact_type=str(row["type"] or ""),
                relative_path=str(row["relative_path"] or ""),
            )
        }
        if not meta:
            return {}
        allowed_ids = list(meta)
        placeholders = ",".join("?" * len(allowed_ids))
        params = tuple(allowed_ids)
        descriptors: dict[str, list[Any]] = {}
        for row in self.state.rows(
            "SELECT artifact_id, id, chunk_index, heading_path, start_line, end_line, "
            "LENGTH(text) AS text_length "
            f"FROM chunks WHERE artifact_id IN ({placeholders}) ORDER BY artifact_id, chunk_index",
            params,
        ):
            descriptors.setdefault(str(row["artifact_id"]), []).append(row)
        symbols: dict[str, list[str]] = {}
        languages: dict[str, str] = {}
        for row in self.state.rows(
            "SELECT artifact_id, name, symbol_type, language "
            f"FROM symbols WHERE artifact_id IN ({placeholders}) ORDER BY artifact_id, start_line",
            params,
        ):
            artifact_id = str(row["artifact_id"])
            name = str(row["name"] or "").strip()
            if name and len(symbols.setdefault(artifact_id, [])) < 12:
                symbols[artifact_id].append(name)
            if row["language"] and artifact_id not in languages:
                languages[artifact_id] = str(row["language"])

        out: dict[str, Document] = {}
        spent = 0
        planned_spent = 0
        plans: dict[str, tuple[list[Any], list[int], int, bool, bool]] = {}
        selected_chunk_ids: list[str] = []
        text_limits: dict[str, int] = {}
        terms = question_terms(question, QUERY_STOPWORDS) if question else []
        question_chunks: dict[str, int] = {}
        for node_id in wanted:
            rows = descriptors.get(node_id)
            if not rows or planned_spent >= budget_chars:
                continue
            row = meta.get(node_id)
            relative_path = str(row["relative_path"]) if row and row["relative_path"] else None
            language = languages.get(node_id)
            size_bytes = int(row["size_bytes"]) if row and row["size_bytes"] else 0
            if _is_code(relative_path, language):
                allowance, focused = min(code_max_chars, budget_chars - planned_spent), False
            elif size_bytes > large_file_bytes:
                own = (allowances or {}).get(node_id, max_chars)
                allowance, focused = min(own, budget_chars - planned_spent), True
            else:
                own = (allowances or {}).get(node_id, max_chars)
                allowance, focused = min(own, budget_chars - planned_spent), False

            anchor_ids = set(anchors.get(node_id, []) if anchors else [])
            selected, truncated, all_fit = _descriptor_selection(
                rows, anchor_ids, allowance, focused=focused
            )
            if truncated and terms and not _is_code(relative_path, language):
                found = self._question_positions(node_id, rows, anchor_ids, terms)
                if found:
                    question_chunks[node_id] = len(found)
                    # A passage the question found is read like one search
                    # cited: the allowance grows by what it costs, inside the
                    # batch budget. Without that it competed for room the head
                    # and the cited chunk had already spent, and on production
                    # the HubSpot section was found and then not read.
                    cost = sum(
                        len(_chunk_label(rows[i])) + int(rows[i]["text_length"] or 0) + 2
                        for i in found
                    )
                    allowance = min(allowance + cost, max(allowance, budget_chars - planned_spent))
                    selected, truncated, all_fit = _descriptor_selection(
                        rows, anchor_ids, allowance, focused=focused, question_positions=found
                    )
            plans[node_id] = (rows, selected, allowance, truncated, all_fit)
            for index in selected:
                descriptor = rows[index]
                chunk_id = str(descriptor["id"])
                text_limit = int(descriptor["text_length"] or 0)
                if (
                    truncated
                    and len(selected) == 1
                    and len(_chunk_label(descriptor)) + text_limit > allowance
                ):
                    # Preserve the old single-chunk prefix while asking SQL
                    # to return only the prefix Python will retain (+1 lets
                    # _reassemble_selected apply the exact old slice).
                    text_limit = max(0, allowance - len(_chunk_label(descriptor)) + 1)
                selected_chunk_ids.append(chunk_id)
                text_limits[chunk_id] = text_limit
            planned_spent += _selected_output_length(
                rows,
                selected,
                text_limits,
                allowance,
                truncated=truncated,
                all_fit=all_fit,
            )

        # Only selected chunk bodies cross the database boundary. The ID list
        # is chunked to stay below PostgreSQL's bind-parameter ceiling.
        chunk_text: dict[str, str] = {}
        for offset in range(0, len(selected_chunk_ids), 300):
            batch = selected_chunk_ids[offset : offset + 300]
            marks = ",".join("?" * len(batch))
            limit_case = "CASE id " + " ".join("WHEN ? THEN ?" for _ in batch) + " END"
            limit_params = tuple(
                value for chunk_id in batch for value in (chunk_id, text_limits[chunk_id])
            )
            for row in self.state.rows(
                "SELECT id, SUBSTR(text, 1, "
                f"{limit_case}) AS text FROM chunks WHERE id IN ({marks})",
                (*limit_params, *batch),
            ):
                chunk_text[str(row["id"])] = str(row["text"] or "")

        for node_id in wanted:
            plan = plans.get(node_id)
            if plan is None:
                continue
            rows, selected, allowance, truncated, all_fit = plan
            text, included, truncated = _reassemble_selected(
                rows,
                selected,
                chunk_text,
                allowance,
                truncated=truncated,
                all_fit=all_fit,
            )
            if not text:
                continue
            spent += len(text)
            row = meta[node_id]
            relative_path = str(row["relative_path"]) if row["relative_path"] else None
            size_bytes = int(row["size_bytes"] or 0)
            starts = [r["start_line"] for r in rows if r["start_line"] is not None]
            ends = [r["end_line"] for r in rows if r["end_line"] is not None]
            out[node_id] = Document(
                node_id=node_id,
                relative_path=relative_path,
                source_id=str(row["source_id"]) if row["source_id"] else None,
                type=str(row["type"]) if row["type"] else None,
                language=languages.get(node_id),
                size_bytes=size_bytes or None,
                git_branch=str(row["git_branch"]) if row["git_branch"] else None,
                chunk_count=len(rows),
                included_chunks=included,
                line_span=(int(min(starts)), int(max(ends))) if starts and ends else None,
                symbols=symbols.get(node_id, []),
                text=text,
                truncated=truncated,
                question_chunks=question_chunks.get(node_id, 0),
            )
        self._document_cache[cache_key] = dict(out)
        return out

    def _question_positions(
        self, node_id: str, rows: list[Any], anchor_ids: set[str], terms: list[str]
    ) -> list[int]:
        """Chunk positions of one file that best match the question's terms.

        Term frequencies are counted in SQL over the file's chunks, so no
        chunk text crosses the database boundary; newlines are folded to
        spaces first, because extracted pages break a phrase across lines.
        Best-effort: a failure adds nothing and the excerpt is what it was.
        """
        columns = ", ".join(
            f"(LENGTH(body) - LENGTH(REPLACE(body, ?, ''))) / ? AS t{index}"
            for index in range(len(terms))
        )
        params: list[Any] = []
        for term in terms:
            params.extend((term, len(term)))
        params.append(node_id)
        try:
            found = {
                str(row["id"]): [int(row[f"t{index}"] or 0) for index in range(len(terms))]
                for row in self.state.rows(
                    f"SELECT id, {columns} FROM ("
                    "SELECT id, REPLACE(LOWER(text), CHR(10), ' ') AS body "
                    "FROM chunks WHERE artifact_id = ?) AS chunk_bodies",
                    tuple(params),
                )
            }
        except Exception:  # an aid, never a blocker
            logger.debug("could not rank an excerpted document's chunks", exc_info=True)
            return []
        counts = [found.get(str(row["id"]), [0] * len(terms)) for row in rows]
        lengths = [int(row["text_length"] or 0) for row in rows]
        exclude = {i for i, row in enumerate(rows) if str(row["id"]) in anchor_ids}
        return question_anchors(counts, lengths, exclude)

    # ---------------------------------------------------------- capabilities

    def modes(self) -> list[str]:
        """The search modes this knowledge base can run, without counting anything."""
        modes = ["hybrid", "text"]
        if self.graph is not None:
            modes.append("graph")
        if getattr(self.search_engine, "vector", None) is not None:
            modes.append("vector")
        return modes

    def capabilities(self) -> RetrievalCapabilities:
        """What this knowledge base can answer with; per question, so no scans (corpus_shape)."""
        modes = self.modes()
        vector_enabled = "vector" in modes
        vector_count = 0
        if vector_enabled:
            try:
                vector_count = corpus_shape.vector_count(self.search_engine.vector.store)
            except Exception:  # a missing/corrupt store must not break planning
                vector_count = 0

        sources: list[str] = []
        chunk_count = artifact_count = 0
        if self.state is not None:
            try:
                sources = [
                    str(row["source_id"])
                    for row in self.state.rows(
                        "SELECT DISTINCT source_id FROM artifacts ORDER BY source_id"
                    )
                ]
                chunk_count = int(self.state.rows("SELECT COUNT(*) AS n FROM chunks")[0]["n"])
                artifact_count = int(self.state.rows("SELECT COUNT(*) AS n FROM artifacts")[0]["n"])
            except Exception:
                pass

        node_counts: dict[str, int] = {}
        if self.graph is not None:
            node_counts = dict(
                corpus_shape.counted(self.graph, "node_types", self.graph.type_counts)
            )

        return RetrievalCapabilities(
            knowledge_base=self.knowledge_base,
            sources=sources,
            modes=modes,
            vector_enabled=vector_enabled,
            vector_count=vector_count,
            chunk_count=chunk_count,
            artifact_count=artifact_count,
            node_counts=node_counts,
            structure=self.structure(artifact_count, chunk_count, node_counts),
        )

    def structure(
        self,
        artifact_count: int = 0,
        chunk_count: int = 0,
        node_counts: dict[str, int] | None = None,
    ) -> RetrievalStructure:
        """The corpus's own shape and vocabulary, for grounding a plan.

        Cached process-wide against ``(artifacts, chunks)`` — the same
        signature trick the vector store uses. The aggregates are cheap per
        row but the concept roll-up touches every ``artifact_terms`` row of
        its type, and re-deriving that on every question would put a fixed
        cost on the plan step for a fact that only changes when a sync does.
        """
        if self.state is None:
            return RetrievalStructure(node_types=dict(node_counts or {}))
        signature = (self.knowledge_base, artifact_count, chunk_count)
        cached = _STRUCTURE_CACHE.get(signature)
        if cached is not None:
            cached.node_types = dict(node_counts or {})
            return cached

        def aggregate(sql: str, params: tuple = ()) -> list[tuple[str, int]]:
            try:
                return [
                    (str(row[0]), int(row[1]))
                    for row in self.state.rows(sql, params)
                    if row[0] not in (None, "")
                ]
            except Exception:  # a structural nicety must never fail a question
                return []

        configured_types = {}
        for source in getattr(self.config, "sources", None) or []:
            source_type = getattr(source, "type", None)
            configured_types[str(getattr(source, "name", ""))] = str(
                getattr(source_type, "value", source_type) or ""
            )
        sources = [
            {"name": name, "type": configured_types.get(name) or "source", "artifacts": count}
            for name, count in aggregate(
                "SELECT source_id, COUNT(*) FROM artifacts GROUP BY source_id ORDER BY 2 DESC"
            )
        ]
        structure = RetrievalStructure(
            sources=sources,
            content_types=aggregate(
                "SELECT type, COUNT(*) FROM artifacts GROUP BY type ORDER BY 2 DESC LIMIT 10"
            ),
            languages=aggregate(
                "SELECT language, COUNT(*) FROM symbols WHERE language IS NOT NULL "
                "GROUP BY language ORDER BY 2 DESC LIMIT 6"
            ),
            top_directories=aggregate(_top_directories_sql(self.state)),
            node_types=dict(node_counts or {}),
            # The terms this corpus actually uses, by document frequency,
            # read off the FTS index's own vocabulary table. Previously this
            # came from `artifact_terms` concept rows; those were retired
            # (graph.enrichment._add_concept) and this is the same question
            # answered from the index SQLite already maintains; held (corpus_shape).
            concepts=[
                term
                for term, _ in corpus_shape.vocabulary(self.state, corpus_shape.PLAN_VOCABULARY)
            ],
            symbols=[
                label
                for label, _ in aggregate(
                    "SELECT name, COUNT(DISTINCT artifact_id) AS n FROM symbols "
                    "WHERE name IS NOT NULL AND symbol_type IN ('class', 'function', 'method') "
                    "GROUP BY name ORDER BY n DESC, name LIMIT 20"
                )
            ],
        )
        _STRUCTURE_CACHE.clear()  # one knowledge base per process; keep it bounded
        _STRUCTURE_CACHE[signature] = structure
        return structure


def _merge_modes(*modes: str) -> str:
    """Union of retrieval modes, de-duplicated and canonically ordered.

    Sorted rather than discovery-ordered on purpose: this string is a label
    ("retrieved by hybrid+vector"), and two passages found by the same pair
    of modes must read the same way regardless of which query hit first.
    """
    seen = {mode for group in modes for mode in str(group).split("+") if mode}
    return "+".join(sorted(seen))
