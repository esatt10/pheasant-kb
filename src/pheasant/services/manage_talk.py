from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.registry.kb_names import local_name, qualify
from pheasant.security.authorization import allowed, require_permission
from pheasant.services import ServiceContext, kb_scope, knowledge_bases
from pheasant.services.errors import InvalidRequest, ServiceError

WRITE = "sources.manage"
MOST_NAMED = 8
_FIELDS = {
    words.CREATE: ("name", "days", "visibility", "copy_from", "targets"),
    words.COPY: ("name", "copy_from"),
    words.RENAME: ("knowledge_base", "name"),
    words.DESCRIBE: ("knowledge_base", "description"),
    words.SHOW_TO: ("knowledge_base", "visibility"),
    words.OWNER: ("knowledge_base", "person"),
    words.JOIN: ("knowledge_base", "person"),
    words.LEAVE: ("knowledge_base", "person"),
    words.KEEP: ("knowledge_base", "days"),
    words.ARCHIVE: ("knowledge_base",),
    words.RESTORE: ("knowledge_base",),
    words.REMOVE: ("knowledge_base",),
    words.ADD_SOURCE: ("knowledge_base", "target"),
    words.COPY_SOURCE: ("knowledge_base", "source"),
    words.MOVE_SOURCE: ("knowledge_base", "source"),
    words.REMOVE_SOURCE: ("source",),
    words.SYNC: ("source",),
    words.PAUSE: ("source",),
    words.RESUME: ("source",),
    words.STOP: ("source",),
    words.SCHEDULE: ("source", "hours"),
}
_WHO = {
    "everyone": "Everyone who can use this install",
    "members": "Its members and owner",
    "owner": "Its owner and Admins",
    "private": "Only its owner",
}
EXAMPLES = (
    "Create a knowledge base called Q3 launch for 30 days",
    "Add https://example.com/docs to Q3 launch",
    "Rename Q3 launch to Autumn launch",
    "Archive Q3 launch",
    "Show my knowledge bases",
    "Never used sources",
)


class ActionChanged(ServiceError):
    status = 409
    code = "ACTION_CHANGED"

    def __init__(self) -> None:
        super().__init__("Something changed since this was shown, so nothing was done. Ask again.")


@dataclass
class Card:
    title: str
    confirm: str
    rows: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    danger: bool = False
    state: Any = None


@dataclass(frozen=True)
class Heard:
    managed: words.Managed
    action: dict[str, Any] | None = None
    problem: str | None = None
    options: tuple[str, ...] = ()


def _plain(value: str) -> str:
    return " ".join(value.lower().replace("-", " ").replace("_", " ").split())


def _bases(context: ServiceContext) -> list[dict[str, Any]]:
    held = knowledge_bases.list_all(context)
    return [one for one in held if one["kind"] not in {"served", "composed", "task"}]


def _base(context: ServiceContext, named: str) -> dict[str, Any] | None:
    wanted = _plain(named)
    if wanted.endswith((" knowledge base", " kb")):
        wanted = wanted.removesuffix(" knowledge base").removesuffix(" kb")
    bases = _bases(context)
    if wanted in {"this", "it", "here", "this one"}:
        here = context.knowledge_base(None)
        return next((one for one in bases if one["id"] == here), None)
    exact = [one for one in bases if wanted in (_plain(one["id"]), _plain(one["name"]))]
    return exact[0] if len(exact) == 1 else None


def _sources(context: ServiceContext, kb_id: str) -> list[str]:
    names = kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
    return [name for name in names if not name.startswith("__")]


def _source(context: ServiceContext, kb_id: str, named: str) -> str | None:
    wanted = _plain(named)
    found = [n for n in _sources(context, kb_id) if wanted in (_plain(n), _plain(local_name(n)))]
    return found[0] if len(found) == 1 else None


