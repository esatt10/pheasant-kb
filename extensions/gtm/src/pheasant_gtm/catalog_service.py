"""Deterministic reads over indexed GTM catalog publications."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from pheasant.ingestion.content_types import MEMORY_ARTIFACT_TYPE
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, knowledge_bases
from pheasant.services.errors import InvalidRequest, SourceNotFound
from pheasant.services.inventory import ARTIFACT_SCOPE, reader
from pheasant_gtm import catalog_activity, enrichment, research_service
from pheasant_gtm import catalog_store as gtm_catalog
from pheasant_gtm import collection_service as gtm_collections
from pheasant_gtm.catalog import (
    MAX_RESEARCH_LIMIT,
    Enrichment,
    FieldSpec,
    Key,
    Model,
    Scalar,
    ordered_fields,
)
from pheasant_gtm.connector import effective_target
from pheasant_gtm.context import KEEP, override_value, research_value, settable, supersedable
from pheasant_gtm.naics import titles
from pheasant_gtm.plugin import PROVENANCE, gtm_settings
from pheasant_gtm.tech_taxonomy import canonical_category, category_products
from pheasant_gtm.technology import canonical_name

_PUBLICATIONS = (
    " FROM gtm_catalog_publications p JOIN artifacts a ON a.source_id=p.source_id "
    "AND a.relative_path=p.company_id||'/company-context.md' AND a.sha256=p.revision "
    "JOIN gtm_catalog_companies c ON (c.source_id,c.company_id)=(p.source_id,p.company_id) "
    "AND c.removed_at IS NULL "
    f"WHERE p.source_id=? AND {ARTIFACT_SCOPE}"
)
_PROFILE = "CAST(p.profile_json AS jsonb)"


class CatalogQuery(Model):
    company_id: gtm_collections.CompanyId | None = None
    search: str | None = Field(default=None, max_length=200)
    sort: Literal["company", "industry", "segment", "domain"] | None = None
    descending: bool = False
    segment: gtm_collections.Segment | None = None
    industry_code: str | None = Field(default=None, max_length=5)
    naics_code: str | None = Field(default=None, max_length=6)
    technology: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Named product, product alias, or technology category such as ERP or WMS.",
    )
    field: Key | None = None
    status: (
        Literal[
            "observed",
            "derived",
            "inferred",
            "estimated",
            "manual",
            "proposed",
            "conflict",
            "missing",
            "blocked",
            "not_applicable",
        ]
        | None
    ) = None
    value: Scalar | None = None
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def filter_needs_field(self) -> CatalogQuery:
        if self.field is None and (self.status is not None or "value" in self.model_fields_set):
            raise ValueError("status and value filters require a field key")
        if self.industry_code and (
            self.industry_code not in titles()
            or len(self.industry_code) not in {2, 5}
            or (len(self.industry_code) == 5 and "-" not in self.industry_code)
        ):
            raise ValueError("industry_code must be a 2022 NAICS sector")
        if self.naics_code and self.naics_code not in titles():
            raise ValueError("Unknown 2022 NAICS code")
        return self


def _assert_catalog(context: ServiceContext, source: str, knowledge_base: str | None) -> str:
    kb, row = gtm_collections._source(context, source, knowledge_base)
    if context.state.source_removed(source) or not gtm_settings(json.loads(row["config_json"])).get(
        "catalog"
    ):
        raise SourceNotFound(source)
    return kb


def query(
    context: ServiceContext, source: str, criteria: CatalogQuery, knowledge_base: str | None = None
) -> dict:
    require_permission("knowledge.use")
    _, source = gtm_collections._qualified_source(context, source, knowledge_base)
    kb = _assert_catalog(context, source, knowledge_base)
    sql = [
        f"SELECT p.company_id,p.revision,a.relative_path,a.last_indexed_at,a.acl,"
        f"{_PROFILE}->>'company' AS company,{_PROFILE}->>'domain' AS domain,"
        f"{_PROFILE}->>'segment' AS segment,{_PROFILE}->'classification' AS classification",
        _PUBLICATIONS,
    ]
    params = [source, MEMORY_ARTIFACT_TYPE]
    if criteria.search:
        # strpos treats SQL wildcard characters as literal text.
        sql.append(
            f"AND (strpos(lower(p.company_id), lower(?)) > 0 OR "
            f"strpos(lower(COALESCE({_PROFILE}->>'company', '')), lower(?)) > 0 OR "
            f"strpos(lower(COALESCE({_PROFILE}->>'domain', '')), lower(?)) > 0)"
        )
        params.extend((criteria.search,) * 3)
    if criteria.company_id is not None:
        sql.append("AND p.company_id=?")
        params.append(criteria.company_id)
    if criteria.segment is not None:
        sql.append(f"AND {_PROFILE}->>'segment'=?")
        params.append(criteria.segment)
    for key, code in (("sector_code", criteria.industry_code), ("code", criteria.naics_code)):
        if code is not None:
            sql.append(
                f"AND jsonb_extract_path_text({_PROFILE}, 'classification', CAST(? AS text))=?"
            )
            params.extend((key, code))
    if criteria.technology:
        category = canonical_category(criteria.technology)
        stack = f"{_PROFILE}#>'{{fields,technology_stack,value}}'"
        if category:
            names = category_products(category)
            sql.append(
                f"AND (jsonb_exists_any(jsonb_path_query_array({_PROFILE},'$.technology[*].name'),"
                f" CAST(? AS text[])) OR jsonb_exists_any({stack}, CAST(? AS text[])) OR "
                f"jsonb_exists_any({_PROFILE}#>'{{fields,web_technologies,value}}', "
                "CAST(? AS text[])))"
            )
            params.extend((names, names, names))
        else:
            name = canonical_name(criteria.technology)
            sql.append(
                f"AND ({_PROFILE}->'technology' @> CAST(? AS jsonb) OR {stack} @> CAST(? AS jsonb))"
            )
            params.extend((json.dumps([{"name": name}]), json.dumps([name])))
    if criteria.field is not None:
        field = f"jsonb_extract_path({_PROFILE},'fields',CAST(? AS text))"
        sql.append(f"AND {field} IS NOT NULL")
        params.append(criteria.field)
        if criteria.status is not None:
            sql.append(f"AND {field}->>'status'=?")
            params.extend((criteria.field, criteria.status))
        if "value" in criteria.model_fields_set:
            value = json.dumps(criteria.value)
            sql.append(
                f"AND ({field}->'value'=CAST(? AS jsonb) OR "
                f"{field}->'value' @> jsonb_build_array(CAST(? AS jsonb)))"
            )
            params.extend((criteria.field, value, criteria.field, value))
    if criteria.sort:
        sort_expression = {
            "company": f"{_PROFILE}->>'company'",
            "industry": f"{_PROFILE}#>>'{{classification,industry}}'",
            "segment": f"{_PROFILE}->>'segment'",
            "domain": f"{_PROFILE}->>'domain'",
        }[criteria.sort]
        direction = "DESC" if criteria.descending else "ASC"
        sql.append(
            f'ORDER BY lower({sort_expression}) COLLATE "C" {direction} NULLS LAST, '
            'p.company_id COLLATE "C" ASC'
        )
    else:
        sql.append('ORDER BY p.company_id COLLATE "C"')
    admit = reader(context, None, None)
    if admit is None:
        sql.append("LIMIT ? OFFSET ?")
        params.extend((criteria.limit + 1, criteria.offset))
    rows = context.state.rows(" ".join(sql), tuple(params))
    if admit is not None:
        rows = admit(rows)[criteria.offset : criteria.offset + criteria.limit + 1]
    return {
        "knowledge_base": kb,
        "source_name": source,
        "offset": criteria.offset,
        "has_more": len(rows) > criteria.limit,
        "companies": [
            {key: value for key, value in row.items() if key != "acl"}
            for row in rows[: criteria.limit]
        ],
    }


def _indexed(
    context: ServiceContext,
    source: str,
    company: str,
    knowledge_base: str | None,
    *,
    include_evidence: bool = False,
) -> tuple[str, dict]:
    kb = _assert_catalog(context, source, knowledge_base)
    columns = "p.profile_json,p.markdown,p.revision,a.acl,a.id,a.relative_path,a.last_indexed_at"
    if include_evidence:
        columns += ",p.evidence_json"
    rows = context.state.rows(
        "SELECT " + columns + _PUBLICATIONS + " AND p.company_id=?",
        (source, MEMORY_ARTIFACT_TYPE, company),
    )
    admit = reader(context, None, None)
    if admit is not None:
        rows = admit(rows)
    if not rows:
        raise SourceNotFound(f"{source}/{company}")
    return kb, rows[0]


def company(
    context: ServiceContext,
    source: str,
    company_id: str,
    *,
    field: str | None = None,
    knowledge_base: str | None = None,
) -> dict:
    require_permission("knowledge.use")
    _, source = gtm_collections._qualified_source(context, source, knowledge_base)
    kb, row = _indexed(context, source, company_id, knowledge_base)
    profile = json.loads(row["profile_json"])
    pages = _page_paths(context, source, company_id)
    if field is not None:
        if field not in profile["fields"]:
            raise InvalidRequest(f"Unknown GTM field: {field}")
        selected = profile["fields"][field]
        profile["fields"] = {field: selected}
        profile.pop("technology", None)
        profile.pop("hubspot", None)
        profile.pop("offerings", None)
        profile.pop("sales_brief", None)
        profile["evidence"] = [
            entry for entry in profile["evidence"] if entry["id"] in selected["evidence_ids"]
        ]
    return {
        **profile,
        "knowledge_base": kb,
        "source_name": source,
        "company_id": company_id,
        "revision": row["revision"],
        "publication_pending": gtm_catalog.needs_publication(
            context.state, source, company_id, indexed_revision=row["revision"]
        ),
        "artifact_id": row["id"],
        "path": row["relative_path"],
        "indexed_at": row["last_indexed_at"],
        "markdown": row["markdown"] if field is None else None,
        "evidence": [
            {
                **entry,
                "graph_node_id": PROVENANCE.node_id(row["id"], entry["id"]),
                **({"path": pages[entry["id"]]} if entry["id"] in pages else {}),
            }
            for entry in profile["evidence"]
        ],
    }


def _page_paths(context: ServiceContext, source: str, company_id: str) -> dict[str, str]:
    """Each indexed page of the company by its evidence id, so a citation opens
    the page in the taxonomy view. A page's file ends ``-<evidence id>.txt``."""

    prefix = f"{company_id}/pages/"
    rows = context.state.rows(
        "SELECT relative_path FROM artifacts WHERE source_id=? "
        "AND substr(relative_path,1,?)=? AND relative_path LIKE '%.txt'",
        (source, len(prefix), prefix),
    )
    return {
        row["relative_path"].rsplit("-", 1)[-1].removesuffix(".txt"): row["relative_path"]
        for row in rows
    }


