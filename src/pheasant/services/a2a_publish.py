from __future__ import annotations

import re
from typing import Any

from pheasant.a2a import protocol, signing
from pheasant.persistence import a2a_store as store
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.a2a_errors import A2ANotPublishable, A2AOff
from pheasant.services.errors import InvalidRequest, NotPermitted, UnknownKnowledgeBase

WORKSPACE = "workspace"
MAX_NAME, MAX_DESCRIPTION, MAX_TAGS, MAX_EXAMPLES = 80, 600, 12, 4
ANSWER_MODES = ["text/markdown", "application/json"]
INPUT_MODES = ["text/plain", "text/markdown", "application/json"]
CARD_PATH = "/.well-known/agent-card.json"
JWKS_PATH = "/.well-known/a2a-jwks.json"


def settings(context: ServiceContext) -> Any:
    return context.config.server.a2a


def require_on(context: ServiceContext) -> None:
    if not settings(context).enabled:
        raise A2AOff()


def _lifecycle(context: ServiceContext, kb_id: str) -> dict[str, Any] | None:
    if kb_id == context.config.knowledge_base_id:
        return None
    return kb_scope.lifecycle_row(context.state, kb_id)


def _name_of(context: ServiceContext, kb_id: str) -> str:
    row = _lifecycle(context, kb_id) or {}
    return str(row.get("display_name") or kb_id)


def visibility(context: ServiceContext, kb_id: str) -> str:
    row = _lifecycle(context, kb_id)
    return "everyone" if row is None else str(row.get("visibility") or "everyone")


def blocked(context: ServiceContext, kb_id: str) -> str | None:
    if kb_id == context.config.knowledge_base_id:
        return None
    if kb_id == WORKSPACE:
        return "'workspace' is the workspace's own address, so this one cannot be published"
    row = _lifecycle(context, kb_id)
    if row is None or kb_scope.is_storage(row) or row.get("kind") == kb_scope.COMPOSED_STORAGE:
        return "Only a knowledge base that holds its own sources can be published"
    if row.get("status") != "active":
        return f"{kb_id} is {row.get('status')}"
    if str(row.get("visibility") or "everyone") == "private":
        return "A private knowledge base cannot be published. Change who can open it first"
    return None


def _may_publish(context: ServiceContext, kb_id: str) -> bool:
    if not allowed("sources.manage"):
        return False
    row = _lifecycle(context, kb_id)
    if row is None or not row.get("owner"):
        return allowed("security.manage")
    identity = current_identity()
    actor = (identity.principal or "").lower() if identity is not None else ""
    return not actor or actor == str(row["owner"]).lower() or allowed("security.manage")


def _text(value: Any, name: str, limit: int) -> str:
    found = " ".join(str(value or "").split())
    if len(found) > limit:
        raise InvalidRequest(f"{name} is at most {limit} characters")
    return found


def _guide_words(context: ServiceContext, kb_id: str) -> tuple[list[str], list[str]]:
    from pheasant.persistence import private_scope
    from pheasant.services import source_guides

    if context.config.security.acl_enforced:
        return [], []
    names = [
        name
        for name in kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
        if not private_scope.holds_private(context.state, name)
    ]
    guides = source_guides._stored_guides(context, kb_id, names)
    tags: list[str] = []
    examples: list[str] = []
    for guide in guides.values():
        for item in [*(guide.get("headings") or []), *(guide.get("entities") or [])]:
            label = " ".join(str(item.get("label") or item.get("heading") or "").split())
            if 2 < len(label) <= 40 and label.lower() not in {tag.lower() for tag in tags}:
                tags.append(label)
        for item in (guide.get("headings") or [])[:2]:
            text = " ".join(str(item.get("heading") or "").split())
            if 2 < len(text) <= 80:
                examples.append(f"What do the sources say about {text}?")
    return tags[:MAX_TAGS], examples[:MAX_EXAMPLES]


def _skill(name: str, description: str, tags: list[str], examples: list[str]) -> dict[str, Any]:
    skill: dict[str, Any] = {
        "id": "ask",
        "name": "Answer with citations",
        "description": (
            f"Answers a question from {name} and names the passages it used."
            + (f" {description}" if description else "")
        ),
        "tags": tags or ["question answering", "citations"],
    }
    if examples:
        skill["examples"] = examples
    return skill


def _strings(value: Any, name: str, limit: int, length: int) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidRequest(f"{name} is a list of words")
    return [text for text in (_text(item, name, length) for item in value) if text][:limit]


