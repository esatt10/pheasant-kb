from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pheasant.extensions import ChatAction
from pheasant.registry.kb_names import local_name
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_gtm import catalog_service, corrections
from pheasant_gtm.followed import follow, of_company
from pheasant_gtm.more_actions import AREA, COST, MORE, PAID


def _found(context: ServiceContext, kb_id: str, said: Mapping[str, str]) -> dict[str, Any]:
    named = str(said.get("company") or "").strip()
    if not named:
        raise InvalidRequest("Say which company.")
    held = [
        (source, path.partition("/")[0]) for source, path in corrections.find(context, kb_id, named)
    ]
    if not held:
        raise InvalidRequest(f"I found no company called \u201c{named}\u201d in a catalog here.")
    if len(held) > 1:
        listed = ", ".join(f"{company} in {local_name(source)}" for source, company in held[:5])
        raise InvalidRequest(f"\u201c{named}\u201d could be {listed}. Say which one.")
    [(source, company)] = held
    return {"company": company, "source": source}


def _known(context: ServiceContext, kb_id: str, action: Mapping[str, Any]) -> dict[str, Any]:
    source, company = str(action["source"]), str(action["company"])
    held = catalog_service.company(context, local_name(source), company, knowledge_base=kb_id)
    name = held.get("company") or company
    return {"name": name, "rows": [("Company", name), ("Catalog", local_name(source))]}


def _refresh_card(context: ServiceContext, kb_id: str, action: Mapping[str, Any]) -> dict[str, Any]:
    known = _known(context, kb_id, action)
    return {
        "title": f"Research {known['name']} again",
        "confirm": "Research it",
        "rows": known["rows"],
        "warnings": [PAID],
    }


def _refresh(context: ServiceContext, kb_id: str, action: Mapping[str, Any]) -> dict[str, Any]:
    source, company = local_name(str(action["source"])), str(action["company"])
    catalog_service.refresh(context, source, company, kb_id)
    says = f"{company} is being researched again. Its values you corrected stay."
    return of_company(source, company, says)


def _remove_card(context: ServiceContext, kb_id: str, action: Mapping[str, Any]) -> dict[str, Any]:
    known = _known(context, kb_id, action)
    return {
        "title": f"Remove {known['name']} from the catalog",
        "confirm": "Remove it",
        "rows": known["rows"],
        "warnings": ["Its company page and research leave search and answers."],
        "danger": True,
    }


def _remove(context: ServiceContext, kb_id: str, action: Mapping[str, Any]) -> str:
    source, company = local_name(str(action["source"])), str(action["company"])
    catalog_service.remove(context, source, company, kb_id)
    return f"{company} is removed from {source}."


def _new(context: ServiceContext, kb_id: str, said: Mapping[str, str]) -> dict[str, Any]:
    from pheasant_gtm.collection_service import DEFAULT_CATALOG

    company, website = said.get("company", "").strip(), said.get("website", "").strip()
    if not company and not website:
        raise InvalidRequest("Say the company\u2019s name or website.")
    if website and "://" not in website:
        website = f"https://{website}"
    catalogs = corrections._catalogs(context, kb_id)
    if len(catalogs) > 1 and DEFAULT_CATALOG not in map(local_name, catalogs):
        listed = ", ".join(map(local_name, catalogs))
        raise InvalidRequest(f"There are several catalogs here: {listed}. Add it on the GTM page.")
    source = local_name(catalogs[0]) if len(catalogs) == 1 else DEFAULT_CATALOG
    kept = {"company": company, "website": website, "source": source}
    return {key: value for key, value in kept.items() if value}


def _add_card(context: ServiceContext, kb_id: str, action: Mapping[str, Any]) -> dict[str, Any]:
    rows = [("Company", action.get("company") or action["website"])]
    if action.get("website"):
        rows.append(("Website", action["website"]))
    return {
        "title": "Research a new company",
        "confirm": "Research it",
        "rows": [*rows, ("Catalog", action["source"])],
        "warnings": [PAID],
    }


def _add(context: ServiceContext, kb_id: str, action: Mapping[str, Any]) -> dict[str, Any]:
    from pheasant_gtm.catalog import Request
    from pheasant_gtm.collection_service import CollectionRequest, company_folder, register

    try:
        target = Request(company=action.get("company"), website=action.get("website"))
        request = CollectionRequest(
            name=action["source"], company_id=company_folder(target), target=target
        )
    except ValueError as error:
        raise InvalidRequest(f"That company cannot be researched: {error}") from error
    register(context, request, kb_id)
    says = f"{action.get('company') or action['website']} is being researched."
    return of_company(str(action["source"]), str(request.company_id), says)


ACTIONS = (
    ChatAction(
        "add_company",
        "Research a company and add it to the company catalog.",
        ("company", "website", "source"),
        "company (name), website",
        _new,
        _add_card,
        _add,
        undo="Remove the company",
        example="Add Acme to the company catalog",
        area=AREA,
        covers=("POST /gtm/collections", "register_gtm_collection"),
        cost=COST,
        follow=follow,
    ),
    ChatAction(
        "refresh_company",
        "Research a company already in the catalog again.",
        ("company", "source"),
        "company (name)",
        _found,
        _refresh_card,
        _refresh,
        undo="No undo: values you set stay",
        example="Research Acme again",
        area=AREA,
        covers=(
            "POST /gtm/catalogs/{source_name}/companies/{company_id}/sync",
            "sync_gtm_company",
        ),
        cost=COST,
        follow=follow,
    ),
    ChatAction(
        "remove_company",
        "Take a company out of the catalog.",
        ("company", "source"),
        "company (name)",
        _found,
        _remove_card,
        _remove,
        level=5,
        undo="No undo: research the company again",
        example="Remove Acme from the company catalog",
        area=AREA,
        covers=(
            "DELETE /gtm/catalogs/{source_name}/companies/{company_id}",
            "remove_gtm_company",
        ),
    ),
    *MORE,
)
