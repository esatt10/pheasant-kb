from __future__ import annotations

import json
import re
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import InvalidRequest, ServiceError
from pheasant_gtm import catalog_service, catalog_store
from pheasant_gtm.catalog import FieldSpec
from pheasant_gtm.context import override_value, settable

_SPLIT = re.compile(r"\s*[;\n,]\s*")
_GENERIC = frozenset({"company", "public", "type", "code", "name", "count", "url", "primary"})
MOST_COMPANIES = 2_000


def _catalogs(context: ServiceContext, knowledge_base: str) -> list[str]:
    names = kb_scope.sources_of(context.state, knowledge_base, context.config.knowledge_base_id)
    rows = context.state.rows("SELECT name FROM sources WHERE type='gtm_research' ORDER BY name")
    held = set(names)
    return [str(row["name"]) for row in rows if str(row["name"]) in held]


def _label(key: str) -> str:
    return key.replace("_", " ").capitalize()


def _words(spec: FieldSpec) -> list[str]:
    last = [part for part in spec.key.split("_") if part not in _GENERIC]
    return list(dict.fromkeys([*spec.labels, *(["_".join(last)] if last else [])]))


def _call(context: ServiceContext, source: str) -> str:
    return local_name(source)


def about(context: ServiceContext, knowledge_base: str, source: str, path: str) -> dict | None:
    if source not in _catalogs(context, knowledge_base):
        return None
    company_id = path.partition("/")[0]
    try:
        held = catalog_service.company(
            context, _call(context, source), company_id, knowledge_base=knowledge_base
        )
    except ServiceError:
        return None
    fields = []
    for key, entry in held["fields"].items():
        spec = FieldSpec.model_validate(entry["definition"])
        if not settable(spec):
            continue
        fields.append(
            {
                "key": key,
                "label": _label(key),
                "words": _words(spec),
                "value": None if entry.get("withheld") else entry.get("value"),
                "type": spec.type,
                "options": list(spec.options),
                "multiple": spec.multiple,
                "says": spec.definition,
            }
        )
    return {
        "source": source,
        "id": company_id,
        "name": held.get("company") or company_id,
        "fields": fields,
    }


def exact(context: ServiceContext, knowledge_base: str, named: str) -> list[tuple[str, str, str]]:
    catalog, _, company = named.strip().rpartition("/")
    if not company:
        return []
    rows = [
        (source, row)
        for source in _catalogs(context, knowledge_base)
        if not catalog or catalog in (source, local_name(source))
        for row in context.state.rows(
            "SELECT c.company_id, CAST(p.profile_json AS jsonb)->>'company' AS company "
            "FROM gtm_catalog_companies c LEFT JOIN gtm_catalog_publications p "
            "ON (p.source_id,p.company_id,p.revision)=(c.source_id,c.company_id,c.revision) "
            "WHERE c.source_id=? AND c.company_id=? AND c.removed_at IS NULL",
            (source, company),
        )
    ]
    return [(src, row["company_id"], str(row["company"] or row["company_id"])) for src, row in rows]


def find(context: ServiceContext, knowledge_base: str, text: str) -> list[tuple[str, str]]:
    if held := exact(context, knowledge_base, text):
        return [(source, f"{company}/company-context.md") for source, company, _ in held]
    said = f" {re.sub(r'[^a-z0-9]+', ' ', text.lower())} "
    found = []
    for source in _catalogs(context, knowledge_base):
        for row in context.state.rows(
            "SELECT c.company_id, CAST(p.profile_json AS jsonb)->>'company' AS company "
            "FROM gtm_catalog_companies c LEFT JOIN gtm_catalog_publications p "
            "ON (p.source_id,p.company_id,p.revision)=(c.source_id,c.company_id,c.revision) "
            "WHERE c.source_id=? AND c.removed_at IS NULL LIMIT ?",
            (source, MOST_COMPANIES),
        ):
            for name in (row["company"], str(row["company_id"]).rsplit("-", 1)[0]):
                plain = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()
                if len(plain) > 2 and f" {plain} " in said:
                    found.append((source, f"{row['company_id']}/company-context.md"))
                    break
    return found


def _value(spec: FieldSpec, value: Any) -> Any:
    if isinstance(value, str) and spec.multiple:
        value = [part for part in _SPLIT.split(value.strip()) if part]
    if isinstance(value, str) and spec.type in ("number", "integer"):
        plain = value.replace(",", "").strip().rstrip(".")
        try:
            value = float(plain) if "." in plain else int(plain)
        except ValueError:
            raise InvalidRequest(f"{_label(spec.key)} takes a number, such as 500") from None
    if isinstance(value, str) and spec.type == "boolean":
        value = {"yes": True, "true": True, "no": False, "false": False}.get(
            value.strip().rstrip(".").lower(), value
        )
    if isinstance(value, str) and spec.type == "enum":
        wanted = value.strip().rstrip(".").lower()
        value = next((option for option in spec.options if option.lower() == wanted), value)
    try:
        return override_value(spec, value)
    except ValueError as error:
        raise InvalidRequest(str(error)) from error


def check(context: ServiceContext, knowledge_base: str, target: Any, value: Any) -> dict:
    source, company_id = str(target.get("source") or ""), str(target.get("id") or "")
    key = str(target.get("field") or "")
    if source not in _catalogs(context, knowledge_base):
        raise InvalidRequest(f"{source or 'That source'} is not a company catalog here")
    held = catalog_service.company(
        context, _call(context, source), company_id, knowledge_base=knowledge_base
    )
    entry = held["fields"].get(key)
    if entry is None:
        raise InvalidRequest(f"Unknown GTM field: {key}")
    before = (catalog_store.overrides(context.state, source, company_id) or {}).get(key)
    return {
        "source": source,
        "id": company_id,
        "field": key,
        "label": f"{held.get('company') or company_id}, {_label(key).lower()}",
        "before": json.loads(json.dumps(before)) if before else None,
        "old": None if entry.get("withheld") else entry.get("value"),
        "new": _value(FieldSpec.model_validate(entry["definition"]), value),
        "document": {"source": source, "path": held["path"]},
    }


def change(context: ServiceContext, knowledge_base: str, target: Any, value: Any) -> None:
    override: dict[str, Any] | None = None
    if value is not None:
        override = {"value": value, "keep": "always", "note": "Corrected in chat"}
    elif target.get("before"):
        before = target["before"]
        override = {key: before[key] for key in ("value", "keep", "note") if before.get(key)}
    catalog_service.set_field_overrides(
        context,
        _call(context, str(target["source"])),
        str(target["id"]),
        {str(target["field"]): override},
        knowledge_base,
    )