def publish(
    context: ServiceContext,
    knowledge_base: str | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    examples: list[str] | None = None,
) -> dict[str, Any]:
    from pheasant.services import served_links, workspaces

    require_on(context)
    served_links.refuse(context, str(knowledge_base or kb_scope.requested() or ""))
    kb_id = context.knowledge_base(knowledge_base)
    require_permission("sources.manage")
    if not _may_publish(context, kb_id):
        raise NotPermitted(f"Only the owner of {kb_id} or an Admin publishes it as an agent")
    reason = blocked(context, kb_id)
    if reason:
        raise A2ANotPublishable(reason)
    before = store.publication(context.state, kb_id) or {}
    shown = _text(name, "name", MAX_NAME) or before.get("name") or _name_of(context, kb_id)
    about = _text(description, "description", MAX_DESCRIPTION)
    if description is None:
        about = before.get("description") or ""
    found_tags, found_examples = _guide_words(context, kb_id)
    if tags is not None:
        found_tags = _strings(tags, "tags", MAX_TAGS, 40)
    if examples is not None:
        found_examples = _strings(examples, "examples", MAX_EXAMPLES, 160)
    identity = current_identity()
    store.set_published(
        context.state,
        {
            "kb_id": kb_id,
            "workspace_id": workspaces.workspace_of_kb(context, kb_id),
            "name": shown,
            "description": about or f"Questions about {shown}, answered with citations.",
            "skills": [_skill(shown, about, found_tags, found_examples)],
            "published_by": identity.principal if identity is not None else "local",
        },
    )
    audit.record(
        context.state,
        "a2a.published",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"visibility": visibility(context, kb_id)},
    )
    return status(context, kb_id)


def unpublish(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    require_permission("sources.manage")
    if not _may_publish(context, kb_id):
        raise NotPermitted(f"Only the owner of {kb_id} or an Admin unpublishes it")
    withdraw(context, kb_id, "unpublished")
    return status(context, kb_id)


def withdraw(context: ServiceContext, kb_id: str, reason: str) -> bool:
    if store.published(context.state, kb_id) is None:
        return False
    store.withdraw(context.state, kb_id)
    audit.record(
        context.state,
        "a2a.unpublished",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"reason": reason},
    )
    return True


def paths(kb_id: str) -> dict[str, str]:
    return {
        "jsonrpc": f"/a2a/{kb_id}",
        "http_json": f"/a2a/{kb_id}/v1",
        "card": f"/a2a/{kb_id}{CARD_PATH}",
    }


def addresses(kb_id: str, base: str) -> dict[str, str]:
    return {name: base.rstrip("/") + path for name, path in paths(kb_id).items()}


def configured_base(context: ServiceContext) -> str:
    security = context.config.security
    entra = getattr(security, "entra", None)
    return str(settings(context).public_url or getattr(entra, "public_url", None) or "").rstrip("/")


def callers(context: ServiceContext, kb_id: str) -> str:
    from pheasant.services.kb_access import VISIBILITY_WORDS

    return VISIBILITY_WORDS.get(visibility(context, kb_id), "")


def status(
    context: ServiceContext, knowledge_base: str | None = None, base: str = ""
) -> dict[str, Any]:
    from pheasant.services.usage import is_operator

    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    row = store.publication(context.state, kb_id)
    reason = blocked(context, kb_id)
    on = bool(row and row["published"]) and reason is None and settings(context).enabled
    week = store.week(context.state, kb_id) if row else None
    if week is not None and not is_operator(context.config):
        week.pop("cost_micros", None)
    return {
        "knowledge_base": kb_id,
        "enabled": bool(settings(context).enabled),
        "published": on,
        "can_change": _may_publish(context, kb_id),
        "not_publishable": reason,
        "who_may_call": callers(context, kb_id),
        "card_is_public": on and visibility(context, kb_id) == "everyone",
        "name": row["name"] if row else _name_of(context, kb_id),
        "description": row["description"] if row else "",
        "skills": row["skills"] if row else [],
        "published_by": row["published_by"] if row else None,
        "published_at": row["published_at"] if row else None,
        "endpoints": addresses(kb_id, base),
        "workspace_endpoints": addresses(WORKSPACE, base),
        "signed": bool(_signing_key(context)),
        "last_7_days": week,
    }


def _serving(context: ServiceContext, row: dict[str, Any]) -> bool:
    return blocked(context, row["kb_id"]) is None


def published_for_caller(context: ServiceContext, *, public: bool = False) -> list[dict[str, Any]]:
    from pheasant.services import workspace_search

    rows = [row for row in store.all_published(context.state) if _serving(context, row)]
    if public:
        home = workspace_scope.REGION.default_workspace
        return [
            row
            for row in rows
            if visibility(context, row["kb_id"]) == "everyone"
            and (not home or row["workspace_id"] == home)
        ]
    seen = set(workspace_search.visible(context))
    return [row for row in rows if row["kb_id"] in seen]