def evidence(
    context: ServiceContext,
    source: str,
    company_id: str,
    *,
    field: str | None = None,
    revision: str | None = None,
) -> dict:
    require_permission("sources.manage")
    _, source = gtm_collections._qualified_source(context, source, None)
    _, row = _indexed(context, source, company_id, None, include_evidence=True)
    if revision is not None and revision != row["revision"]:
        raise InvalidRequest(
            "The company was reindexed. Open the evidence for the latest revision."
        )
    saved = json.loads(row["evidence_json"])
    links = saved.get("source_links", saved)
    result = {
        "source_name": source,
        "company_id": company_id,
        "revision": row["revision"],
        "source_links": links,
        **({"registry": saved["registry"]} if "registry" in saved else {}),
        **({"naics_review": saved["naics_review"]} if "naics_review" in saved else {}),
        **({"regulatory": saved["regulatory"]} if "regulatory" in saved else {}),
    }
    if field is None:
        return result
    indexed_fields = json.loads(row["profile_json"])["fields"]
    if field not in indexed_fields:
        raise InvalidRequest(f"Unknown GTM field: {field}")
    return {
        **result,
        "source_links": {
            key: links[key] for key in indexed_fields[field]["evidence_ids"] if key in links
        },
        "field": field,
        "research": saved.get("field_results", {}).get(field),
        "enrichment_traces": saved.get("enrichment_traces", {}).get(field, []),
        **(
            {"offering_traces": saved.get("offering_traces", {})}
            if field in {"products_services", "support_services", "customer_segments"}
            else {}
        ),
    }


