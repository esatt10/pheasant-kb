"""MCP adapters for first-class GTM sync sources and research runs."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, WithJsonSchema

from pheasant_gtm import catalog_service as gtm_catalog
from pheasant_gtm import collection_service as gtm_collections
from pheasant_gtm import research_inputs
from pheasant_gtm import run_service as gtm
from pheasant_gtm import telemetry as gtm_telemetry_service
from pheasant_gtm.catalog import (
    Acquisition,
    Enrichment,
    ExcerptLimit,
    FieldSpec,
    PageLimit,
    ProductPageLimit,
    RegistryIds,
    Request,
    ResearchPlaybook,
    RunControl,
    SellerProfile,
    TechnologySelection,
    TechnologyWatch,
)
from pheasant_gtm.collection_service import CollectionRequest
from pheasant_gtm.descriptions import TOOLS
from pheasant_gtm.tech_taxonomy import taxonomy
from pheasant_gtm.technology_selection import listing as technology_listing


class _Acquisition(Acquisition):
    registry_ids: Annotated[
        RegistryIds,
        WithJsonSchema(
            {
                "type": "object",
                "description": "Known ids, else looked up: wikidata (Q...), lei, cik, ein, "
                "companies_house.",
            }
        ),
    ] = Field(default_factory=RegistryIds)


class _ResearchRequest(Request):
    # Keeps optional operator inputs discoverable without repeating their full schemas.

    fields: Annotated[
        list[FieldSpec],
        WithJsonSchema(
            {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"key": {"type": "string"}, "definition": {"type": "string"}},
                    "required": ["key", "definition"],
                },
                "maxItems": 40,
            }
        ),
    ] = Field(default_factory=list, max_length=40)
    playbook: Annotated[
        ResearchPlaybook | None,
        WithJsonSchema({"type": ["object", "null"]}),
    ] = None
    seller_profile: Annotated[
        SellerProfile | None,
        WithJsonSchema({"type": ["object", "null"]}),
    ] = None
    watch_list: Annotated[
        list[TechnologyWatch],
        WithJsonSchema({"type": "array", "items": {"type": "object"}, "maxItems": 100}),
    ] = Field(default_factory=list, max_length=100)
    technologies: Annotated[
        TechnologySelection | None,
        WithJsonSchema(
            {
                "type": ["object", "null"],
                "description": "Narrow the catalog: tiers, kinds, families, exclude_families, "
                "include, exclude (see list_gtm_technologies).",
            }
        ),
    ] = None
    enrichment: Annotated[
        Enrichment,
        WithJsonSchema(
            {
                "type": "object",
                "description": "Describer models and limits (model, decision_model, "
                "escalation_model, max_escalations); the defaults suit most companies.",
            }
        ),
    ] = Field(default_factory=Enrichment)
    acquisition: _Acquisition = Field(default_factory=_Acquisition)


class _CollectionRequest(CollectionRequest):
    target: _ResearchRequest


def register_gtm_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["register_gtm_collection"])
    @anticipated
    def register_gtm_collection(knowledge_base: str, request: _CollectionRequest) -> dict:
        """Upsert a company. Reuse the catalog (default gtm-research) for more companies."""
        return gtm_collections.register(tools.services, request, knowledge_base)

    @mcp.tool(description=TOOLS["query_gtm_catalog"])
    @anticipated
    def query_gtm_catalog(
        knowledge_base: str, source_name: str, criteria: gtm_catalog.CatalogQuery | None = None
    ) -> dict:
        """Search and sort companies by name, domain, industry, technology or field."""
        return gtm_catalog.query(
            tools.services, source_name, criteria or gtm_catalog.CatalogQuery(), knowledge_base
        )

    @mcp.tool(description=TOOLS["list_gtm_playbooks"])
    @anticipated
    def list_gtm_playbooks(knowledge_base: str) -> dict:
        """List NAICS playbooks. Set target.industry_pack or let industry select it."""
        tools.services.knowledge_base(knowledge_base)
        return research_inputs.listing()

    @mcp.tool(description=TOOLS["get_gtm_technology_taxonomy"])
    @anticipated
    def get_gtm_technology_taxonomy(
        knowledge_base: str, format: Literal["json", "skos"] = "json"
    ) -> dict:
        """List stable category IDs, aliases and broader concepts, or export SKOS JSON-LD."""
        tools.services.knowledge_base(knowledge_base)
        return taxonomy(skos=format == "skos")

    @mcp.tool(description=TOOLS["list_gtm_technologies"])
    @anticipated
    def list_gtm_technologies(
        knowledge_base: str,
        family: str | None = None,
        tier: Literal["core", "extended"] | None = None,
        kind: Literal["product", "practice"] | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        """List family counts or page through a family. Use IDs in technologies."""
        tools.services.knowledge_base(knowledge_base)
        return technology_listing(
            family=family, tier=tier, kind=kind, query=query, limit=limit, offset=offset
        )

    @mcp.tool(description=TOOLS["get_gtm_company"])
    @anticipated
    def get_gtm_company(
        knowledge_base: str, source_name: str, company_id: str, field: str | None = None
    ) -> dict:
        """Read indexed Markdown, typed fields, classification confidence and evidence IDs."""
        return gtm_catalog.company(
            tools.services, source_name, company_id, field=field, knowledge_base=knowledge_base
        )

    @mcp.tool(description=TOOLS["get_gtm_catalog_activity"])
    @anticipated
    def get_gtm_catalog_activity(knowledge_base: str, source_name: str) -> dict:
        """Whether a catalog's research is running, its progress and each company's stage."""
        return gtm_catalog.activity(tools.services, source_name, knowledge_base)

    @mcp.tool(description=TOOLS["stop_gtm_catalog_research"])
    @anticipated
    def stop_gtm_catalog_research(knowledge_base: str, source_name: str) -> dict:
        """Stop a catalog's research; stopped companies resume on a later refresh."""
        return gtm_catalog.stop(tools.services, source_name, knowledge_base)

    @mcp.tool(description=TOOLS["remove_gtm_company"])
    @anticipated
    def remove_gtm_company(knowledge_base: str, source_name: str, company_id: str) -> dict:
        """Remove a company from its catalog and queue removal of its indexed documents."""
        return gtm_catalog.remove(tools.services, source_name, company_id, knowledge_base)

    @mcp.tool(description=TOOLS["sync_gtm_company"])
    @anticipated
    def sync_gtm_company(
        knowledge_base: str,
        source_name: str,
        company_id: str,
        deep: bool = False,
        product_page_limit: ProductPageLimit | None = None,
        enrichment: Enrichment | None = None,
        page_limit: PageLimit | None = None,
        excerpt_limit: ExcerptLimit | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> dict:
        """Refresh a company; page and excerpt limits go up to 250 (excerpts alone reuse pages).

        enrichment alone reprocesses descriptions.
        overrides: {field: value | {value, note, keep} | {revert: true} | null}; keep=always pins.
        """
        options = (product_page_limit, enrichment, page_limit, excerpt_limit)
        if overrides is not None:
            manual = gtm_catalog.set_field_overrides(
                tools.services, source_name, company_id, overrides, knowledge_base
            )
            if not deep and all(option is None for option in options):
                return manual
        return gtm_catalog.refresh(
            tools.services,
            source_name,
            company_id,
            knowledge_base,
            deep=deep,
            product_page_limit=product_page_limit,
            page_limit=page_limit,
            excerpt_limit=excerpt_limit,
            descriptions=enrichment,
        )

    @mcp.tool(description=TOOLS["describe_gtm_collection"])
    @anticipated
    def describe_gtm_collection(knowledge_base: str, source_name: str) -> dict:
        """Read progress, coverage, revisions, and each catalog company's status or failure."""
        return gtm_collections.describe(tools.services, source_name, knowledge_base)

    @mcp.tool(description=TOOLS["sync_gtm_collection"])
    @anticipated
    def sync_gtm_collection(knowledge_base: str, source_name: str) -> dict:
        """Start an incremental sync of a GTM source; for a catalog, every company due."""
        return gtm_collections.refresh(tools.services, source_name, knowledge_base)

    @mcp.tool(description=TOOLS["start_gtm_run"])
    @anticipated
    def start_gtm_run(knowledge_base: str, request: _ResearchRequest) -> dict:
        """Create a checkpoint for an individual company research run."""
        return gtm.operation(
            tools.services, knowledge_base, gtm.start, request, config=tools.services.config
        )

    @mcp.tool(description=TOOLS["step_gtm_run"])
    @anticipated
    def step_gtm_run(knowledge_base: str, run_id: str) -> dict:
        """Advance one checkpoint. Honor next_step_at (Unix seconds) when a retry is delayed."""
        return gtm.operation(
            tools.services, knowledge_base, gtm.step, run_id, config=tools.services.config
        )

    @mcp.tool(description=TOOLS["control_gtm_run"])
    @anticipated
    def control_gtm_run(knowledge_base: str, run_id: str, update: RunControl) -> dict:
        """Pause or resume a run and change its acquisition or pending URLs during collection."""
        return gtm.operation(tools.services, knowledge_base, gtm.control, run_id, update)

    @mcp.tool(description=TOOLS["inspect_gtm_persistence"])
    @anticipated
    def inspect_gtm_persistence(knowledge_base: str, run_id: str) -> dict:
        """Inspect checkpoint size, record counts, acquisition methods and model token usage."""
        return gtm.operation(tools.services, knowledge_base, gtm.persistence, run_id)

    @mcp.tool(description=TOOLS["get_gtm_run"])
    @anticipated
    def get_gtm_run(knowledge_base: str, run_id: str) -> dict:
        """Read progress for an individual research run."""
        return gtm.operation(tools.services, knowledge_base, gtm.status, run_id)

    @mcp.tool(description=TOOLS["get_gtm_report"])
    @anticipated
    def get_gtm_report(knowledge_base: str, run_id: str) -> dict:
        """Read the structured report with opaque evidence references."""
        return gtm.operation(tools.services, knowledge_base, gtm.report, run_id)

    @mcp.tool(description=TOOLS["gtm_telemetry"])
    @anticipated
    def gtm_telemetry(knowledge_base: str, window_hours: float = 168) -> dict:
        """GTM telemetry for an operator (Admin only): runs, issues, page requests, model
        calls, catalogs and ``cost`` (money only when ``cost_visible``). Same as GET
        /gtm/telemetry."""
        return gtm_telemetry_service.describe(tools.services, window_hours, knowledge_base)
