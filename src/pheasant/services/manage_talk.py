from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant.request_reader import Step, steps_of
from pheasant.registry.kb_names import local_name, qualify
from pheasant.security.authorization import PermissionDenied
from pheasant.security.authorization import told as in_words
from pheasant.services import (
    ServiceContext,
    acting,
    agent_actions,
    agent_adding,
    agent_gate,
    agent_sessions,
    agent_undo,
    approvals,
    deleting,
    kb_scope,
    knowledge_bases,
    manage_more,
    virtual_kbs,
)
from pheasant.services.agent_scope import OutsideKnowledgeBase, Scope
from pheasant.services.errors import InvalidRequest, ServiceError
from pheasant.services.manage_hear import (
    MOST_NAMED,
    NAME_ONE,
    _bases,
    _outside,
    _owner_of,
    fits,
    settle,
)
from pheasant.services.manage_more import Card

_FIELDS = {
    words.CREATE: ("name", "days", "visibility", "copy_from", "targets"),
    words.COPY: ("name", "copy_from"),
    words.COMBINE: ("name", "bases"),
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
    words.DELETE_MANY: deleting.FIELDS,
    words.ADD_SOURCE: ("knowledge_base", "target"),
    words.ADD_SOURCES: ("knowledge_base", "targets", "from_web"),
    words.COPY_SOURCE: ("knowledge_base", "source"),
    words.MOVE_SOURCE: ("knowledge_base", "source"),
    words.REMOVE_SOURCE: ("source",),
    words.SYNC: ("source",),
    words.PAUSE: ("source",),
    words.RESUME: ("source",),
    words.STOP: ("source",),
    words.SCHEDULE: ("source", "hours"),
}
_OPTIONAL = {"days", "visibility", "copy_from", "targets", "from_web"}
_NEEDED = {do: [one for one in takes if one not in _OPTIONAL] for do, takes in _FIELDS.items()}
_NEEDED[words.ADD_SOURCES] = ["knowledge_base", "targets"]
_NEEDED[words.DELETE_MANY] = ["what"]
_WHO = {
    "everyone": "Everyone who can use this install",
    "members": "Its members and owner",
    "owner": "Its owner and Admins",
    "private": "Only its owner",
}
EXAMPLES = (
    NAME_ONE,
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


def checked(action: Any) -> dict[str, Any]:
    do = str(action.get("do") or "") if isinstance(action, dict) else ""
    fields = _FIELDS.get(do) or manage_more.fields_of(do)
    if fields is None:
        raise InvalidRequest("that is not something I can do")
    extra = sorted(set(action) - {"do", *fields})
    if extra:
        raise InvalidRequest(f"{do} does not take {', '.join(extra)}")
    kept = {key: action[key] for key in fields if action.get(key) not in (None, "", [])}
    needed = _NEEDED.get(do, ())
    if missing := [key for key in needed if key not in kept]:
        raise InvalidRequest(f"Say the {' and the '.join(missing).replace('_', ' ')}.")
    if do == words.ADD_SOURCES:
        kept["targets"] = agent_adding.targets_of(kept["targets"])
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
    if kb["kind"] == virtual_kbs.KIND:
        return f"Virtual. Reads {virtual_kbs.listed(kb['origins'])}"
    sources, documents = int(kb["source_count"] or 0), int(kb["documents"] or 0)
    return (
        f"{sources} {'source' if sources == 1 else 'sources'}, "
        f"{documents:,} {'document' if documents == 1 else 'documents'}"
    )


def _state(kb: dict[str, Any]) -> Any:
    keys = (
        "id",
        "name",
        "lifecycle",
        "visibility",
        "owner",
        "expires_at",
        "source_count",
        "description",
    )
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


def _combine_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    from pheasant.services.errors import KnowledgeBaseExists
    from pheasant.services.kb_dependencies import name_taken

    kb_id = knowledge_bases.slug(str(action["name"]))
    if name_taken(context, kb_id):
        raise KnowledgeBaseExists(kb_id)
    held = [_named(context, str(one)) for one in action["bases"]]
    rows = [
        ("Name", kb_id),
        ("Reads", virtual_kbs.listed([kb["name"] for kb in held])),
        ("Copies", "Nothing. It shows what is in them now and follows every change."),
        ("Who can open it", "Only you"),
    ]
    return Card("Make a virtual knowledge base", "Make it", rows, state=[kb["id"] for kb in held])


def _virtual_card(context: ServiceContext, kb: dict[str, Any]) -> Card:
    origins = virtual_kbs.listed(kb["origins"])
    kept = virtual_kbs.kept_in(context, kb["id"])
    rows = [("Kind", "Virtual, only for you"), ("Reads", origins)]
    rows.append(("Stays as it is", f"{origins}, with every source and document"))
    warnings = []
    if kept:
        files = "file" if kept == 1 else "files"
        warnings.append(f"The {kept:,} {files} you saved or uploaded in it are deleted with it.")
    state = {"revision": kb["revision"], "kept": kept}
    return Card(f"Remove {kb['name']}", "Remove it", rows, warnings, True, state)


def _kb_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    from pheasant.services import kb_access

    do, kb_id = action["do"], str(action["knowledge_base"])
    if do == words.REMOVE and (virtual := virtual_kbs.find(context, kb_id)) is not None:
        return _virtual_card(context, virtual)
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
        final = deleting.final_card(context, deleting.items_of(context, action))
        return Card(**final, danger=True)
    impact = knowledge_bases.removal_impact(context, kb_id)
    hours = int(context.config.knowledge_bases.purge_grace_hours)
    kept = f"{hours // 24} days" if hours >= 48 else f"{hours} hours"
    rows = [
        ("Holds", _held(kb)),
        ("Deleted for good", f"In {kept}. Restore it before then."),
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


def _documents_in(context: ServiceContext, source: str) -> int:
    found = context.state.rows("SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (source,))
    return int(found[0]["n"])


def _add_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    kb_id = str(action["knowledge_base"])
    knowledge_bases.require_writable(context, kb_id)
    kb = _named(context, kb_id)
    rows = [("From", action["target"]), ("Into", kb["name"])]
    return Card("Add a source", "Add and sync", rows, state=_state(kb))


def _add_many_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    kb_id = str(action["knowledge_base"])
    knowledge_bases.require_writable(context, kb_id)
    kb, targets = _named(context, kb_id), action["targets"]
    items, warnings = agent_adding.card_rows(context, kb_id, targets)
    count = "1 source" if len(items) == 1 else f"{len(items)} sources"
    rows = [
        ("Into", kb["name"]),
        ("Likely cost", agent_adding.cost_says(context, [one["address"] for one in targets])),
        ("After", "Read and searchable. You can undo it."),
    ]
    state = {"id": kb["id"], "lifecycle": kb["lifecycle"]}
    return Card(f"Add {count} to {kb['name']}", f"Add {count}", rows, warnings, False, state, items)


def _source_card(context: ServiceContext, action: dict[str, Any]) -> Card:
    do, source = action["do"], str(action["source"])
    config, home = _config_of(context, source), _owner_of(context, source)
    knowledge_bases.require_writable(context, home, source)
    name, held = local_name(source), _documents_in(context, source)
    state = {"config": config}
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
        rows.append(("Holds", f"{held:,} {'document' if held == 1 else 'documents'}"))
        rows.append(("After", deleting.after(context)))
        warnings = ["Its documents leave search and answers. The original files are not touched."]
        if _uploaded(context, config):
            warnings = ["These are uploaded files, and this can be the only copy."]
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
    for key in ("knowledge_base", "copy_from"):
        fits(context, do, action.get(key))
    if do == words.COMBINE:
        return _combine_card(context, action)
    if do in (words.CREATE, words.COPY):
        return _create_card(context, action)
    if do == words.ADD_SOURCE:
        return _add_card(context, action)
    if do == words.ADD_SOURCES:
        return _add_many_card(context, action)
    if do == words.DELETE_MANY:
        found = deleting.items_of(context, action)
        return Card(**deleting.card_of(context, action, found), danger=True)
    if manage_more.takes(do):
        kb_id = str(action["knowledge_base"])
        if not manage_more.whole(do):
            knowledge_bases.require_writable(context, kb_id)
        return manage_more.card(context, action)
    return _source_card(context, action) if "source" in _FIELDS[do] else _kb_card(context, action)


def code_of(
    action: dict[str, Any],
    shown: Card,
    then: list[dict[str, Any]],
    scope: Scope,
    session: str | None = None,
) -> str:
    said = json.dumps(
        [scope.kind, action, shown.title, shown.state, then, session], sort_keys=True, default=str
    )
    return hashlib.sha256(said.encode()).hexdigest()[:24]


def part(
    context: ServiceContext,
    action: dict[str, Any],
    scope: Scope,
    by_agent: bool = False,
    then: Iterable[Step] = (),
    session: str | None = None,
) -> dict[str, Any]:
    action = checked(action)
    agent_actions.require(action["do"])
    deletes = deleting.items_of(context, action) if action["do"] in deleting.DOES else []
    shown = card(context, action)
    later = [as_said(step) for step in then]
    items = shown.items or (deleting.listed(deletes) if len(deletes) > 1 else [])
    code = code_of(action, shown, later, scope, session)
    told = {
        "type": "action",
        "action": action,
        "title": shown.title,
        "rows": [{"label": label, "value": str(value)} for label, value in shown.rows],
        "warnings": shown.warnings,
        **({"items": items} if items else {}),
        **({"total": len(deletes)} if len(deletes) > len(items) > 0 else {}),
        "danger": shown.danger or bool(deletes),
        "confirm": shown.confirm,
        "level": agent_actions.of(action["do"]).level,
        "session": session,
        "code": None if by_agent else code,
        **scope.tag(place_of(context, action) or scope.here),
        **({"then": later, "then_says": [says(step) for step in then]} if later else {}),
    }
    if session:
        step = agent_gate.current()
        place = place_of(context, action) or scope.here
        told["approval"] = approvals.ask(
            context, session, told, code, (scope.kind, place), step, deletes
        )
        told["link"] = approvals.link(context, told["approval"])
    return told


def place_of(context: ServiceContext, action: dict[str, Any]) -> str | None:
    if action.get("knowledge_base"):
        return str(action["knowledge_base"])
    return _owner_of(context, str(action["source"])) if action.get("source") else None


def run(
    context: ServiceContext,
    action: Any,
    code: str,
    scope: Scope,
    then: Any = None,
    everything: bool = False,
    session: str | None = None,
    channel: str = "api",
    how: str = "pressed",
) -> dict[str, Any]:
    agent_actions.require_named(action)
    action = checked(action)
    held = agent_sessions.mine(context, session)
    agent_sessions.require_latest(held)
    known = {*_FIELDS, *words.READS, *manage_more.offered(), *manage_more.DOCUMENTS}
    steps = steps_of(then, known) if then else ()
    if then and not steps:
        raise InvalidRequest("the steps after this one cannot be read")
    if not scope.wide and _outside(context, action["do"], action, scope):
        raise OutsideKnowledgeBase(scope.name(scope.here or ""))
    asked = approvals.of_code(context, held["id"], str(code or ""))
    if asked is not None and asked["action"] != action:
        raise ActionChanged()
    deletes = action["do"] in deleting.DOES
    if deletes and asked is None:
        raise ActionChanged()
    if deletes or agent_actions.of(action["do"]).level >= agent_actions.REACH:
        approvals.require_person(context, asked)
    press = Press(held["id"], acting.person(None), channel, how)
    with kb_scope.bound(scope.here):
        shown = None
        if not deletes:
            shown = card(context, action)
            later = [as_said(step) for step in steps]
            if code != code_of(action, shown, later, scope, held["id"]):
                raise ActionChanged()
        if asked is not None:
            approvals.begin(context, asked, how)
        try:
            done = act(context, action, press, shown, asked)
        except BaseException:
            if asked is not None:
                approvals.reopen(context, asked)
            raise
        if asked is not None:
            approvals.finished(context, asked, done)
        more = {}
        if steps and not done.get("left"):
            more = _follow(context, list(steps), everything, scope, press)
    said = " ".join(one for one in (done["says"], more.get("says")) if one)
    if steps:
        done.pop("undo", None)
    return {"done": True, "action": action, **done, "says": said, "parts": more.get("parts", [])}


@dataclass(frozen=True)
class Press:
    session: str
    who: str
    channel: str
    how: str
    trigger: str = "asked"


def act(
    context: ServiceContext,
    action: dict[str, Any],
    press: Press,
    shown: Card | None = None,
    asked: dict[str, Any] | None = None,
) -> dict[str, Any]:
    approval = {"by": press.who, "how": press.how, "channel": press.channel}
    if asked is not None:
        approval |= {"id": asked["id"], "shown": asked["shown"].get("title")}
        if asked["level"] == agent_actions.DELETE:
            approval["items"] = asked["shown"].get("total") or max(
                1, len(asked["shown"].get("items") or ())
            )
    elif shown is not None:
        approval["shown"] = shown.title
    do = _DO.get(action["do"])
    place = place_of(context, action)
    with agent_gate.action(
        *(context, press.session, press.who, action),
        kb_id=place,
        approval=approval,
        trigger=press.trigger,
    ) as step:
        back = agent_undo.before(context, action)
        if action["do"] in deleting.DOES and asked is not None:
            done = deleting.run(context, asked, press.who)
            back = {"approval": asked["id"]} if done["kept"] else {}
        elif do:
            done = do(context, action)
        else:
            done = manage_more.run(context, action)
        step.kb_id = step.kb_id or done.get("open")
        counts = {key: done[key] for key in ("deleted", "left_out", "left") if key in done}
        step.result = {"says": done["says"], **done.pop("result", {}), **counts}
        step.undo = done.pop("take_back", None) or back
    return {**done, "step": step.id, "can_undo": bool(step.undo)}


def as_said(step: Step) -> dict[str, Any]:
    return {"do": step.do, **step.values}


def says(step: Step) -> str:
    said = step.do.partition(".")[2] or step.do
    told = [
        ", ".join(map(str, value)) if isinstance(value, list) else str(value)
        for value in step.values.values()
    ]
    return f"{said.replace('_', ' ').capitalize()}: {', '.join(told)}" if told else said


def _follow(
    context: ServiceContext, steps: list[Step], everything: bool, scope: Scope, press: Press
) -> dict[str, Any]:
    told: list[str] = []
    while steps:
        step, *rest = steps
        try:
            heard = settle(context, words.Managed(step.do, True, step.values), scope)
            if heard is not None and heard.outside:
                raise OutsideKnowledgeBase(scope.name(scope.here or ""))
            if heard is not None and heard.which:
                named = ", ".join(scope.name(one) for one in heard.which[:MOST_NAMED])
                raise InvalidRequest(f"{says(step)}: say which knowledge base ({named}).")
            if heard is None or heard.problem:
                raise InvalidRequest((heard and heard.problem) or f"I could not do: {says(step)}")
            if step.do in words.READS:
                from pheasant.services.manage_show import show

                return {"says": " ".join(told), "parts": show(context, heard, scope)}
            shown = part(context, heard.action or {}, scope, then=rest, session=press.session)
            if not everything or shown["danger"] or shown["warnings"]:
                return {"says": " ".join(told), "parts": [shown]}
            told.append(act(context, checked(heard.action), press)["says"])
        except (ServiceError, PermissionDenied) as exc:
            left = f" Not done: {'; '.join(says(one) for one in steps)}."
            problem = {"type": "text", "text": f"{in_words(exc)}{left}", "tone": "problem"}
            return {"says": " ".join(told), "parts": [problem]}
        steps = rest
    return {"says": " ".join(told), "parts": []}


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


def _combine(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    kb_id = knowledge_bases.slug(str(action["name"]))
    made = virtual_kbs.combine(context, kb_id, [str(one) for one in action["bases"]])
    reads = virtual_kbs.listed(made["origins"])
    return {"says": f"{kb_id} is ready. It reads {reads}.", "open": kb_id}


def _remove(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    kb = knowledge_bases.schedule_purge(context, str(action["knowledge_base"]), True)
    if kb.get("kind") == virtual_kbs.KIND:
        return {
            "says": f"{kb['name']} is removed. {virtual_kbs.listed(kb['origins'])} did not change."
        }
    says = f"{kb['name']} is no longer searchable and is deleted for good on {kb['purge_after']}."
    return {"says": says, "undo": f"Restore the knowledge base {kb['name']}"}


def _sync(context: ServiceContext, source: str) -> Any:
    from pheasant.services import archive

    return archive._indexing(context).start_sync(source)


def _drop(context: ServiceContext, source: str) -> None:
    from pheasant.services import holding

    holding.remove_source(context, source)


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


def _add_many(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    done = agent_adding.add(
        context,
        str(action["knowledge_base"]),
        action["targets"],
        from_web=bool(action.get("from_web")),
    )
    added = done["added"]
    result = {"added": added, "refused": done.get("refused") or {}}
    return {
        "says": done["says"],
        "result": result,
        **({"take_back": {"added": added}} if added else {}),
    }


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
    words.COMBINE: _combine,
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
    words.ADD_SOURCES: _add_many,
    words.COPY_SOURCE: _copy_source,
    words.MOVE_SOURCE: _copy_source,
    words.REMOVE_SOURCE: _remove_source,
    words.SYNC: _start,
    words.STOP: _stop,
    words.PAUSE: _pipeline("syncing is paused", paused=True),
    words.RESUME: _pipeline("syncing goes on", paused=False),
    words.SCHEDULE: _pipeline("the new schedule is set", schedule="auto", paused=False),
}