def research_documents(context: ServiceContext, source: str, company_id: str) -> dict:
    """List the admitted documents in the last completed private research snapshot."""
    require_permission("sources.manage")
    _, source = gtm_collections._qualified_source(context, source, None)
    _, indexed = _indexed(context, source, company_id, None)
    rows = context.state.rows(
        "SELECT state_json::jsonb#>'{snapshot,profile,source_outcomes}' AS documents "
        "FROM gtm_catalog_companies WHERE source_id=? AND company_id=?",
        (source, company_id),
    )
    snapshot = rows[0] if rows else {}
    documents = [
        {key: row.get(key) for key in ("url", "title", "kind", "published")}
        for row in snapshot.get("documents") or ()
        if row["attributed"] and not row["quarantined"]
    ]
    return {
        "documents": sorted(
            documents, key=lambda row: (row["kind"], (row["title"] or "").casefold(), row["url"])
        ),
        "passage_count": (json.loads(indexed["profile_json"]).get("research") or {}).get(
            "passages"
        ),
    }


MAX_OVERRIDES = 40


class FieldOverride(Model):
    value: Scalar | list[Scalar]
    note: str | None = Field(default=None, max_length=500)
    keep: Literal["until_confident", "always"] | None = None


def _field_specs(
    context: ServiceContext, source: str, company_id: str, knowledge_base: str | None
) -> tuple[dict[str, FieldSpec], dict]:
    """The company's field definitions and its published fields. A company
    that has not published (it failed, or waits) takes its definitions from
    its settings, so a value can be entered before research finds one."""

    _assert_catalog(context, source, knowledge_base)
    try:
        _, row = _indexed(context, source, company_id, knowledge_base)
    except SourceNotFound:
        settings = gtm_catalog.settings(context.state, source, company_id)
        if settings is None:
            raise
        try:
            target = effective_target(context.state, settings, settings.get("urls") or [])
        except ValueError as error:
            raise InvalidRequest(str(error)) from error
        return {spec.key: spec for spec in ordered_fields(target)}, {}
    published = json.loads(row["profile_json"])["fields"]
    return {
        key: FieldSpec.model_validate(entry["definition"]) for key, entry in published.items()
    }, published


