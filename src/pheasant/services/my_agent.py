from __future__ import annotations

import re
import secrets
from typing import Any

from pheasant.a2a import protocol as p
from pheasant.persistence import agent_runs as store
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, acting, agent_settings, approvals, audit
from pheasant.services.errors import OwnAddressOff, OwnToolsOff, PersonNeeded

PREFIX = "me-"
ADDRESS = re.compile(r"me-[0-9a-f]{24}")
SKILLS = [
    {
        "id": "ask",
        "name": "Ask or tell",
        "description": (
            "Say it in words, as in the Agent tab. It answers, looks things up and prepares "
            "changes with your rights. What needs your approval comes back as input-required "
            "with a link that only you, signed in, can press."
        ),
        "tags": ["agent"],
        "examples": ["Which sources failed this week?", "Add https://example.com/docs to Q3"],
        "inputModes": ["text/plain", "application/json"],
        "outputModes": ["text/markdown", "application/json"],
    },
    {
        "id": "command",
        "name": "Run an exact command",
        "description": (
            "Send a data part. commands lists what you may run, or tells what one takes. command "
            "with arguments runs it with your rights. Deleting, reaching other people and "
            "spending come back as input-required with a link that only you, signed in, can press."
        ),
        "tags": ["agent", "command"],
        "examples": [
            '{"commands": "source"}',
            '{"command": "add_source", "arguments": '
            '{"target": "https://example.com/docs", "knowledge_base": "q3"}}',
        ],
        "inputModes": ["application/json"],
        "outputModes": ["text/markdown", "application/json"],
    },
]


def _offered(context: ServiceContext) -> bool:
    return bool(agent_settings.rules(context).own_agent_addresses)


def tools_on(context: ServiceContext) -> bool:
    return bool(agent_settings.rules(context).own_agent_tools)


def require_tools(context: ServiceContext) -> None:
    if not tools_on(context):
        raise OwnToolsOff()


def address(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = store.address_of(context.state, acting.person(None))
    on = bool(held and held["enabled"]) and _offered(context)
    return {
        "enabled": on,
        "offered": _offered(context),
        "address": f"/a2a/{held['address']}" if on and held else None,
        "card": f"/a2a/{held['address']}/.well-known/agent-card.json" if on and held else None,
        "mcp": "/mcp/me" if tools_on(context) else None,
    }


def set_address(context: ServiceContext, enabled: bool) -> dict[str, Any]:
    require_permission("knowledge.use")
    if not approvals.by_a_person():
        raise PersonNeeded()
    if enabled and not _offered(context):
        raise OwnAddressOff()
    who = acting.person(None)
    store.set_address(context.state, who, PREFIX + secrets.token_hex(12), enabled)
    audit.record(
        context.state, "agent.address_on" if enabled else "agent.address_off", "agent", who
    )
    return address(context)


def serves(context: ServiceContext, endpoint: str) -> dict[str, Any] | None:
    if not ADDRESS.fullmatch(endpoint) or not _offered(context):
        return None
    held = store.address_of(context.state, acting.person(None))
    if held is None or not held["enabled"] or held["address"] != endpoint:
        return None
    return {
        "knowledge_base": context.config.knowledge_base_id,
        "name": "Your pheasant agent",
        "description": "Your own agent, with your rights. Nobody else finds this address.",
        "skills": [*SKILLS, *_set_skills(context)],
        "version": "1.0.0",
    }


def _set_skills(context: ServiceContext) -> list[dict[str, Any]]:
    from pheasant.services import action_sets

    return [
        {
            "id": f"set:{one['slug']}",
            "name": one["name"],
            "description": " ".join(
                filter(
                    None,
                    (
                        one["about"],
                        'Send {"set": "' + one["slug"] + '"} with page or values for its item, '
                        "or say Run " + one["name"] + ". It comes back as input-required with a "
                        "link that only you can press.",
                    ),
                )
            ),
            "tags": ["set"],
            "examples": [f"Run {one['name']}"],
            "inputModes": ["text/plain", "application/json"],
            "outputModes": ["text/markdown", "application/json"],
        }
        for one in action_sets.on_card(context)
    ]


class MyAgent:
    working = "Working on it"

    def serves(self, context: ServiceContext, endpoint: str) -> dict[str, Any] | None:
        return serves(context, endpoint)

    def structured(self, message: p.Incoming) -> dict[str, Any] | None:
        text = message.text.strip()
        for part in message.message.get("parts") or ():
            data = part.get("data") if isinstance(part, dict) else None
            if isinstance(data, dict):
                return {"view": "reply", "context": message.context_id, **data}
        return {"view": "reply", "context": message.context_id, "text": text} if text else None

    def refusal(self, message: p.Incoming) -> str | None:
        return None

    def read(self, context: ServiceContext, asked: dict[str, Any]) -> dict[str, Any]:
        from pheasant.services import agent_commands, agent_talk

        if asked.get("approval"):
            held = approvals.read(context, str(asked["approval"]))
            says = (held["result"] or {}).get("says") or f"{held['title']}: {held['state']}"
            return {"text": says, "approval": held}
        if asked.get("commands"):
            return agent_commands.listing(context, asked["commands"])
        if "command" in asked:
            return agent_commands.run(context, asked)
        reply = agent_talk.reply(
            context,
            agent_talk.Say(
                text=str(asked.get("text") or asked.get("question") or ""),
                channel="a2a",
                conversation=asked.get("session"),
                by_agent=True,
                scope=asked.get("scope") or "workspace",
                knowledge_base=asked.get("knowledge_base"),
                page=asked.get("page"),
                set=str(asked["set"]).removeprefix("set:") if asked.get("set") else None,
                values=asked.get("values") or {},
            ),
        )
        return reply

    def pending(self, found: dict[str, Any]) -> str | None:
        waiting = [one for one in found.get("parts") or () if one.get("link")]
        if not waiting:
            return None
        lines = [found["text"]]
        lines += [
            f"Open {one['link']} to approve “{one.get('list_title') or one['title']}”."
            for one in waiting
        ]
        return "\n\n".join(lines)


AGENT = MyAgent()
