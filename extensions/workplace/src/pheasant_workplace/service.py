"""The workplace operations, once, for the HTTP routes and the MCP tools alike."""

from __future__ import annotations

from typing import Any

from pheasant.security.authorization import PermissionDenied, allowed
from pheasant.security.identity import WORKPLACE_LINK, current_identity
from pheasant.services.errors import InvalidRequest, ServiceError
from pheasant_workplace import slack, store, teams


class LinkCodeInvalid(ServiceError):
    code = "WORKPLACE_LINK_CODE_INVALID"
    status = 404
    retryable = False


def actor() -> str:
    identity = current_identity()
    return identity.principal if identity else "local"


def is_admin() -> bool:
    return allowed("security.manage")


def _platform(value: str) -> str:
    value = str(value or "").strip().lower()
    if value not in store.PLATFORMS:
        raise InvalidRequest(f"platform must be one of {', '.join(store.PLATFORMS)}")
    return value


def _names(values: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(v).strip() for v in values or () if str(v).strip()))


# --- status and settings ----------------------------------------------------


def status(services: Any, base_url: str = "") -> dict[str, Any]:
    from pheasant_workplace.conversation import public_url

    base = public_url(services) or base_url.rstrip("/")
    return {
        "settings": store.settings(services),
        "slack": {
            "configured": slack.configured(),
            "events_url": f"{base}/workplace/slack/events" if base else "/workplace/slack/events",
        },
        "teams": {
            "configured": teams.configured(),
            "messaging_url": (
                f"{base}/workplace/teams/messages" if base else "/workplace/teams/messages"
            ),
        },
        "bindings": len(store.bindings(services)),
        "links": len(store.links(services)),
    }


def update_settings(services: Any, changes: dict[str, Any]) -> dict[str, Any]:
    current = store.settings(services)
    unknown = sorted(set(changes) - set(store.DEFAULT_SETTINGS))
    if unknown:
        raise InvalidRequest(f"unknown workplace setting: {', '.join(unknown)}")
    if "unbound_channels" in changes and changes["unbound_channels"] not in ("refuse", "allow"):
        raise InvalidRequest("unbound_channels must be refuse or allow")
    if "public_url" in changes:
        url = str(changes["public_url"] or "").strip().rstrip("/")
        if url and not url.startswith(("https://", "http://")):
            raise InvalidRequest("public_url must start with https://")
        changes = {**changes, "public_url": url}
    if "save_source" in changes and not str(changes["save_source"] or "").strip():
        raise InvalidRequest("save_source cannot be empty")
    merged = {
        **current,
        **changes,
        "direct_messages": bool(changes.get("direct_messages", current["direct_messages"])),
    }
    store.save_settings(services, merged, actor())
    return store.settings(services)


# --- channel bindings -------------------------------------------------------


def list_bindings(services: Any) -> dict[str, Any]:
    return {"bindings": [b.as_dict() for b in store.bindings(services)]}


def bind_channel(
    services: Any,
    platform: str,
    channel_id: str,
    *,
    label: str = "",
    knowledge_base: str | None = None,
    sources: list[str] | None = None,
    save_source: str | None = None,
) -> dict[str, Any]:
    """Connect a chat channel to a knowledge base, optionally limited to some of its sources."""

    channel_id = str(channel_id or "").strip()
    if not channel_id:
        raise InvalidRequest("channel_id is required")
    if knowledge_base:
        # Refuses a knowledge base this region does not hold.
        services.knowledge_base(knowledge_base)
    binding = store.Binding(
        platform=_platform(platform),
        channel_id=channel_id,
        label=str(label or "").strip()[:200],
        knowledge_base=knowledge_base or None,
        sources=_names(sources),
        save_source=(str(save_source).strip() or None) if save_source else None,
        created_by=actor(),
        updated_at=store.now_iso(),
    )
    store.put_binding(services, binding)
    return {"binding": binding.as_dict()}


def unbind_channel(services: Any, platform: str, channel_id: str) -> dict[str, Any]:
    return {"removed": store.delete_binding(services, _platform(platform), channel_id)}


# --- linking a chat account to a person -------------------------------------


def describe_code(services: Any, code: str) -> dict[str, Any]:
    found = store.peek_code(services, code)
    if found is None:
        raise LinkCodeInvalid(
            "That link code is not valid or has expired. Ask the bot for a new one."
        )
    return {
        "platform": found["platform"],
        "team_id": found["team_id"],
        "user_id": found["user_id"],
        "user_name": found["user_name"],
        "you": actor(),
    }


