"""HTTP entry points for the checkpointed GTM company research workflow."""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response

from pheasant_gtm import catalog_service as gtm_catalog
from pheasant_gtm import collection_service as gtm_collections
from pheasant_gtm import research_inputs
from pheasant_gtm import run_service as gtm
from pheasant_gtm import telemetry as gtm_telemetry
from pheasant_gtm.catalog import (
    Enrichment,
    ExcerptLimit,
    PageLimit,
    ProductPageLimit,
    Request,
    ReviewRequest,
    RunControl,
    Term,
)
from pheasant_gtm.collection_service import CollectionRequest
from pheasant_gtm.naics import catalog as naics_reference
from pheasant_gtm.tech_taxonomy import taxonomy
from pheasant_gtm.technology_selection import listing as technology_listing


def _attachment(packet: dict) -> Response:
    return Response(
        json.dumps(packet, ensure_ascii=True),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": 'attachment; filename="gtm-evidence.json"',
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


def register_gtm_routes(app: FastAPI, *, services: Any) -> None:
    def call(operation, *args, **kwargs):
        return gtm.operation(services, None, operation, *args, **kwargs)

    @app.get("/gtm/naics")
    def naics_codes() -> dict:
        return naics_reference()

    @app.get("/gtm/playbooks")
    def playbooks() -> dict:
        return research_inputs.listing()

    @app.get("/gtm/technology-taxonomy")
    def technology_taxonomy(format: Literal["json", "skos"] = "json") -> Response:
        return JSONResponse(
            taxonomy(skos=format == "skos"),
            media_type="application/ld+json" if format == "skos" else "application/json",
        )

    @app.get("/gtm/technologies")
    def technologies(
        family: str | None = None,
        tier: Literal["core", "extended"] | None = None,
        kind: Literal["product", "practice"] | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        try:
            return technology_listing(
                family=family, tier=tier, kind=kind, query=query, limit=limit, offset=offset
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/gtm/collections")
    def register_collection(request: CollectionRequest) -> dict:
        return gtm_collections.register(services, request)

    @app.get("/gtm/collections/{source_name}")
    def describe_collection(source_name: str) -> dict:
        return gtm_collections.describe(services, source_name)

    @app.post("/gtm/collections/{source_name}/sync")
    def refresh_collection(source_name: str) -> dict:
        return gtm_collections.refresh(services, source_name)

    @app.get("/gtm/collections/{source_name}/evidence")
    def collection_evidence(source_name: str) -> Response:
        return _attachment(gtm_collections.evidence(services, source_name))

    @app.post("/gtm/catalogs/{source_name}/query")
    def query_catalog(source_name: str, criteria: gtm_catalog.CatalogQuery) -> dict:
        return gtm_catalog.query(services, source_name, criteria)

    @app.get(
        "/gtm/catalogs/{source_name}/activity",
        description="Whether the catalog's research is running and how far along it is.",
    )
    def catalog_activity(source_name: str) -> dict:
        """Whether the catalog's research is running and how far along it is."""
        return gtm_catalog.activity(services, source_name)

    @app.post(
        "/gtm/catalogs/{source_name}/stop",
        description="Stop the catalog's research; a later refresh resumes it.",
    )
    def stop_catalog_research(source_name: str) -> dict:
        """Stop the catalog's research; a later refresh resumes it."""
        return gtm_catalog.stop(services, source_name)

    @app.get("/gtm/catalogs/{source_name}/companies/{company_id}")
    def catalog_company(source_name: str, company_id: str, field: str | None = None) -> dict:
        return gtm_catalog.company(services, source_name, company_id, field=field)

    @app.delete("/gtm/catalogs/{source_name}/companies/{company_id}")
    def remove_company(source_name: str, company_id: str) -> dict:
        return gtm_catalog.remove(services, source_name, company_id)

    @app.get("/gtm/catalogs/{source_name}/companies/{company_id}/evidence")
    def catalog_evidence(
        source_name: str, company_id: str, field: str | None = None, revision: str | None = None
    ) -> Response:
        return _attachment(
            gtm_catalog.evidence(services, source_name, company_id, field=field, revision=revision)
        )

    @app.get("/gtm/catalogs/{source_name}/companies/{company_id}/research-documents")
    def catalog_research_documents(source_name: str, company_id: str) -> Response:
        return JSONResponse(
            gtm_catalog.research_documents(services, source_name, company_id),
            headers={"Cache-Control": "no-store"},
        )

    @app.put(
        "/gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}",
        description="Set an operator's value for one field; it is published as ``manual``.",
    )
    def override_field(
        source_name: str, company_id: str, field: str, override: gtm_catalog.FieldOverride
    ) -> dict:
        """Set an operator's value for one field; it is published as ``manual``."""
        return gtm_catalog.set_field_overrides(
            services, source_name, company_id, {field: override.model_dump(exclude_none=True)}
        )

    @app.get(
        "/gtm/catalogs/{source_name}/companies/{company_id}/fields",
        description="The fields a value can be set for, published or not, and those set.",
    )
    def manual_fields(source_name: str, company_id: str) -> dict:
        """The fields a value can be set for, published or not, and those set."""
        return gtm_catalog.manual_fields(services, source_name, company_id)

    @app.post(
        "/gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}/revert",
        description="Publish an operator's value again over the research that replaced it.",
    )
    def revert_field_override(
        source_name: str,
        company_id: str,
        field: str,
        keep: Literal["until_confident", "always"] | None = None,
    ) -> dict:
        """Publish an operator's value again over the research that replaced it."""
        return gtm_catalog.set_field_overrides(
            services,
            source_name,
            company_id,
            {field: {"revert": True, **({"keep": keep} if keep else {})}},
        )

    @app.delete(
        "/gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}",
        description="Clear an operator's value; the researched value is published again.",
    )
    def clear_field_override(source_name: str, company_id: str, field: str) -> dict:
        """Clear an operator's value; the researched value is published again."""
        return gtm_catalog.set_field_overrides(services, source_name, company_id, {field: None})

    @app.post("/gtm/catalogs/{source_name}/companies/{company_id}/sync")
    def refresh_company(
        source_name: str,
        company_id: str,
        deep: bool = False,
        product_page_limit: ProductPageLimit | None = None,
        page_limit: PageLimit | None = None,
        excerpt_limit: ExcerptLimit | None = None,
        enrichment_enabled: bool | None = None,
        enrichment_model: Term | None = None,
    ) -> dict:
        descriptions = None
        if enrichment_enabled is not None or enrichment_model is not None:
            descriptions = Enrichment(
                enabled=enrichment_enabled is not False, model=enrichment_model or "auto"
            )
        return gtm_catalog.refresh(
            services,
            source_name,
            company_id,
            deep=deep,
            product_page_limit=product_page_limit,
            page_limit=page_limit,
            excerpt_limit=excerpt_limit,
            descriptions=descriptions,
        )

    @app.get(
        "/gtm/telemetry",
        description=(
            "GTM research for an operator: runs by phase, issues by stage, pages and\n"
            "tokens, catalogs' companies by state, recent runs (Admin)."
        ),
    )
    def telemetry(window_hours: float = 168) -> dict:
        """GTM research for an operator: runs by phase, issues by stage, pages and
        tokens, catalogs' companies by state, recent runs (Admin)."""
        return gtm_telemetry.describe(services, window_hours)

    @app.post("/gtm/runs", status_code=201)
    def create(request: Request) -> dict:
        return call(gtm.start, request, config=services.config)

    @app.get("/gtm/runs/{run_id}")
    def status(run_id: str) -> dict:
        return call(gtm.status, run_id)

    @app.post("/gtm/runs/{run_id}/step")
    def step(run_id: str) -> dict:
        return call(gtm.step, run_id, config=services.config)

    @app.post("/gtm/runs/{run_id}/control")
    def control(run_id: str, update: RunControl) -> dict:
        return call(gtm.control, run_id, update)

    @app.get("/gtm/runs/{run_id}/persistence")
    def persistence(run_id: str) -> dict:
        return call(gtm.persistence, run_id)

    @app.get("/gtm/runs/{run_id}/report")
    def report(run_id: str) -> dict:
        return call(gtm.report, run_id)

    @app.get("/gtm/runs/{run_id}/evidence")
    def evidence(run_id: str) -> Response:
        return _attachment(call(gtm.report, run_id, evidence=True))

    @app.get("/gtm/runs/{run_id}/review")
    def packet(run_id: str) -> dict:
        return call(gtm.review_packet, run_id)

    @app.post("/gtm/runs/{run_id}/review")
    def review(run_id: str, request: ReviewRequest) -> dict:
        return call(gtm.apply_review, run_id, request.model_dump(mode="json")["observations"])
