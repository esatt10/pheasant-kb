from __future__ import annotations

import json
from typing import Any, Literal

from pheasant.services import action_sets as service
from pheasant.services import agent_runs, kb_scope

TOOL = "action_sets"
DOES = (
    "Steps the person keeps and runs by name. list shows theirs, those shared with them and the "
    "ready ones; read one with its versions. run gets one ready with no AI model: its blanks come "
    'from page, such as gtm/company/acme, or values, such as {"company": "acme"}. It returns a run '
    "like ask_my_agent: state waiting means a person must press the approval at link; follow it by "
    "calling run again with run set to its id. save keeps steps, each do and its fields, or "
    "from_list, the list of a run. edit needs the version you read. share lets everyone who can "
    "open knowledge_base run it with their own rights; without one it is private again."
)


def register(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    @mcp.tool(description=DOES)
    @anticipated
    def action_sets(
        do: Literal[
            "list", "read", "run", "save", "edit", "share", "put_away", "bring_back"
        ] = "list",
        set: str | None = None,
        run: str | None = None,
        page: str | None = None,
        values: dict[str, Any] | None = None,
        name: str | None = None,
        about: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        from_list: str | None = None,
        version: int | None = None,
        knowledge_base: str | None = None,
        session: str | None = None,
        wait: float = 30,
    ) -> dict:
        if do == "list":
            return service.listing(services)
        if do == "save":
            if from_list:
                return service.from_list(services, from_list, name or "", about or "")
            draft = service.Draft(name or "", tuple(steps or ()), about or "")
            return service.save(services, draft)
        if do == "run":
            here = knowledge_base or kb_scope.requested()
            found = (
                {"id": run}
                if run
                else agent_runs.start(
                    services,
                    "",
                    session=session,
                    scope="workspace",
                    knowledge_base=here,
                    channel="mcp",
                    page=page,
                    set=set or "",
                    values=values,
                )
            )
            return agent_runs.follow(services, str(found["id"]), wait)
        named = set or ""
        if do == "read":
            return service.read(services, named)
        if do == "edit":
            return service.edit(
                services, named, version=version, name=name, about=about, steps=steps
            )
        if do == "share":
            return service.share(services, named, knowledge_base)
        does = service.put_away if do == "put_away" else service.bring_back
        return does(services, named)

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
            f"Run my pheasant set “{held['name']}”: call {TOOL} with do=run, "
            f"set={held['slug']} and values={values}. Show me every step it lists. If it waits, "
            "give me its link and do not press anything for me."
        )
        said = PromptMessage(role="user", content=TextContent(type="text", text=text))
        return GetPromptResult(description=held["about"] or held["name"], messages=[said])

    mcp.list_prompts = list_prompts
    mcp.get_prompt = get_prompt