def _snapshot() -> tuple[str, dict[str, Any]]:
    identity = current_identity()
    if identity is None:
        # An open region: everyone who reaches it is its admin, so is a link.
        return "local", {"method": WORKPLACE_LINK, "display_name": "local", "roles": ["Admin"]}
    method = WORKPLACE_LINK if identity.is_person else identity.method
    return identity.principal, {
        "method": method,
        "display_name": identity.display_name,
        "subject": identity.subject,
        "roles": list(identity.roles),
        "tenant_id": identity.tenant_id,
        "permissions": list(identity.permissions) if identity.permissions is not None else None,
    }


def claim_code(services: Any, code: str) -> dict[str, Any]:
    """Link the chat account a code was issued to with the person claiming it.

    The code arrived privately in that chat account, and the claimer is signed
    in here: together they say that the two are one person. Spending the code
    is the claim, so it works once.
    """

    found = store.take_code(services, code)
    if found is None:
        raise LinkCodeInvalid(
            "That link code is not valid or has expired. Ask the bot for a new one."
        )
    principal, identity = _snapshot()
    link = store.Link(
        platform=found["platform"],
        team_id=found["team_id"],
        user_id=found["user_id"],
        principal=principal,
        identity=identity,
        user_name=found["user_name"],
        created_by=principal,
        created_at=store.now_iso(),
    )
    store.put_link(services, link)
    if not any(d["platform"] == link.platform for d in store.delivery(services, principal)):
        store.put_delivery(
            services, principal, link.platform, link.team_id, link.user_id, list(store.KINDS)
        )
    return {"link": link.as_dict()}


def list_links(services: Any, everyone: bool = False) -> dict[str, Any]:
    if everyone and not is_admin():
        raise PermissionDenied("listing everyone's chat links needs security.manage")
    found = store.links(services, None if everyone else actor())
    return {"links": [link.as_dict() for link in found]}


def unlink(services: Any, platform: str, team_id: str, user_id: str) -> dict[str, Any]:
    platform = _platform(platform)
    existing = store.link(services, platform, team_id, user_id)
    if existing is None:
        return {"removed": False}
    if existing.principal != actor() and not is_admin():
        raise PermissionDenied("you can remove only your own chat links")
    store.delete_link(services, platform, team_id, user_id)
    return {"removed": True}


# --- where notices go -------------------------------------------------------


def get_delivery(services: Any) -> dict[str, Any]:
    who = actor()
    return {
        "principal": who,
        "kinds": list(store.KINDS),
        "destinations": store.delivery(services, who),
        "linked": [link.as_dict() for link in store.links(services, who)],
        "recent": store.recent_deliveries(services, who),
    }


def set_delivery(
    services: Any,
    platform: str,
    *,
    kinds: list[str] | None = None,
    quiet_start: str | None = None,
    quiet_end: str | None = None,
    tz: str | None = None,
) -> dict[str, Any]:
    """Choose which notices reach one of your linked chat accounts (empty ``kinds``: none)."""

    from datetime import time as clock
    from zoneinfo import ZoneInfo

    platform = _platform(platform)
    who = actor()
    account = next((link for link in store.links(services, who) if link.platform == platform), None)
    if account is None:
        raise InvalidRequest(
            f"link your {platform} account first: message the bot and follow its link"
        )
    chosen = list(store.KINDS) if kinds is None else list(dict.fromkeys(kinds))
    bad = sorted(set(chosen) - set(store.KINDS))
    if bad:
        raise InvalidRequest(f"unknown notice kind: {', '.join(bad)}")
    for value in (quiet_start, quiet_end):
        if value:
            try:
                clock.fromisoformat(value)
            except ValueError as exc:
                raise InvalidRequest("quiet hours are HH:MM") from exc
    if tz:
        try:
            ZoneInfo(tz)
        except Exception as exc:  # noqa: BLE001 - any failure is an unknown zone
            raise InvalidRequest(f"unknown time zone: {tz}") from exc
    store.put_delivery(
        services,
        who,
        platform,
        account.team_id,
        account.user_id,
        chosen,
        quiet_start or None,
        quiet_end or None,
        tz or None,
    )
    return get_delivery(services)