def manual_fields(
    context: ServiceContext, source: str, company_id: str, knowledge_base: str | None = None
) -> dict:
    """The fields an operator can set for a company, published or not, how a
    value set there meets a later refresh, and the values already stored.

    HTTP only: the panel that sets values reads it. An agent sets values
    through ``sync_gtm_company``, whose refusal names a field it cannot set."""

    require_permission("sources.manage")
    _, source = gtm_collections._qualified_source(context, source, knowledge_base)
    specs, published = _field_specs(context, source, company_id, knowledge_base)
    fields = {}
    for key, spec in specs.items():
        if not settable(spec):
            continue
        fields[key] = {
            "definition": spec.model_dump(mode="json"),
            "keep": "until_confident" if supersedable(spec) else "always",
            **({"status": published[key]["status"]} if key in published else {}),
        }
    return {
        "company_id": company_id,
        "published": bool(published),
        "fields": fields,
        "overrides": gtm_catalog.overrides(context.state, source, company_id) or {},
    }


def set_field_overrides(
    context: ServiceContext,
    source: str,
    company_id: str,
    overrides: dict[str, Any],
    knowledge_base: str | None = None,
) -> dict:
    """Set, restore or clear an operator's values for a company's fields.

    ``overrides`` maps a field key to its value, to ``{"value", "note",
    "keep"}``, to ``{"revert": true}`` to restore a value a refresh replaced,
    or to None to clear it. A manual value is published as status ``manual``,
    with what research found beside it. ``keep`` ``until_confident`` (the
    default for short facts: counts, codes, places, identifiers) lets a later
    refresh replace it with a different value research is confident of; the
    value stays stored, marked ``superseded``, and ``revert`` publishes it
    again over that research. ``always``, and every prose or list field,
    stands until cleared. A company that has not published takes values too;
    they apply at its first publication. A change is republished by an
    incremental sync from the saved pages: nothing is collected again."""

    require_permission("sources.manage")
    kb, source = gtm_collections._qualified_source(context, source, knowledge_base)
    knowledge_bases.require_writable(context, kb)
    if not isinstance(overrides, dict) or not 1 <= len(overrides) <= MAX_OVERRIDES:
        raise InvalidRequest(f"Name 1 to {MAX_OVERRIDES} fields to set or clear")
    specs, published = _field_specs(context, source, company_id, knowledge_base)
    current = gtm_catalog.overrides(context.state, source, company_id) or {}
    values, cleared = {}, []
    identity = current_identity()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for key, raw in overrides.items():
        if key not in specs:
            raise InvalidRequest(f"Unknown GTM field: {key}")
        if raw is None:
            cleared.append(key)
            continue
        entry = (
            raw if isinstance(raw, dict) and {"value", "revert"} & raw.keys() else {"value": raw}
        )
        note, keep = entry.get("note"), entry.get("keep")
        if keep not in (None, *KEEP):
            raise InvalidRequest(f"{key}: keep is until_confident or always")
        spec = specs[key]
        if keep is not None and not supersedable(spec):
            keep = "always"  # Prose and lists are the operator's wording until cleared.
        found = research_value(published.get(key) or {})
        if entry.get("revert") is not None:
            if entry["revert"] is not True or set(entry) - {"revert", "keep"}:
                raise InvalidRequest(f"{key}: revert takes true and an optional keep")
            if key not in current:
                raise InvalidRequest(f"{key} has no manual value to restore")
            values[key] = {
                **current[key],
                "research": found,
                "restored_at": now,
                **({"keep": keep} if keep else {}),
            }
            continue
        if set(entry) - {"value", "note", "keep"} or not (
            note is None or (isinstance(note, str) and len(note) <= 500)
        ):
            raise InvalidRequest(f"{key}: give a value and an optional note of 500 characters")
        try:
            value = override_value(spec, entry["value"])
        except ValueError as error:
            raise InvalidRequest(f"{key}: {error}") from error
        values[key] = {
            "value": value,
            "set_at": now,
            "keep": keep or ("until_confident" if supersedable(spec) else "always"),
            "research": found,
            **({"note": " ".join(note.split())} if note else {}),
            **({"set_by": identity.principal} if identity and identity.principal else {}),
        }
    stored = gtm_catalog.set_overrides(context.state, source, company_id, values, cleared)
    if stored is None:
        raise SourceNotFound(f"{source}/{company_id}")
    return {
        **gtm_collections.refresh(context, source, knowledge_base),
        "company_id": company_id,
        "overrides": stored,
    }


