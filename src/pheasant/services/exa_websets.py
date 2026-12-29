from __future__ import annotations

import re
from typing import Any

from pheasant.config.exa_webset import TABLE_NAME, WEBSET_ID
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, search_providers
from pheasant.services.errors import InvalidRequest

TYPE = "exa_webset"
NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,79}")


def _webset_id(webset_id: Any) -> str:
    text = str(webset_id or "").strip()
    if not WEBSET_ID.match(text):
        raise InvalidRequest("a Webset id is 1 to 128 letters, digits, '-' or '_'")
    return text


def _summary(webset_id: str, definition: dict[str, Any]) -> dict[str, Any]:
    from pheasant.connectors import exa_webset_render as render

    criteria = [
        str((c or {}).get("description") or "")
        for s in definition.get("searches") or []
        for c in (s or {}).get("criteria") or []
        if (c or {}).get("description")
    ]
    enrichments = [
        {
            "id": str(e.get("id") or ""),
            "title": str(e.get("title") or ""),
            "description": str(e.get("description") or ""),
            "format": str(e.get("format") or ""),
            "contact": str(e.get("format") or "") in render.CONTACT_FORMATS,
        }
        for e in definition.get("enrichments") or []
        if isinstance(e, dict)
    ]
    answer = {
        "webset_id": webset_id,
        "title": str(definition.get("title") or ""),
        "status": str(definition.get("status") or ""),
        "entity": render.entity_of(definition),
        "criteria": criteria,
        "enrichments": enrichments,
        "websets_available": True,
    }
    count = definition.get("itemsCount", definition.get("itemCount"))
    if isinstance(count, int):
        answer["item_count"] = count
    return answer


def preview(
    context: ServiceContext,
    webset_id: str,
    *,
    knowledge_base: str | None = None,
    connection: str | None = None,
) -> dict[str, Any]:
    from pheasant.services.workspaces import workspace_of_kb
    from pheasant.web.exa import ExaError

    require_permission("sources.manage")
    ident = _webset_id(webset_id)
    kb_id = context.knowledge_base(knowledge_base)
    workspace = workspace_of_kb(context, kb_id)
    with workspace_scope.bind(workspace):
        settings = search_providers.workspace_settings(context, kb_id)
    if "websets" not in settings.exa_features:
        raise InvalidRequest(
            "Websets are turned off for this workspace under "
            "Admin > Answers and models > Web search"
        )
    name = str(connection or "").strip() or settings.exa_connection
    client = search_providers.client_for(
        context, kb_id, workspace, settings, "webset_preview", None, name
    )
    if client is None:
        raise search_providers.ExaNotConnected(name)
    try:
        definition = client.webset(ident)
    except ExaError as exc:
        raise InvalidRequest(f"Exa Webset {ident} could not be read: {exc}") from exc
    return _summary(ident, definition if isinstance(definition, dict) else {})


def link(
    context: ServiceContext,
    *,
    name: str,
    webset_id: str,
    knowledge_base: str | None = None,
    connection: str | None = None,
    table_name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    from pheasant.config.schema import PLACEHOLDER_SOURCE_PATH, PheasantConfig
    from pheasant.registry.kb_names import qualify
    from pheasant.registry.source_registry import SourceRegistry
    from pheasant.services.workspaces import workspace_of_kb

    require_permission("sources.manage")
    kb_id = context.knowledge_base(knowledge_base)
    name = str(name or "").strip()
    if not NAME.fullmatch(name):
        raise InvalidRequest(
            "a Webset source's name is letters, digits, '-', '_' or '.', starting with a "
            "letter or digit"
        )
    ident = _webset_id(webset_id)
    table = str(table_name or "").strip() or "webset"
    if not TABLE_NAME.match(table) or table in ("evidence", "references", "schema"):
        raise InvalidRequest(
            "a table name is a lowercase letter, then lowercase letters, digits or '_', "
            "and not evidence, references or schema"
        )
    qualified = qualify(kb_id, name, context.config.knowledge_base_id)
    existing = context.state.get_source(qualified)
    if existing and existing.get("type") != TYPE and not context.state.source_removed(qualified):
        raise InvalidRequest(
            f"{name} is already a {existing.get('type')} source; pick another name"
        )
    with workspace_scope.bind(workspace_of_kb(context, kb_id)):
        chosen = (
            str(connection or "").strip()
            or search_providers.workspace_settings(context, kb_id).exa_connection
        )
    seen = preview(context, ident, knowledge_base=kb_id, connection=chosen)
    source = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": qualified,
                    "type": TYPE,
                    "path": PLACEHOLDER_SOURCE_PATH,
                    "description": description or seen["title"] or None,
                    "include": ["**/*"],
                    "connector": {"connection": chosen},
                    "exa_webset": {"webset_id": ident, "table_name": table},
                }
            ]
        }
    ).sources[0]
    SourceRegistry(context.config, context.state).register_source(source)
    context.config.sources[:] = [s for s in context.config.sources if s.name != qualified]
    context.config.sources.append(source)
    return {
        "registered": True,
        "source": {
            "name": qualified,
            "type": TYPE,
            "knowledge_base": kb_id,
            "webset_id": ident,
            "table_name": table,
            "connection": chosen,
            "documents": "items/<entity>/<name>-<id>.md",
            "tables": [f"table/{table}.csv", "table/evidence.csv", "table/references.csv"],
        },
        "preview": seen,
        "next": "sync_source or POST /sync to load it",
    }
