from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pheasant.security import extension_clients
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, ingestion
from pheasant.services.errors import ServiceError
from pheasant_capture import browser_pages, trail
from pheasant_capture.service import _principal

SAVED_ORIGINS = ("capture", "added")
OBTAIN = (
    "There is no store listing. The extension is built from a checkout of the pheasant "
    "repository and loaded unpacked."
)
BUILD = (
    ("Install the build tools, once", "npm --prefix ui ci"),
    ("Build the extension", "node extensions/capture/browser/build.mjs"),
)
LOAD = (
    "In Chrome or Edge open chrome://extensions, turn on Developer mode, choose Load unpacked "
    "and pick extensions/capture/browser/dist/chromium. In Firefox open about:debugging, choose "
    "Load Temporary Add-on and pick extensions/capture/browser/dist/firefox/manifest.json. Then "
    "open the extension, enter the region address and sign in."
)
NO_BROWSING = (
    "The browser extension does not report the pages you only browse, so switching on browser "
    "collection keeps nothing yet. Work folders and agent reads do reach the trail."
)


def _signed_in() -> bool:
    identity = current_identity()
    if identity is None:
        return True
    return identity.is_person and identity.method in extension_clients.PERSON_METHODS


def _region(context: ServiceContext, region_url: str) -> str:
    public = str(context.config.security.entra.public_url or "") or region_url
    return public.rstrip("/")


def _credentials(context: ServiceContext, principal: str) -> dict[str, Any]:
    known = set(extension_clients.configured(context.config.security.entra))
    rows = context.state.rows(
        "SELECT kind, client_id, created_at, last_used_at FROM auth_tokens"
        " WHERE lower(principal)=? AND revoked_at IS NULL"
        " AND (expires_at IS NULL OR expires_at > ?)"
        " AND kind IN ('oauth_access','oauth_refresh','personal')",
        (principal, datetime.now(UTC).isoformat()),
    )
    seen: dict[str, str] = {}
    for row in rows:
        client = str(row["client_id"] or "")
        who = "extension" if client in known else "agent"
        at = str(row["last_used_at"] or row["created_at"] or "")
        seen[who] = max(seen.get(who, ""), at)
    return seen


def _captures(context: ServiceContext, principal: str) -> dict[str, Any]:
    marks = ",".join("?" for _ in SAVED_ORIGINS)
    rows = context.state.rows(
        "SELECT title, url, captured_at, COUNT(*) OVER () AS n FROM capture_items"
        f" WHERE principal=? AND deleted_at IS NULL AND origin IN ({marks})"
        " ORDER BY updated_at DESC LIMIT 1",
        (principal, *SAVED_ORIGINS),
    )
    if not rows:
        return {"count": 0, "last": None}
    row = rows[0]
    return {
        "count": int(row["n"]),
        "last": {
            "title": str(row["title"] or row["url"]),
            "url": str(row["url"]),
            "at": str(row["captured_at"]),
        },
    }


def _trail(context: ServiceContext, principal: str) -> dict[str, Any]:
    settings = trail._settings(context, principal)
    marks = ",".join("?" for _ in trail.AGENT_KINDS)
    rows = context.state.rows(
        "SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE decision='kept') AS kept, MAX(at) AS last"
        f" FROM trail_events WHERE principal=? AND kind NOT IN ({marks})",
        (principal, *trail.AGENT_KINDS),
    )
    on = sorted(name for name, value in settings["collectors"].items() if value)
    return {
        "collecting": on,
        "on": bool(on) and not settings["paused"],
        "paused": bool(settings["paused"]),
        "events": int(rows[0]["n"] or 0),
        "kept": int(rows[0]["kept"] or 0),
        "last_at": trail._iso(rows[0]["last"]),
        "limit": NO_BROWSING,
    }


def _agents(context: ServiceContext, principal: str) -> dict[str, Any]:
    rows = context.state.rows(
        "SELECT agent, tool, query_text, url, at, COUNT(*) OVER () AS n FROM trail_events"
        " WHERE principal=? AND kind IN ('agent_search','agent_fetch')"
        " AND coalesce(agent,'') <> 'gtm' ORDER BY at DESC LIMIT 1",
        (principal,),
    )
    if not rows:
        return {"searches": 0, "last": None}
    row = rows[0]
    return {
        "searches": int(row["n"]),
        "last": {
            "query": str(row["query_text"] or row["url"] or ""),
            "agent": str(row["agent"] or "agent"),
            "tool": str(row["tool"] or ""),
            "at": trail._iso(row["at"]),
        },
    }