def remove(
    context: ServiceContext, source: str, company_id: str, knowledge_base: str | None = None
) -> dict:
    require_permission("sources.manage")
    _, source = gtm_collections._qualified_source(context, source, knowledge_base)
    kb = _assert_catalog(context, source, knowledge_base)
    knowledge_bases.require_writable(context, kb)
    if context.indexing is None:
        raise InvalidRequest("This region has no source sync adapter")
    gtm_catalog.remove(context.state, source, company_id)
    return {
        "knowledge_base": kb,
        "source_name": source,
        "company_id": company_id,
        "status": "removed",
        "sync": context.indexing.start_sync(source),
    }


def refresh(
    context: ServiceContext,
    source: str,
    company_id: str,
    knowledge_base: str | None = None,
    *,
    deep: bool = False,
    product_page_limit: int | None = None,
    page_limit: int | None = None,
    excerpt_limit: int | None = None,
    descriptions: Enrichment | None = None,
) -> dict:
    require_permission("sources.manage")
    kb, source = gtm_collections._qualified_source(context, source, knowledge_base)
    _assert_catalog(context, source, knowledge_base)
    knowledge_bases.require_writable(context, kb)
    if product_page_limit is not None and (
        deep
        or page_limit is not None
        or excerpt_limit is not None
        or not 1 <= product_page_limit <= MAX_RESEARCH_LIMIT
    ):
        raise InvalidRequest(
            f"Choose a product-only budget of 1 to {MAX_RESEARCH_LIMIT} or a company refresh"
        )
    if page_limit is not None and not 4 <= page_limit <= MAX_RESEARCH_LIMIT:
        raise InvalidRequest(f"Page attempts must be between 4 and {MAX_RESEARCH_LIMIT}")
    if excerpt_limit is not None and not 1 <= excerpt_limit <= MAX_RESEARCH_LIMIT:
        raise InvalidRequest(f"Excerpts must be between 1 and {MAX_RESEARCH_LIMIT}")
    if descriptions is not None:
        enrichment.validate_model(context.config, context.state, descriptions)
    if not gtm_catalog.request_refresh(
        context.state,
        source,
        company_id,
        deep=deep or excerpt_limit is not None,
        product_page_limit=product_page_limit,
        page_limit=page_limit,
        excerpt_limit=excerpt_limit,
        enrichment=descriptions.model_dump(mode="json") if descriptions is not None else None,
    ):
        raise SourceNotFound(f"{source}/{company_id}")
    if research_service.enabled():
        # The indexer's research service picks the request up within seconds
        # and asks for the sync that indexes it once the company is ready.
        return {
            "knowledge_base": _assert_catalog(context, source, knowledge_base),
            "source_name": source,
            "company_id": company_id,
            "sync": {"status": "researching", "by": "research_service"},
        }
    return {**gtm_collections.refresh(context, source, knowledge_base), "company_id": company_id}


def activity(context: ServiceContext, source: str, knowledge_base: str | None = None) -> dict:
    """Whether a catalog's research is running, how far along it is, and what it did last."""

    require_permission("knowledge.use")
    _, source = gtm_collections._qualified_source(context, source, knowledge_base)
    kb = _assert_catalog(context, source, knowledge_base)
    return {"knowledge_base": kb, **catalog_activity.activity(context.state, source)}


def stop(context: ServiceContext, source: str, knowledge_base: str | None = None) -> dict:
    """Stop a catalog's research: what waits is skipped, what runs ends at its
    next step and keeps its checkpoint, so a later refresh resumes it."""

    require_permission("sources.manage")
    _, source = gtm_collections._qualified_source(context, source, knowledge_base)
    kb = _assert_catalog(context, source, knowledge_base)
    identity = current_identity()
    by = getattr(identity, "principal", None) if identity is not None else None
    stopped = catalog_activity.stop(context.state, source, by)
    return {
        "knowledge_base": kb,
        **stopped,
        "activity": catalog_activity.activity(context.state, source),
    }

