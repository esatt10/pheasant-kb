from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator

from pheasant.extensions import take_search_filters
from pheasant.services import retrieval as retrieval_service


class SearchCriteria(BaseModel):
    principal: str | None = None
    principal_groups: list[str] = []
    knowledge_base: str | None = None
    mode: str = "hybrid"
    max_results: int = 10
    source_name: str | None = None
    section: str | None = None
    path_prefix: str | None = None
    exclude_documents: list[str] | None = None
    exclude_sources: list[str] | None = None
    source_names: list[str] | None = None
    node_types: list[str] | None = None
    min_score: float | None = None
    source_types: list[str] | None = None
    exclude_source_types: list[str] | None = None
    artifact_policy: dict | str | None = None
    artifacts: str | bool | None = None
    live: str | None = None
    web: Any = None
    snapshot_id: str | None = None
    visible_after: str | None = None
    as_of: str | None = None
    trace_id: str | None = None
    expand: Any = None
    knowledge_bases: list[str] | None = None
    composition_v1: bool = False
    include_sponsors: bool | None = None
    include_trail: bool = False
    filters: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _extension_filters(cls, data: Any) -> Any:
        return take_search_filters(data)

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
            include_sponsors=self.include_sponsors,
            include_trail=self.include_trail,
            filters=self.filters,
        )


class SearchRequest(SearchCriteria):
    query: str


class BatchSearchRequest(SearchCriteria):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Up to 25 queries under one set of criteria; see `services.retrieval.search_batch`."
            )
        }
    )

    queries: list[str]
    per_query: bool = True