def _saves_to(context: ServiceContext) -> tuple[str | None, str | None]:
    try:
        return ingestion.resolve_write_kb(context, None), None
    except PermissionDenied:
        return None, (
            "you can read this knowledge base but not add to it. Make a private knowledge base "
            "of your own your default, or ask for the Contributor role."
        )
    except ServiceError as exc:
        return None, str(exc)


def _step(
    step_id: str,
    area: str,
    title: str,
    *,
    done: bool,
    state: str,
    action: str,
    available: bool = True,
    commands: tuple[tuple[str, str], ...] = (),
    link: str | None = None,
) -> dict[str, Any]:
    return {
        "id": step_id,
        "area": area,
        "title": title,
        "done": done,
        "available": available,
        "state": state,
        "action": action,
        "commands": [{"label": label, "command": command} for label, command in commands],
        "link": link,
    }


def _extension_step(facts: dict[str, Any]) -> dict[str, Any]:
    region, extension = facts["region"], facts["extension"]
    if extension["connected"]:
        state = "Signed in to this region."
    elif not extension["available"]:
        state = extension["unavailable_reason"]
    else:
        state = f"Not signed in from your browser. {OBTAIN}"
    return _step(
        "extension",
        "captures",
        "Connect the browser extension",
        done=extension["connected"],
        available=extension["available"],
        state=state,
        action=(
            LOAD
            if extension["available"]
            else "Save pages with an agent's capture_page tool or with a folder watch instead."
        ),
        commands=(
            (*BUILD, ("Region address to enter", region or "the address of this region"))
            if extension["available"]
            else ()
        ),
    )


def _capture_step(facts: dict[str, Any]) -> dict[str, Any]:
    captures, extension = facts["captures"], facts["extension"]
    if captures["count"]:
        count = captures["count"]
        state = f"{count} saved. Latest: {captures['last']['title']}."
    elif facts["save_problem"]:
        state = f"You cannot save here yet: {facts['save_problem']}"
    else:
        state = f"Nothing saved yet. Pages you save go to {facts['saves_to']}."
    if extension["connected"]:
        action = (
            "Open a page worth keeping, select a passage and press Ctrl+Shift+S, or press "
            "Alt+Shift+F to star the whole page."
        )
    else:
        action = (
            "With the extension connected, select a passage and press Ctrl+Shift+S. Without it, "
            "ask a connected agent to save a page with capture_page."
        )
    return _step(
        "first_capture",
        "captures",
        "Save your first page",
        done=captures["count"] > 0,
        available=facts["saves_to"] is not None,
        state=state,
        action=action,
        link="/captures",
    )


def _trail_step(facts: dict[str, Any]) -> dict[str, Any]:
    held, region = facts["trail"], facts["region"]
    if held["paused"]:
        state = "Paused."
    elif held["on"]:
        names = " and ".join(held["collecting"])
        state = f"On for {names}: {held['events']} seen, {held['kept']} kept."
    else:
        state = "Off. Nothing is collected until you switch it on."
    return _step(
        "trail",
        "trail",
        "Decide what your trail collects",
        done=held["on"],
        state=f"{state} {held['limit']}",
        action=(
            "Optional. Switch on Work folders or Pages my agents read in the Trail settings. For "
            "a folder, also run the watcher on the computer that holds it, from a checkout, with "
            "a personal key in PHEASANT_PERSONAL_KEY."
        ),
        commands=(
            ("Install the watcher, once", "pip install -e . -e ./extensions/capture"),
            (
                "Watch a folder",
                f"pheasant capture watch ./notes --trail --region {region or 'REGION_ADDRESS'}",
            ),
        ),
        link="/trail",
    )


def _agent_step(facts: dict[str, Any]) -> dict[str, Any]:
    agents, region = facts["agents"], facts["region"]
    if agents["searches"]:
        last = agents["last"]
        state = f"{agents['searches']} logged. Latest: {last['query']} ({last['agent']})."
    elif not agents["available"]:
        state = "This region does not serve MCP over HTTP, so an agent cannot connect to it."
    elif agents["signed_in"]:
        state = "An agent or key has signed in, but no search has been logged yet."
    else:
        state = "No agent has logged a search yet."
    return _step(
        "agent",
        "agents",
        "Connect your agent and log its research",
        done=agents["searches"] > 0,
        available=agents["available"],
        state=state,
        action=(
            "Run these from a checkout of the pheasant repository, enter the region address when "
            "asked, then let the agent search the web once. Any other MCP client can connect to "
            f"{region or 'REGION_ADDRESS'}/mcp and call log_agent_search itself."
        ),
        commands=(
            ("Add the plugin's marketplace", "claude plugin marketplace add ./"),
            ("Install the plugin", "claude plugin install pheasant-kb@pheasant"),
            ("Region address to enter", region or "the address of this region"),
        )
        if agents["available"]
        else (),
        link="/agent-research",
    )