def hear(context: ServiceContext, text: str) -> Heard | None:
    managed = words.read(text)
    if managed is None:
        return None
    values = dict(managed.values)
    if managed.do == words.KBS:
        return Heard(managed)
    if managed.do == words.USED:
        return _hear_usage(context, managed)
    if managed.do == words.CREATE and not values.get("name"):
        return Heard(
            managed, problem="What should it be called? For example:", options=EXAMPLES[:1]
        )
    here = context.knowledge_base(None)
    if (named := values.pop("kb", None)) is not None:
        base = _base(context, named)
        if base is None:
            return _unknown_base(context, managed, named)
        values["knowledge_base"] = base["id"]
    if (named := values.pop("copy_from", None)) is not None:
        base = _base(context, named)
        if base is None:
            return _unknown_base(context, managed, named, sure=True)
        values["copy_from"] = base["id"]
    if managed.do == words.COPY:
        values["copy_from"] = values.pop("knowledge_base")
    origin = here
    if (named := values.pop("origin", None)) is not None:
        base = _base(context, named)
        if base is None:
            return _unknown_base(context, managed, named)
        origin = base["id"]
    if managed.do == words.REMOVE_SOURCE:
        origin = values.pop("knowledge_base", here)
    if "source" in values:
        source = _source(context, origin, values["source"])
        if source is None:
            sure = managed.said_kind or " source " in f" {text.lower()} "
            return _unknown_source(context, managed, origin, values["source"], sure)
        values["source"] = source
    if managed.do == words.ADD_SOURCE:
        values.setdefault("knowledge_base", here)
    return Heard(managed, action={"do": managed.do, **values})


def _hear_usage(context: ServiceContext, managed: words.Managed) -> Heard | None:
    named = managed.values.get("source")
    if named is None:
        return Heard(managed)
    source = _source(context, context.knowledge_base(None), named)
    if source is None:
        return None
    return Heard(words.Managed(managed.do, managed.said_kind, {**managed.values, "source": source}))


def _unknown_base(
    context: ServiceContext, managed: words.Managed, named: str, sure: bool = False
) -> Heard | None:
    if not (managed.said_kind or sure):
        return None
    names = ", ".join(one["name"] for one in _bases(context)[:MOST_NAMED])
    return Heard(managed, problem=f"I found no knowledge base called “{named}”. You have: {names}.")


def _unknown_source(
    context: ServiceContext, managed: words.Managed, kb_id: str, named: str, sure: bool
) -> Heard | None:
    if not sure:
        return None
    held = [local_name(name) for name in _sources(context, kb_id)][:MOST_NAMED]
    listed = f"It has: {', '.join(held)}." if held else "It has no sources yet."
    return Heard(managed, problem=f"I found no source called “{named}” in {kb_id}. {listed}")


def checked(action: Any) -> dict[str, Any]:
    if not isinstance(action, dict) or action.get("do") not in _FIELDS:
        raise InvalidRequest("that is not something I can do")
    do = str(action["do"])
    extra = sorted(set(action) - {"do", *_FIELDS[do]})
    if extra:
        raise InvalidRequest(f"{do} does not take {', '.join(extra)}")
    kept = {key: action[key] for key in _FIELDS[do] if action.get(key) not in (None, "", [])}
    return {"do": do, **kept}


