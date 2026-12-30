from __future__ import annotations

import json
from typing import Any

from pheasant.services import action_sets as service
from pheasant.services import agent_runs, kb_scope
from pheasant.services.errors import InvalidRequest

TOOL = "action_sets"
WAIT_SECONDS = 30.0
DOES = (
    "Steps kept by name. action: list, read, run, save, edit, share, put_away, bring_back. run "
    'fills blanks from page (gtm/company/acme) or values ({"company": "acme"}). While waiting, a '
    "person presses at link; run again with run=its id. save, edit: fields name, about, steps, "
    "from_list, version (as read). share without knowledge_base makes it private."
)
FIELDS = frozenset({"name", "about", "steps", "from_list", "version"})


def _given(fields: dict[str, Any] | None) -> dict[str, Any]:
    given = dict(fields or {})
    if unknown := sorted(set(given) - FIELDS):
        raise InvalidRequest(
            f"fields takes {', '.join(sorted(FIELDS))}, and not {', '.join(unknown)}."
        )
    return given


def _save(services: Any, given: dict[str, Any]) -> dict[str, Any]:
    name, about = str(given.get("name") or ""), str(given.get("about") or "")
    if given.get("from_list"):
        return service.from_list(services, str(given["from_list"]), name, about)
    return service.save(services, service.Draft(name, tuple(given.get("steps") or ()), about))


def _edit(services: Any, named: str, given: dict[str, Any]) -> dict[str, Any]:
    given.pop("from_list", None)
    return service.edit(services, named, **given)


def register(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    @mcp.tool(description=DOES)
    @anticipated
    def action_sets(
        action: str = "list",
        set: str = "",
        page: str = "",
        values: dict[str, Any] = {},  # noqa: B006
        fields: dict[str, Any] = {},  # noqa: B006
        knowledge_base: str = "",
        run: str = "",
    ) -> dict:
        if action == "run":
            here = knowledge_base or kb_scope.requested()
            more = {"page": page or None, "set": set, "values": values or None}
            where = {"scope": "workspace", "knowledge_base": here, "channel": "mcp"}
            found = {"id": run} if run else agent_runs.start(services, "", **where, **more)
            return agent_runs.follow(services, str(found["id"]), WAIT_SECONDS)
        does = {
            "list": lambda: service.listing(services),
            "read": lambda: service.read(services, set),
            "save": lambda: _save(services, _given(fields)),
            "edit": lambda: _edit(services, set, _given(fields)),
            "share": lambda: service.share(services, set, knowledge_base or None),
            "put_away": lambda: service.put_away(services, set),
            "bring_back": lambda: service.bring_back(services, set),
        }
        if action not in does:
            raise InvalidRequest(f"action is run, {', '.join(does)}.")
        return does[action]()

    _serve_prompts(mcp, services)


def _prompt_name(slug: str) -> str:
    return f"set-{slug}"


def _offered(services: Any) -> list[dict[str, Any]]:
    from pheasant.mcp_server import profiles

    if profiles.active() not in (None, profiles.ME):
        return []
    try:
        return [one for one in service.listing(services)["sets"] if not one["problem"]]
    except Exception:  # noqa: BLE001 - a caller with no rights here still lists the other prompts
        return []


def _serve_prompts(mcp: Any, services: Any) -> None:
    from mcp.types import GetPromptResult, Prompt, PromptArgument, PromptMessage, TextContent

    listed, got = mcp.list_prompts, mcp.get_prompt

    async def list_prompts() -> list[Any]:
        return [
            *await listed(),
            *(
                Prompt(
                    name=_prompt_name(one["slug"]),
                    title=one["name"],
                    description=one["about"] or f"Run the set {one['name']}",
                    arguments=[
                        PromptArgument(
                            name=blank["name"], description=blank["label"], required=True
                        )
                        for blank in one["blanks"]
                        if blank["from"] == "page"
                    ],
                )
                for one in _offered(services)
            ),
        ]

    async def get_prompt(name: str, arguments: Any = None, *more: Any, **also: Any) -> Any:
        held = next((one for one in _offered(services) if _prompt_name(one["slug"]) == name), None)
        if held is None:
            return await got(name, arguments, *more, **also)
        values = json.dumps(dict(arguments or {}), ensure_ascii=False)
        text = (
            f"Run my pheasant set “{held['name']}”: call {TOOL} with action=run, "
            f"set={held['slug']} and values={values}. Show me every step it lists. If it waits, "
            "give me its link and do not press anything for me."
        )
        said = PromptMessage(role="user", content=TextContent(type="text", text=text))
        return GetPromptResult(description=held["about"] or held["name"], messages=[said])

    mcp.list_prompts = list_prompts
    mcp.get_prompt = get_prompt
