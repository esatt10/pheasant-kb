from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pheasant.config.sharing import SHARING_CHOICES
from pheasant.security.authorization import PermissionDenied, allowed, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import InvalidRequest, SourceNotFound

PACK = "pack"
SERVE = "serve"
_ALWAYS = {
    "live": "a live source is asked at question time, so only its name and type travel",
    "memory": "agent records stay in the workspace that wrote them",
}
_BY_CONNECTION = frozenset({"gdrive", "sharepoint", "exa_webset"})
_LOCAL_SUFFIXES = (".local", ".internal", ".lan", ".intranet", ".corp", ".home")


@dataclass(frozen=True)
class Rule:
    allowed: bool
    reason: str
    decided_by: str
    changeable: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "decided_by": self.decided_by,
            "changeable": self.changeable,
        }


def _config(row: dict[str, Any]) -> dict[str, Any]:
    held = row.get("config")
    if isinstance(held, dict):
        return held
    try:
        found = json.loads(row.get("config_json") or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def public_address(url: Any) -> bool:
    try:
        parts = urlsplit(str(url or ""))
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith(_LOCAL_SUFFIXES)


def _behind_login(source_type: str, config: dict[str, Any]) -> str | None:
    connector = config.get("connector") or {}
    if (
        source_type in _BY_CONNECTION
        or connector.get("connection")
        or connector.get("api_key_env")
        or connector.get("headers")
    ):
        return "it is read through a connection, so its owner decides"
    clone = str((config.get("repo") or {}).get("clone_url") or "")
    if clone and not public_address(clone):
        return "its repository needs a sign-in, so its owner decides"
    addresses = [str(url) for url in config.get("urls") or []]
    if any(not public_address(url) for url in addresses):
        return "some of its pages are not public, so its owner decides"
    return None


def rule_for(row: dict[str, Any], way: str) -> Rule:
    source_type = str(row.get("type") or "")
    config = _config(row)
    if source_type in _ALWAYS:
        return Rule(False, _ALWAYS[source_type], "pheasant", changeable=False)
    if (config.get("pack") or {}).get("digest"):
        terms = config["pack"].get("terms") or {}
        if not terms.get("onward"):
            return Rule(
                False,
                "it was opened from a pack whose publisher does not allow passing it on",
                "publisher",
                changeable=False,
            )
    choice = str((config.get("sharing") or {}).get(way) or "auto")
    if choice != "auto":
        word = "allowed" if choice == "yes" else "turned off"
        return Rule(choice == "yes", f"{word} in the source's settings", "owner")
    held_back = _behind_login(source_type, config) if way == PACK else None
    if held_back:
        return Rule(False, held_back, "default")
    return Rule(True, "allowed by default for this kind of source", "default")


def source_sharing(row: dict[str, Any]) -> dict[str, Any]:
    chosen = _config(row).get("sharing") or {}
    return {
        way: {"setting": str(chosen.get(way) or "auto"), **rule_for(row, way).as_dict()}
        for way in (PACK, SERVE)
    }


def set_sharing(
    context: ServiceContext,
    name: str,
    *,
    pack: str | None = None,
    serve: str | None = None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("sources.manage")
    row = context.state.get_source(name) if name else None
    if not row or str(row.get("name") or "").startswith("__"):
        raise SourceNotFound(name)
    kb_id = context.knowledge_base(knowledge_base)
    source = str(row["name"])
    kb_scope.require_source(context, kb_id, source)
    wanted = {key: value for key, value in ((PACK, pack), (SERVE, serve)) if value is not None}
    if not wanted:
        raise InvalidRequest("send pack or serve")
    for way, value in wanted.items():
        if value not in SHARING_CHOICES:
            raise InvalidRequest(f"{way} is one of {', '.join(SHARING_CHOICES)}; got {value!r}")
        rule = rule_for(row, way)
        if value == "yes" and not rule.changeable:
            raise InvalidRequest(f"{source} cannot be shared: {rule.reason}")
    _require_owner(context, source)
    payload = _config(row)
    before = dict(payload.get("sharing") or {})
    payload["sharing"] = {**before, **wanted}
    from pheasant.registry.source_registry import SourceRegistry

    SourceRegistry(context.config, context.state).install(payload)
    audit.record(
        context.state,
        "source.sharing_set",
        "source",
        source,
        knowledge_base=kb_id,
        details={"before": before, "after": payload["sharing"]},
    )
    return {"source": source, "sharing": source_sharing(context.state.get_source(source))}


def _require_owner(context: ServiceContext, source: str) -> None:
    from pheasant.registry import source_owners

    identity = current_identity()
    who = identity.principal if identity is not None and identity.principal else None
    owner = source_owners.get(context.state, source)
    if owner and who and str(owner["owner"]).lower() != who.lower():
        if not allowed("security.manage"):
            raise PermissionDenied("security.manage")


def source_rows(context: ServiceContext, kb_id: str) -> list[dict[str, Any]]:
    from pheasant.registry.kb_names import owner_of

    configured = context.config.knowledge_base_id
    rows = context.state.rows(
        "SELECT s.name, s.type, s.config_json FROM sources s WHERE NOT EXISTS "
        "(SELECT 1 FROM removed_sources r WHERE r.source_id=s.id) ORDER BY s.name"
    )
    return [
        dict(row)
        for row in rows
        if not str(row["name"]).startswith("__") and owner_of(str(row["name"]), configured) == kb_id
    ]


def describe_cut(context: ServiceContext, cut: Any) -> dict[str, Any]:
    from pheasant.registry.kb_names import owner_of

    names = sorted(cut.allowed_sources)
    clause, params = context.state.dialect.in_clause("name", names or [""])
    rows = context.state.rows(
        f"SELECT name, type, config_json FROM sources WHERE {clause} ORDER BY name", tuple(params)
    )
    gone = list(cut.unavailable)
    return {
        "status": "partial" if gone else "ready",
        "parts": [
            {
                "source": str(row["name"]),
                "knowledge_base": owner_of(str(row["name"]), context.config.knowledge_base_id),
                "type": row["type"],
                "sharing": source_sharing(dict(row)),
            }
            for row in rows
        ],
        **({"unavailable": gone} if gone else {}),
        "next": {
            "action": f"bring back {', '.join(gone)}, or remove it from this selection",
            "who": "whoever manages those knowledge bases",
        }
        if gone
        else None,
    }


def describe(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.services import pack_attach, pack_open

    parts = [
        {
            "source": str(row["name"]),
            "type": row["type"],
            "sharing": source_sharing(row),
            **(
                {"copy": pack_attach.describe(context, str(row["name"]))}
                if (_config(row).get("pack") or {}).get("digest")
                else {}
            ),
        }
        for row in source_rows(context, kb_id)
    ]

    opened = pack_open.state(context, kb_id)
    return {
        "status": opened["status"] if opened else "ready",
        "parts": parts,
        **({"pack": opened} if opened else {}),
        "next": opened["next"] if opened else None,
    }
