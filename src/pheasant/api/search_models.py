"""The request bodies of `/search` and `/search/batch`, and their one mapping
onto the service layer's `SearchRequest`.

Split out of `api/app.py`, which sits at its size ceiling. The two bodies share
`SearchCriteria` so that a criterion added for one search is a criterion the
batch honours, and the field-by-field mapping onto the service request exists
once rather than once per route.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from pheasant.services import retrieval as retrieval_service


class SearchCriteria(BaseModel):
    """Everything a search is scoped by. `/search` adds one query to it and
    `/search/batch` many, so a criterion added here reaches both."""

    # Step 32.2 — optional caller identity; enforced only when
    # security.acl_enforced is on. The caller (router / deployment
    # perimeter) authenticates; the region enforces visibility.
    principal: str | None = None
    principal_groups: list[str] = []
    knowledge_base: str | None = None
    mode: str = "hybrid"
    max_results: int = 10
    source_name: str | None = None
    # Restrict to one part of a document's extracted taxonomy, matched against
    # the heading breadcrumb. Only meaningful for sources with taxonomy on.
    section: str | None = None
    # One file, or everything under one folder, of `source_name` — a path as
    # `GET /documents/tree` lists it. Narrows every arm, like `section`.
    path_prefix: str | None = None
    # Documents to leave out: names, paths or artifact ids, resolved within the
    # scope (`services.scope`). A name that resolves to nothing is refused.
    exclude_documents: list[str] | None = None
    # Step 33.6 — the same retrieval criteria the MCP tool has always had.
    # They lived only on the MCP surface, so the same region answered a query
    # differently depending on which protocol asked; the router, which reaches
    # this region over HTTP, could not scope a search at all.
    exclude_sources: list[str] | None = None
    # Several sources at once; one name behaves exactly like `source_name`.
    source_names: list[str] | None = None
    node_types: list[str] | None = None
    min_score: float | None = None
    # Scope by the *kind* of source (repository, gdrive, web_collection, ...) rather
    # than by name. A caller that does not already know every source in the
    # region can still say "only our wikis" or "nothing from git". Each hit
    # reports its own under `provenance.source_type`.
    source_types: list[str] | None = None
    exclude_source_types: list[str] | None = None
    # How this region's agent memory takes part: "auto" (default), "off",
    # "only", "prefer", or an object with scopes/subject/current_only/as_of.
    artifact_policy: dict | str | None = None
    # Saved artifacts (the "artifacts" source): "include" (default),
    # "exclude" or "only"; true/false read as include/exclude.
    artifacts: str | bool | None = None
    # Live sources (`docs/how-to/live-sources.md`): "include" asks them now
    # beside the index, "exclude" leaves them out, "only" asks nothing else.
    # Unset takes the region's default. A leading @<key> in the query scopes it.
    live: str | None = None
    # Ask the web beside the index: true / "on" at low effort, or "low" /
    # "medium" / "high". Needs the region's web research switch not to be off;
    # the answer's `web` block says what was searched and read.
    web: Any = None
    # Pin this search to a sealed snapshot. The region verifies it still
    # stands there and refuses with SNAPSHOT_DRIFTED if it does not — it holds
    # one version of its corpus, so the guarantee is that two runs naming one
    # snapshot cannot silently have seen different corpora.
    snapshot_id: str | None = None
    # A write token: read vectors no older than the commit that made it searchable.
    visible_after: str | None = None
    # The instant memory validity is evaluated at, echoed into the lineage
    # even where the region holds no memory — an arm that ran with memory off
    # has to be able to record that it did.
    as_of: str | None = None
    # The caller's correlation id, echoed so a result joins to the ledger row
    # and the span that produced it.
    trace_id: str | None = None
    # Walk the graph out from each hit and attach the neighbourhood under the
    # hit's `graph` key: true for the defaults, a depth (1-3), or an object
    # with depth / max_neighbors / edge_types / exclude_edge_types. Off by
    # default. `services.retrieval.parse_expansion` validates it for both
    # surfaces, so a malformed value is refused with one text. `Any` rather
    # than `bool | int | dict`: pydantic's lax bool reads "yes" as true, which
    # answered over HTTP a value MCP refused.
    expand: Any = None
    # Several knowledge bases in one retrieval, ["*"] for every one the caller
    # can see (`services.workspace_search`). HTTP only: an MCP client reaches
    # it through /mcp/workspace, whose search tools search across.
    knowledge_bases: list[str] | None = None
    # Negotiated capability enabling composed and task knowledge bases.
    composition_v1: bool = False

    def service_request(self, query: str) -> retrieval_service.SearchRequest:
        return retrieval_service.SearchRequest(
            query=query,
            knowledge_base=self.knowledge_base,
            mode=self.mode,
            max_results=self.max_results,
            source_name=self.source_name,
            section=self.section,
            path_prefix=self.path_prefix,
            exclude_documents=self.exclude_documents,
            principal=self.principal,
            principal_groups=self.principal_groups,
            memory=self.artifact_policy,
            artifacts=self.artifacts,
            live=self.live,
            web=self.web,
            exclude_sources=self.exclude_sources,
            source_names=self.source_names,
            node_types=self.node_types,
            min_score=self.min_score,
            source_types=self.source_types,
            exclude_source_types=self.exclude_source_types,
            snapshot_id=self.snapshot_id,
            visible_after=self.visible_after,
            as_of=self.as_of,
            trace_id=self.trace_id,
            expand=self.expand,
            knowledge_bases=self.knowledge_bases,
            composition_v1=self.composition_v1,
        )


class SearchRequest(SearchCriteria):
    query: str


class BatchSearchRequest(SearchCriteria):
    """Up to 25 queries under one set of criteria; see `services.retrieval.search_batch`."""

    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Up to 25 queries under one set of criteria; see `services.retrieval.search_batch`."
            )
        }
    )

    queries: list[str]
    # Each query's own payload under `searches`. Off to receive only the
    # merged, deduplicated `results`.
    per_query: bool = True