def publication(
    context: ServiceContext, kb_id: str, *, public: bool = False
) -> dict[str, Any] | None:
    if not settings(context).enabled:
        return None
    row = store.published(context.state, kb_id)
    if row is None or not _serving(context, row):
        return None
    if public:
        return row if visibility(context, kb_id) == "everyone" else None
    try:
        return row if context.knowledge_base(kb_id) == kb_id else None
    except UnknownKnowledgeBase:
        return None


def owner_agent(context: ServiceContext, endpoint: str) -> tuple[Any, dict[str, Any]] | None:
    from pheasant.extensions import owner_agent as served
    from pheasant.services import my_agent

    if not settings(context).enabled:
        return None
    mine = my_agent.serves(context, endpoint)
    return (my_agent.AGENT, mine) if mine is not None else served(context, endpoint)


def _signing_key(context: ServiceContext) -> str:
    try:
        return signing.key_text(settings(context).signing_key_env)
    except OSError:
        return ""


def jwks(context: ServiceContext) -> dict[str, Any]:
    text = _signing_key(context)
    return {"keys": [signing.public_jwk(text)] if text else []}


def _card(
    context: ServiceContext,
    *,
    endpoint: str,
    name: str,
    description: str,
    skills: list[dict[str, Any]],
    base: str,
    version: str,
    secured: bool,
) -> dict[str, Any]:
    where = addresses(endpoint, base)
    interfaces = [
        {"url": where[path], "protocolBinding": binding, "protocolVersion": spoken}
        for binding, path, spoken in (
            (protocol.JSONRPC, "jsonrpc", protocol.V1),
            (protocol.REST, "http_json", protocol.V1),
            (protocol.JSONRPC, "jsonrpc", protocol.V03),
            (protocol.REST, "jsonrpc", protocol.V03),
        )
    ]
    card: dict[str, Any] = {
        "name": name,
        "description": description,
        "supportedInterfaces": interfaces,
        "version": version,
        "capabilities": {"streaming": True, "pushNotifications": True, "extendedAgentCard": True},
        "defaultInputModes": INPUT_MODES,
        "defaultOutputModes": ANSWER_MODES,
        "skills": skills,
    }
    if secured:
        card["securitySchemes"] = {
            "bearer": {
                "httpAuthSecurityScheme": {
                    "scheme": "Bearer",
                    "description": "A personal key or this region's API token",
                }
            }
        }
        card["securityRequirements"] = [{"schemes": {"bearer": {"list": []}}}]
    text = _signing_key(context)
    if text:
        card["signatures"] = [signing.sign(card, text, base.rstrip("/") + JWKS_PATH)]
    return card


def _version(rows: list[dict[str, Any]]) -> str:
    newest = max((str(row["updated_at"]) for row in rows), default="")
    digits = re.sub(r"\D", "", newest)[:14]
    return f"1.0.{digits or 0}"


def card(
    context: ServiceContext, endpoint: str, base: str, *, public: bool, secured: bool
) -> dict[str, Any] | None:
    if not settings(context).enabled:
        return None
    if endpoint != WORKSPACE:
        row = publication(context, endpoint, public=public)
        if row is None:
            found = None if public else owner_agent(context, endpoint)
            if found is None:
                return None
            _agent, shown = found
            return _card(
                context,
                endpoint=endpoint,
                name=shown["name"],
                description=shown["description"],
                skills=shown["skills"],
                base=base,
                version=shown["version"],
                secured=secured,
            )
        from pheasant.services.a2a_knowledge import skills_of

        return _card(
            context,
            endpoint=endpoint,
            name=row["name"],
            description=row["description"],
            skills=[*row["skills"], *skills_of(context, endpoint)],
            base=base,
            version=_version([row]),
            secured=secured,
        )
    rows = published_for_caller(context, public=public)
    if not rows:
        return None
    skills = [
        {
            **row["skills"][0],
            "id": row["kb_id"],
            "name": row["name"],
            "description": row["description"],
        }
        for row in rows
    ]
    label = str(context.config.pheasant.name)
    return _card(
        context,
        endpoint=WORKSPACE,
        name=f"{label} workspace",
        description=(
            "Answers questions with citations from the knowledge bases listed as skills. "
            "Name one in the message's metadata as skillId, or ask across all of them."
        ),
        skills=skills,
        base=base,
        version=_version(rows),
        secured=secured,
    )
