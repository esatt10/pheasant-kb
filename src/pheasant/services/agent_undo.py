from __future__ import annotations

import json
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.services import ServiceContext, agent_adding, deleting, manage_more
from pheasant.services.errors import ChangedSince, InvalidRequest

_BASE = {
    words.RENAME: "name",
    words.DESCRIBE: "description",
    words.SHOW_TO: "visibility",
    words.OWNER: "owner",
}
_OPPOSITE = {
    words.JOIN: words.LEAVE,
    words.LEAVE: words.JOIN,
    words.ARCHIVE: words.RESTORE,
}
_SOURCE = (words.PAUSE, words.RESUME, words.SCHEDULE)
_PACE = ("paused", "schedule", "min_interval_seconds")


def _base(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.services import kb_scope

    kb_scope.invalidate()
    return dict(kb_scope.lifecycle_row(context.state, kb_id) or {})


def _pace(context: ServiceContext, source: str) -> dict[str, Any]:
    row = context.state.get_source(source)
    held = json.loads(row["config_json"] or "{}").get("sync") or {} if row is not None else {}
    return {name: held.get(name) for name in _PACE}


def before(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    do = action["do"]
    if do in _BASE:
        kb_id, name = str(action["knowledge_base"]), _BASE[do]
        was = _base(context, kb_id).get(name)
        new = action["person"] if do == words.OWNER else action[name]
        return {"base": kb_id, "field": name, "was": was, "expects": new}
    if do in _OPPOSITE:
        kept = {key: action[key] for key in ("knowledge_base", "person") if key in action}
        return {"action": {"do": _OPPOSITE[do], **kept}}
    if do in _SOURCE:
        source = str(action["source"])
        return {"source": source, "was": _pace(context, source)}
    if do in (words.CREATE, words.COPY):
        from pheasant.services import knowledge_bases

        made = knowledge_bases.slug(str(action["name"]))
        return {"action": {"do": words.ARCHIVE, "knowledge_base": made}}
    if do == words.COMBINE:
        from pheasant.services import knowledge_bases

        return {"virtual": knowledge_bases.slug(str(action["name"]))}
    if (offered := manage_more.offered().get(do)) is not None and offered.back is not None:
        back = offered.back(context, str(action["knowledge_base"]), action)
        return {"action": dict(back)} if back else {}
    return {}


def _base_back(context: ServiceContext, back: dict[str, Any]) -> str:
    from pheasant.services import kb_access, knowledge_bases

    kb_id, name, was = str(back["base"]), back["field"], back["was"]
    if str(_base(context, kb_id).get(name) or "").lower() != str(back["expects"] or "").lower():
        raise ChangedSince(kb_id)
    if name == "owner":
        if not was:
            raise InvalidRequest(f"{kb_id} had no owner before, so there is none to put back.")
        kb_access.set_access(context, kb_id, kb_access.AccessChange(owner=str(was)))
    else:
        request = knowledge_bases.UpdateRequest(**{name: was if was is not None else ""})
        knowledge_bases.update(context, kb_id, request)
    return f"The {name} of {kb_id} is as it was."


def _pace_back(context: ServiceContext, back: dict[str, Any]) -> str:
    from pheasant.registry.kb_names import local_name
    from pheasant.services import manage_hear, sync_pipelines

    source = str(back["source"])
    settings = {name: value for name, value in back["was"].items() if value is not None}
    settings.setdefault("paused", False)
    settings.setdefault("schedule", "auto")
    if back["was"].get("min_interval_seconds") is None:
        settings["min_interval_seconds"] = None
    sync_pipelines.configure(
        context,
        sync_pipelines.PipelineChange(source, manage_hear._owner_of(context, source), settings),
    )
    return f"{local_name(source)} is synced as it was before."


def take_back(context: ServiceContext, held: dict[str, Any]) -> dict[str, Any]:
    from pheasant.services import manage_talk, virtual_kbs

    back = held["undo"]
    if "added" in back:
        return agent_adding.take_back(context, str(held["kb_id"]), back["added"])
    if "approval" in back:
        return deleting.bring_back(context, back["approval"])
    if "base" in back:
        return {"says": _base_back(context, back)}
    if "source" in back:
        return {"says": _pace_back(context, back)}
    if "virtual" in back:
        return {"says": f"{virtual_kbs.remove(context, back['virtual'])['name']} is removed again."}
    action = manage_talk.checked(back["action"])
    if (do := manage_talk._DO.get(action["do"])) is None:
        return {"says": manage_more.run(context, action)["says"]}
    return {"says": do(context, action)["says"]}
