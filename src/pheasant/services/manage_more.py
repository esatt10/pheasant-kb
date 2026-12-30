from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import PermissionDenied
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.agent_built_in import offered
from pheasant.services.agent_commands import HELD
from pheasant.services.errors import InvalidRequest, ServiceError

MOST_DOCUMENTS = 20
DOCUMENTS = (words.REMOVE_DOCUMENT, words.RESTORE_DOCUMENT)


@dataclass
class Card:
    title: str
    confirm: str
    rows: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    danger: bool = False
    state: Any = None
    items: list[dict[str, Any]] = field(default_factory=list)


_NOT_OPENERS = frozenset({"i", "if", "in", "my", "on", "the", "yes"})


def known(do: str) -> Any:
    return HELD if do == HELD.name else offered().get(do)


def openers() -> frozenset[str]:
    said = (
        one.split(maxsplit=1)[0] for a in offered().values() for one in (a.does, a.example) if one
    )
    return frozenset(word.strip(",").lower() for word in said) - _NOT_OPENERS


def described() -> dict[str, tuple[str, str]]:
    return {name: (action.does, action.fields_said) for name, action in offered().items()}


def fields_of(do: str) -> tuple[str, ...] | None:
    if do in DOCUMENTS:
        return ("knowledge_base", "documents")
    action = known(do)
    return ("knowledge_base", *action.fields) if action else None


def whole(do: str) -> bool:
    action = known(do)
    return action is not None and action.whole


def takes(do: str) -> bool:
    return fields_of(do) is not None


def settle(
    context: ServiceContext, kb_id: str, do: str, values: dict[str, Any], source: str | None
) -> dict[str, Any]:
    if do in DOCUMENTS:
        said = values.get("documents") or values.get("document")
        names = [said] if isinstance(said, str) else list(said or [])
        if not 0 < len(names) <= MOST_DOCUMENTS:
            raise InvalidRequest(f"Name 1 to {MOST_DOCUMENTS} documents.")
        found = _taken_out if do == words.RESTORE_DOCUMENT else _held
        documents = [found(context, kb_id, str(name), source) for name in names]
        return {"knowledge_base": kb_id, "documents": list(dict.fromkeys(documents))}
    action = known(do)
    said = {key: str(value) for key, value in values.items()} if action.plain else values
    with kb_scope.bound(kb_id):
        settled = action.settle(context, kb_id, said)
    return {"knowledge_base": kb_id, **settled}


def _held(context: ServiceContext, kb_id: str, name: str, source: str | None) -> str:
    from pheasant.services import scope

    return _one(name, _visible(context, kb_id, scope.named(context, name, source_name=source)))


def _taken_out(context: ServiceContext, kb_id: str, name: str, source: str | None) -> str:
    from pheasant.services import archive

    request = archive.ArchiveRequest(source_name=source)
    held = archive._readable(context, archive._held(context, source), request)
    rows = [row for row in held if archive._names_row(row, name)]
    return _one(name, _visible(context, kb_id, rows))


def _visible(context: ServiceContext, kb_id: str, rows: Iterable[Any]) -> list[Any]:
    return list(kb_scope.visible_rows(context, kb_id, list(rows), key="source_id"))


def _one(name: str, rows: list[Any]) -> str:
    named = sorted(f"{row['source_id']}/{row['relative_path']}" for row in rows)
    if not named:
        raise InvalidRequest(f"I found no document called “{name}”.")
    if len(named) > 1:
        listed = ", ".join(local_name(one) for one in named[:5])
        raise InvalidRequest(f"“{name}” could be {listed}. Say which one.")
    return named[0]


def card(context: ServiceContext, action: dict[str, Any]) -> Card:
    do, kb_id = str(action["do"]), str(action["knowledge_base"])
    if do not in DOCUMENTS:
        with kb_scope.bound(kb_id):
            shown = known(do).card(context, kb_id, action)
        return Card(
            title=str(shown["title"]),
            confirm=str(shown["confirm"]),
            rows=[(str(label), str(value)) for label, value in shown.get("rows") or ()],
            warnings=[str(one) for one in shown.get("warnings") or ()],
            danger=bool(shown.get("danger")),
            state=shown.get("state"),
            items=list(shown.get("items") or ()),
        )
    from pheasant.services import archive

    names = [str(one) for one in action["documents"]]
    listed = ", ".join(local_name(one) for one in names)
    count = "1 document" if len(names) == 1 else f"{len(names)} documents"
    if do == words.RESTORE_DOCUMENT:
        rows = [("Documents", listed), ("After", "Read again and searchable")]
        return Card(f"Bring back {count}", "Bring back", rows)
    uploaded = [one for one in names if archive._is_upload(context, one.partition("/")[0])]
    rows = [("Documents", listed), ("After", "Out of search and answers, and not synced again")]
    warnings = ["An uploaded file is deleted and cannot be brought back."] if uploaded else []
    return Card(f"Remove {count}", "Remove", rows, warnings, bool(uploaded))


def followed(context: ServiceContext, step: dict[str, Any]) -> dict[str, Any] | None:
    action, run = offered().get(step["action"]), (step["result"] or {}).get("run")
    if not run or action is None or action.follow is None:
        return None
    try:
        with kb_scope.bound(step["kb_id"]):
            return dict(action.follow(context, step["kb_id"], run))
    except (ServiceError, PermissionDenied):
        return {"id": run["id"], "state": "gone"}


def run(context: ServiceContext, action: dict[str, Any]) -> dict[str, Any]:
    do, kb_id = str(action["do"]), str(action["knowledge_base"])
    if do not in DOCUMENTS:
        with kb_scope.bound(kb_id):
            told = known(do).run(context, kb_id, action)
        if isinstance(told, str):
            return {"says": told}
        more = {"reads": list(told["reads"])} if told.get("reads") else {}
        run = {"result": {"run": dict(told["run"])}} if told.get("run") else {}
        return {"says": told["says"], **run, **more}
    from pheasant.services import archive

    names = [str(one) for one in action["documents"]]
    restores = do == words.RESTORE_DOCUMENT
    request = archive.ArchiveRequest(documents=names, knowledge_base=kb_id, actor="chat")
    (archive.reinstate_documents if restores else archive.archive_documents)(context, request)
    count = "1 document is" if len(names) == 1 else f"{len(names)} documents are"
    if restores:
        return {"says": f"{count} back and being read again."}
    return {"says": f"{count} removed."}