def _questions(facts: dict[str, Any]) -> list[dict[str, Any]]:
    captures, agents = facts["captures"], facts["agents"]
    saved = captures["last"]["title"] if captures["last"] else None
    asked = agents["last"]["query"] if agents["last"] else None
    return [
        {
            "area": "captures",
            "where": "ask",
            "ready": saved is not None,
            "text": f'What are the main points of "{saved}", the page I saved?'
            if saved
            else "What do the pages I saved say about our pricing?",
        },
        {
            "area": "captures",
            "where": "ask",
            "ready": saved is not None,
            "text": f'Where do my other sources agree or disagree with "{saved}"?'
            if saved
            else "Where do the pages I saved disagree with our own documents?",
        },
        {
            "area": "trail",
            "where": "ask",
            "ready": facts["trail"]["kept"] > 0,
            "text": "What do the pages kept from my trail say about our plans?",
        },
        {
            "area": "agents",
            "where": "agent",
            "ready": asked is not None,
            "text": f'Before you search the web, what did we already find about "{asked}"?'
            if asked
            else "Before you search the web, check what we already searched on this topic.",
        },
        {
            "area": "agents",
            "where": "agent",
            "ready": agents["available"],
            "text": "Add the page you just relied on to my knowledge base.",
        },
    ]


def capture_guide(context: ServiceContext, *, region_url: str = "") -> dict[str, Any]:
    require_permission("knowledge.use")
    settings = context.config.security.entra
    region = _region(context, region_url)
    clients = extension_clients.configured(settings)
    ready = bool(settings.enabled and clients)
    extension: dict[str, Any] = {
        "available": ready,
        "connected": False,
        "last_used_at": None,
        "store_listing": None,
        "obtain": OBTAIN,
        "unavailable_reason": None
        if ready
        else "The extension signs in with Microsoft Entra ID, which this region does not use."
        if not settings.enabled
        else "This region lists no browser extension that may sign in.",
    }
    served = bool(dict(context.config.server.mcp.transports).get("streamable_http"))
    agents: dict[str, Any] = {
        "available": served and bool(context.config.server.mcp.enabled),
        "signed_in": False,
        "searches": 0,
        "last": None,
    }
    if not _signed_in():
        return {
            "region": region or None,
            "principal": None,
            "signed_in": False,
            "extension": extension,
            "agents": agents,
            "steps": [
                _step(
                    "sign_in",
                    "captures",
                    "Sign in as yourself",
                    done=False,
                    available=bool(settings.enabled),
                    state="You are using a shared token. Captures, the trail and agent research "
                    "belong to one person, so this region refuses them to a shared token.",
                    action="Sign in with your own account, then come back to this page."
                    if settings.enabled
                    else "Ask the operator to turn on personal sign-in for this region.",
                    link="/auth/login?next=/captures" if settings.enabled else None,
                )
            ],
            "next": "sign_in",
            "used": False,
            "questions": [],
            "unread_pages": _unread(context),
        }
    principal = _principal()
    held = _credentials(context, principal)
    extension |= {"connected": "extension" in held, "last_used_at": held.get("extension")}
    agents |= {"signed_in": "agent" in held, **_agents(context, principal)}
    saves_to, problem = _saves_to(context)
    facts: dict[str, Any] = {
        "region": region or None,
        "principal": principal,
        "signed_in": True,
        "saves_to": saves_to,
        "save_problem": problem,
        "extension": extension,
        "captures": _captures(context, principal),
        "trail": _trail(context, principal),
        "agents": agents,
    }
    steps = [_extension_step(facts), _capture_step(facts), _agent_step(facts), _trail_step(facts)]
    pending = [s["id"] for s in steps if s["available"] and not s["done"]]
    return {
        **facts,
        "steps": steps,
        "next": pending[0] if pending else None,
        "used": bool(facts["captures"]["count"] or agents["searches"] or facts["trail"]["events"]),
        "questions": _questions(facts),
        "unread_pages": _unread(context),
    }


def _unread(context: ServiceContext) -> list[dict[str, Any]]:
    found = browser_pages.groups(context, statuses=("open", *browser_pages.SET_ASIDE))
    return [
        {
            "source": group["source"],
            "pages": group["pages"],
            "sites": group["site_count"],
            "why": group["why"],
            "waiting": sum(s["pages"] for s in group["sites"] if s["status"] == "open"),
            "can_dismiss": group["can_dismiss"],
        }
        for group in found
    ]