def _row(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    row = knowledge_bases._require_pooled(context, kb_id)
    knowledge_bases._require_manager(row)
    return row


def _named(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    found = next((one for one in _bases(context) if one["id"] == kb_id), None)
    if found is None:
        raise InvalidRequest(f"There is no knowledge base {kb_id}")
    return found


def _held(kb: dict[str, Any]) -> str:
    sources, documents = int(kb["source_count"] or 0), int(kb["documents"] or 0)
    return (
        f"{sources} {'source' if sources == 1 else 'sources'}, "
        f"{documents:,} {'document' if documents == 1 else 'documents'}"
    )


def _state(kb: dict[str, Any]) -> Any:
    keys = ("id", "name", "lifecycle", "visibility", "owner", "expires_at", "source_count")
    return {key: kb.get(key) for key in keys}


def _create_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    from pheasant.services.errors import KnowledgeBaseExists, KnowledgeBasesDisabled
    from pheasant.services.kb_dependencies import name_taken

    if not context.config.knowledge_bases.enabled:
        raise KnowledgeBasesDisabled()
    name = str(action["name"])
    kb_id = knowledge_bases.slug(name)
    if name_taken(context, kb_id):
        raise KnowledgeBaseExists(kb_id)
    visibility = str(action.get("visibility") or "everyone")
    knowledge_bases.check_visibility(visibility)
    days = action.get("days")
    rows = [
        ("Name", name),
        ("Who can open it", _WHO[visibility]),
        ("Kept", f"{days} days, then archived" if days else "Until you remove it"),
    ]
    warnings, state = [], None
    if action.get("copy_from"):
        kb = _named(context, str(action["copy_from"]))
        state = _state(kb)
        rows.append(("Copies", f"{kb['name']}: {_held(kb)}"))
        warnings.append("Its sources are read and indexed again, which can use paid models.")
    if action.get("targets"):
        rows.append(("Starts with", ", ".join(action["targets"])))
    verb = "Copy" if action["do"] == words.COPY else "Create"
    return Card(f"{verb} a knowledge base", verb, rows, warnings, state=state)


def _kb_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    from pheasant.services import kb_access

    do, kb_id = action["do"], str(action["knowledge_base"])
    row = _row(context, kb_id)
    kb = _named(context, kb_id)
    name, state = kb["name"], _state(kb)
    if do == words.RENAME:
        rows = [("Now", name), ("New", action["name"]), ("Address", f"{kb_id} stays the same")]
        return Card(f"Rename {name}", "Rename", rows, state=state)
    if do == words.DESCRIBE:
        rows = [("Now", kb["description"] or "No description"), ("New", action["description"])]
        return Card(f"Change what {name} says it is", "Change it", rows, state=state)
    if do in (words.SHOW_TO, words.OWNER, words.JOIN, words.LEAVE):
        access = kb_access.access_of(context, kb_id)
        state = {**state, "access": json.loads(json.dumps(access, default=str))}
        if do == words.SHOW_TO:
            knowledge_bases.check_visibility(action["visibility"])
            now = _WHO.get(str(kb["visibility"]), str(kb["visibility"]))
            rows = [("Now", now), ("New", _WHO[action["visibility"]])]
            return Card(f"Change who can open {name}", "Change it", rows, state=state)
        person = action["person"]
        if do == words.OWNER:
            rows = [("Now", kb["owner"] or "Nobody"), ("New", person)]
            return Card(f"Change the owner of {name}", "Change it", rows, state=state)
        joins = do == words.JOIN
        warnings = []
        if joins and kb["visibility"] != "members":
            warnings.append(f"{name} is open to: {_WHO[kb['visibility']].lower()}.")
        title = f"{'Add' if joins else 'Remove'} {person} {'to' if joins else 'from'} {name}"
        return Card(
            title, "Add" if joins else "Remove", [("Knowledge base", name)], warnings, False, state
        )
    if do == words.KEEP:
        days = action.get("days")
        new = f"{days} more days, then archived" if days else "Until you remove it"
        rows = [("Now", kb["expires_at"] or "Until you remove it"), ("New", new)]
        return Card(f"Keep {name}", "Keep it", rows, state=state)
    if do == words.ARCHIVE:
        rows = [("Holds", _held(kb)), ("After", "Not searched and not synced. You can restore it.")]
        return Card(f"Archive {name}", "Archive", rows, state=state)
    if do == words.RESTORE:
        if row["status"] == "active":
            raise InvalidRequest(f"{name} is in use already, so there is nothing to restore.")
        rows = [("Holds", _held(kb)), ("Now", row["status"].replace("_", " "))]
        return Card(f"Restore {name}", "Restore", rows, state=state)
    if row["status"] == "purge_scheduled":
        raise InvalidRequest(f"{name} is already being removed, on {row['purge_after']}.")
    impact = knowledge_bases.removal_impact(context, kb_id)
    hours = int(context.config.knowledge_bases.purge_grace_hours)
    rows = [
        ("Holds", _held(kb)),
        ("Deleted for good", f"In {hours} hours. Restore it before then."),
    ]
    warnings = ["Everything in it stops being searchable now."]
    if impact["has_dependents"]:
        warnings.append("Other knowledge bases or people build on this one and lose it too.")
    state = {**state, "dependents": bool(impact["has_dependents"])}
    return Card(f"Remove {name}", "Remove it", rows, warnings, True, state)


def _config_of(context: ServiceContext, source: str) -> dict[str, Any]:
    row = context.state.get_source(source)
    if row is None or context.state.source_removed(source):
        raise InvalidRequest(f"There is no source {local_name(source)}")
    return dict(json.loads(row["config_json"] or "{}"))


def _owner_of(context: ServiceContext, source: str) -> str:
    from pheasant.registry.kb_names import owner_of

    kb_id = owner_of(source, context.config.knowledge_base_id)
    return context.knowledge_base(kb_id)


def _documents_in(context: ServiceContext, source: str) -> int:
    found = context.state.rows("SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (source,))
    return int(found[0]["n"])


def _add_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    kb_id = str(action["knowledge_base"])
    knowledge_bases.require_writable(context, kb_id)
    kb = _named(context, kb_id)
    rows = [("From", action["target"]), ("Into", kb["name"])]
    return Card("Add a source", "Add and sync", rows, state=_state(kb))


def _source_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    do, source = action["do"], str(action["source"])
    config, home = _config_of(context, source), _owner_of(context, source)
    knowledge_bases.require_writable(context, home, source)
    name, held = local_name(source), _documents_in(context, source)
    state = {"documents": held if do == words.REMOVE_SOURCE else None, "config": config}
    rows = [("Source", name), ("In", _named(context, home)["name"])]
    if do in (words.COPY_SOURCE, words.MOVE_SOURCE):
        target = str(action["knowledge_base"])
        knowledge_bases.require_writable(context, target)
        new = qualify(target, name, context.config.knowledge_base_id)
        if target == home:
            raise InvalidRequest(f"{name} is already in {target}.")
        if context.state.get_source(new) and not context.state.source_removed(new):
            raise InvalidRequest(f"{target} already has a source called {name}.")
        _movable(config, name)
        moves = do == words.MOVE_SOURCE
        rows.append(("To", _named(context, target)["name"]))
        warnings = ["It is read and indexed again there, which can use paid models."]
        if moves:
            warnings.append(f"Its {held:,} documents are not searchable until that is done.")
        verb = "Move" if moves else "Copy"
        return Card(f"{verb} {name}", verb, rows, warnings, state=state)
    if do == words.REMOVE_SOURCE:
        rows.append(("Holds", f"{held:,} documents"))
        warnings = ["Its documents leave search and answers. The original files are not touched."]
        if _uploaded(context, config):
            warnings = ["These are uploaded files. Removing the source can delete the only copy."]
        return Card(f"Remove {name}", "Remove it", rows, warnings, True, state)
    if do == words.SCHEDULE:
        hours = int(action["hours"])
        every = "every hour" if hours == 1 else f"every {hours} hours"
        rows.append(("Synced", f"{every}, when the schedule runs"))
        return Card(f"Change when {name} is synced", "Change it", rows, state=state)
    title, confirm = {
        words.SYNC: (f"Sync {name} now", "Sync now"),
        words.PAUSE: (f"Pause syncing {name}", "Pause"),
        words.RESUME: (f"Resume syncing {name}", "Resume"),
        words.STOP: (f"Stop the sync of {name}", "Stop it"),
    }[do]
    return Card(title, confirm, rows, state=state)


def _movable(config: dict[str, Any], name: str) -> None:
    if config.get("type") in {"live", "gtm_research"}:
        raise InvalidRequest(
            f"{name} keeps its own records beside its documents, so it cannot be copied or moved."
        )


def _uploaded(context: ServiceContext, config: dict[str, Any]) -> bool:
    uploads = f"{str(context.config.pheasant.state_path).rstrip('/')}/uploads"
    return str(config.get("path") or "").replace("\\", "/").startswith(uploads.replace("\\", "/"))


def card(context: ServiceContext, action: dict[str, Any]) -> Card:
    do = action["do"]
    if do in (words.CREATE, words.COPY):
        return _create_card(context, action)
    if do == words.ADD_SOURCE:
        return _add_card(context, action)
    return _source_card(context, action) if "source" in _FIELDS[do] else _kb_card(context, action)


def code_of(action: dict[str, Any], shown: Card) -> str:
    said = json.dumps(
        [action, shown.title, shown.rows, shown.warnings, shown.state], sort_keys=True, default=str
    )
    return hashlib.sha256(said.encode()).hexdigest()[:24]


def part(context: ServiceContext, action: dict[str, Any], by_agent: bool = False) -> dict[str, Any]:
    action = checked(action)
    require_permission(WRITE)
    shown = card(context, action)
    return {
        "type": "action",
        "action": action,
        "title": shown.title,
        "rows": [{"label": label, "value": str(value)} for label, value in shown.rows],
        "warnings": shown.warnings,
        "danger": shown.danger,
        "confirm": shown.confirm,
        "code": None if by_agent else code_of(action, shown),
    }


def run(
    context: ServiceContext, action: Any, code: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    action = checked(action)
    require_permission(WRITE)
    with kb_scope.bound(context.knowledge_base(knowledge_base)):
        if code != code_of(action, card(context, action)):
            raise ActionChanged()
        done = _DO[action["do"]](context, action)
    return {"done": True, "action": action, **done}


def _create(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    copies = action.get("copy_from")
    made = knowledge_bases.create(
        context,
        knowledge_bases.CreateRequest(
            name=str(action["name"]),
            ttl_days=int(action["days"]) if action.get("days") else None,
            visibility=str(action.get("visibility") or "everyone"),
            template="copy" if copies else "empty",
            copy_from=copies,
            sources=list(action.get("targets") or []),
            actor="chat",
        ),
    )
    for source in made["sources_added"]:
        _sync(context, source)
    says = f"{made['name']} is ready."
    if made["sources_added"]:
        says = f"{made['name']} is made and its sources are being read."
    return {"says": says, "open": made["id"]}


def _update(**fixed: Any) -> Callable[[ServiceContext, dict[str, Any]], dict[str, Any]]:
    def change(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
        kept = {key: action[key] for key in ("name", "description", "visibility") if key in action}
        request = knowledge_bases.UpdateRequest(**kept, **fixed)
        kb = knowledge_bases.update(context, str(action["knowledge_base"]), request)
        return {"says": f"Done. {kb['name']} is changed."}

    return change


def _keep(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    days = action.get("days")
    return _update(**({"ttl_days": int(days)} if days else {"pinned": True}))(context, action)


def _access(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    from pheasant.services import kb_access

    person, do = str(action["person"]), action["do"]
    change = kb_access.AccessChange(
        owner=person if do == words.OWNER else None,
        add_members=[person] if do == words.JOIN else [],
        remove_members=[person] if do == words.LEAVE else [],
    )
    kb_access.set_access(context, str(action["knowledge_base"]), change)
    return {"says": "Done. Who can open it is changed."}


def _archive(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    kb = knowledge_bases.archive(context, str(action["knowledge_base"]))
    undo = f"Restore the knowledge base {kb['name']}"
    return {"says": f"{kb['name']} is archived.", "undo": undo}


def _restore(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    kb_id = str(action["knowledge_base"])
    if _row(context, kb_id)["status"] == "purge_scheduled":
        knowledge_bases.cancel_purge(context, kb_id)
    if _row(context, kb_id)["status"] != "active":
        knowledge_bases.restore(context, kb_id)
    return {"says": f"{_named(context, kb_id)['name']} is back in use.", "open": kb_id}


def _remove(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    kb = knowledge_bases.schedule_purge(context, str(action["knowledge_base"]), True)
    says = f"{kb['name']} is no longer searchable and is deleted for good on {kb['purge_after']}."
    return {"says": says, "undo": f"Restore the knowledge base {kb['name']}"}


def _sync(context: ServiceContext, source: str) -> Any:
    from pheasant.services import archive

    return archive._indexing(context).start_sync(source)


def _drop(context: ServiceContext, source: str) -> None:
    from pheasant.services import audit

    remove = getattr(context.indexing, "remove_source", None) if context.indexing else None
    if remove is None:
        context.engine.remove_source(source)
    else:
        remove(source)
    audit.record(context.state, "source.removed", "source", source)


def _add(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    from pheasant.services import quick_add

    found = quick_add.add_targets(
        context,
        quick_add.AddTargetRequest(
            target=str(action["target"]),
            knowledge_base=str(action["knowledge_base"]),
            actor="chat",
        ),
    )
    names = [str(one["name"]) for one in found["sources"]]
    for name in names:
        _sync(context, name)
    return {"says": f"Added {', '.join(local_name(n) for n in names)}. It is being read now."}


def _copy_source(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    source, target = str(action["source"]), str(action["knowledge_base"])
    row = context.state.get_source(source)
    [new] = knowledge_bases._copy_sources(
        context, target, [{"name": source, "config_json": row["config_json"]}]
    )
    _sync(context, new)
    if action["do"] == words.MOVE_SOURCE:
        _drop(context, source)
    verb = "moved" if action["do"] == words.MOVE_SOURCE else "copied"
    return {"says": f"{local_name(source)} is {verb} to {target} and is being read there."}


def _remove_source(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    _drop(context, str(action["source"]))
    return {"says": f"{local_name(str(action['source']))} is removed."}


def _start(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    _sync(context, str(action["source"]))
    return {"says": f"Syncing {local_name(str(action['source']))} now."}


def _stop(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    from pheasant.services import sync_control

    source = str(action["source"])
    request = sync_control.CancelSyncRequest(source, _owner_of(context, source), "chat")
    sync_control.cancel_sync(context, request)
    return {"says": f"The sync of {local_name(source)} is stopping."}


def _pipeline(says: str, **fixed: Any) -> Callable[[ServiceContext, dict[str, Any]], dict]:
    def change(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
        from pheasant.services import sync_pipelines

        source = str(action["source"])
        settings = dict(fixed)
        if "hours" in action:
            settings["min_interval_seconds"] = int(action["hours"]) * 3600
        sync_pipelines.configure(
            context, sync_pipelines.PipelineChange(source, _owner_of(context, source), settings)
        )
        return {"says": f"{local_name(source)}: {says}."}

    return change


_DO: dict[str, Callable[[ServiceContext, dict[str, Any]], dict[str, Any]]] = {
    words.CREATE: _create,
    words.COPY: _create,
    words.RENAME: _update(),
    words.DESCRIBE: _update(),
    words.SHOW_TO: _update(),
    words.OWNER: _access,
    words.JOIN: _access,
    words.LEAVE: _access,
    words.KEEP: _keep,
    words.ARCHIVE: _archive,
    words.RESTORE: _restore,
    words.REMOVE: _remove,
    words.ADD_SOURCE: _add,
    words.COPY_SOURCE: _copy_source,
    words.MOVE_SOURCE: _copy_source,
    words.REMOVE_SOURCE: _remove_source,
    words.SYNC: _start,
    words.STOP: _stop,
    words.PAUSE: _pipeline("syncing is paused", paused=True),
    words.RESUME: _pipeline("syncing goes on", paused=False),
    words.SCHEDULE: _pipeline("the new schedule is set", schedule="auto", paused=False),
}


def show(context: ServiceContext, heard: Heard) -> list[dict[str, Any]]:
    if heard.managed.do == words.KBS:
        return _show_bases(context)
    if heard.managed.do == words.USED:
        return _show_usage(context, heard.managed.values)
    return _show_base(context, str((heard.action or {})["knowledge_base"]))


def _facts(title: str, rows: list[tuple[str, str]]) -> dict[str, Any]:
    shown = [{"label": label, "value": value} for label, value in rows]
    return {"type": "facts", "title": title, "rows": shown}


def _show_bases(context: ServiceContext) -> list[dict[str, Any]]:
    bases = _bases(context)
    rows = []
    for kb in bases:
        state = "" if kb["lifecycle"] == "active" else f", {kb['lifecycle'].replace('_', ' ')}"
        rows.append((kb["name"], f"{_held(kb)}{state}"))
    parts = [_facts("Your knowledge bases", rows)]
    if allowed(WRITE):
        options = [{"label": said, "say": said} for said in EXAMPLES[:1]]
        parts.append({"type": "choices", "options": options})
    return parts


def _show_base(context: ServiceContext, kb_id: str) -> list[dict[str, Any]]:
    kb = _named(context, kb_id)
    names = [local_name(name) for name in _sources(context, kb_id)]
    more = f" and {len(names) - MOST_NAMED} more" if len(names) > MOST_NAMED else ""
    rows = [
        ("Holds", _held(kb)),
        ("Sources", (", ".join(names[:MOST_NAMED]) or "None yet") + more),
        ("Who can open it", _WHO.get(str(kb["visibility"]), str(kb["visibility"]))),
        ("Owner", kb["owner"] or "The people who run this install"),
        ("Kept", kb["expires_at"] or "Until you remove it"),
    ]
    if kb["description"]:
        rows.insert(0, ("About", kb["description"]))
    return [_facts(kb["name"], rows)]


def _day(stamp: str | None) -> str:
    return f", last {stamp[:10]}" if stamp else ""


def _show_usage(context: ServiceContext, asked: dict[str, Any]) -> list[dict[str, Any]]:
    from pheasant.services import document_uses

    sort = str(asked.get("sort") or "most").lower()
    source = asked.get("source")
    documents = bool(source) or str(asked.get("what") or "sources").lower() != "sources"
    if documents and not source:
        text = "Say which source, for example: *most used documents in handbook*."
        return [{"type": "text", "text": text, "tone": "plain"}]
    found = document_uses.usage(
        context,
        document_uses.UseQuery(
            source_name=source, sort="cited" if sort == "most" else "unused", limit=MOST_NAMED
        ),
    )
    rows = found["documents" if source else "sources"]
    if sort in {"never", "not"}:
        rows = [row for row in rows if not row["cited"] and not row["found"]]
    total = found["total"]
    title = f"{local_name(source) if source else 'Your sources'}, last {found['days']} days"
    if not rows:
        return [{"type": "text", "text": f"None. Every one was used ({title}).", "tone": "plain"}]
    shown = [
        (
            local_name(row["name"]),
            f"used in {row['cited']} answers, found by {row['found']} searches"
            f"{_day(row['last_used_at'])}",
        )
        for row in rows[:MOST_NAMED]
    ]
    whole = (
        "Together",
        f"used {total['cited']} times, found {total['found']}, opened {total['opened']}",
    )
    link = {"type": "link", "label": "See all usage", "to": "/sources?view=usage"}
    return [_facts(title, [whole, *shown]), link]
