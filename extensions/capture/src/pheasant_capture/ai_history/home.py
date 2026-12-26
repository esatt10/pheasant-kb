from __future__ import annotations

from pathlib import Path
from typing import Any

from pheasant.security.authorization import granted
from pheasant.services import ServiceContext, kb_scope
from pheasant_capture.ai_history.model import SOURCE_NAME, SOURCE_TYPE, digest

NAME = "AI history"


def _names(principal: str) -> list[str]:
    return ["ai-history", f"ai-history-{digest('ai-history', principal)[:8]}"]


def _own(context: ServiceContext, principal: str) -> str | None:
    rows = context.state.rows(
        "SELECT s.name, s.knowledge_base_id AS kb FROM sources s JOIN knowledge_base_lifecycle l"
        " ON l.kb_id=s.knowledge_base_id WHERE s.type=? AND l.visibility='private'"
        " AND lower(l.owner)=? AND l.status='active' ORDER BY s.name LIMIT 1",
        (SOURCE_TYPE, principal),
    )
    return str(rows[0]["name"]) if rows else None


def find(context: ServiceContext, principal: str) -> dict[str, Any] | None:
    name = _own(context, principal)
    if name is None:
        return None
    return {"knowledge_base": name.split("~", 1)[0], "source": name}


def ensure(context: ServiceContext, principal: str) -> dict[str, Any]:
    from pheasant.services import knowledge_bases

    held = find(context, principal)
    if held is not None:
        return held
    knowledge_bases.check_visibility("private")
    with granted("sources.manage"):
        for name in _names(principal):
            if not knowledge_bases.name_taken(context, name):
                break
        knowledge_bases.create(
            context,
            knowledge_bases.CreateRequest(
                name=name,
                description="Your conversations with AI products. Private to you.",
                visibility="private",
                ttl_days=0,
            ),
        )
    context.state.execute("UPDATE knowledge_bases SET name=? WHERE id=?", (NAME, name))
    kb_scope.invalidate()
    register(context, name)
    return {"knowledge_base": name, "source": f"{name}~{SOURCE_NAME}"}


def register(context: ServiceContext, kb_id: str) -> str:
    from pheasant.config.schema import PheasantConfig
    from pheasant.registry.source_registry import SourceRegistry

    qualified = f"{kb_id}~{SOURCE_NAME}"
    source = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": qualified,
                    "type": SOURCE_TYPE,
                    "path": str(Path("/unused")),
                    "description": "Your conversations with AI products, one line at a time.",
                    "include": ["**/*.md"],
                    "sync": {"schedule": "manual"},
                }
            ]
        }
    ).sources[0]
    SourceRegistry(context.config, context.state).register_source(source)
    context.config.sources = [s for s in context.config.sources if s.name != qualified]
    context.config.sources.append(source)
    kb_scope.invalidate()
    return qualified


def close_address(context: ServiceContext, settings: dict[str, Any]) -> None:
    from pheasant_capture.ai_history import agent_address

    agent_address.close(context, settings)
