from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pheasant.assistant import corrected
from pheasant.persistence import corrections as store
from pheasant.persistence import time_travel
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, audit, kb_scope, knowledge_bases
from pheasant.services.errors import InvalidRequest, NotPermitted, ServiceError

MOST_TEXT = 4_000
MOST_DOCUMENTS = 12
MOST_SUBJECTS = 4
WRITE = "artifacts.manage"
ACCEPT, REJECT = "accept", "reject"
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_MARK = re.compile(r"\s*\[(?:fig:)?\d+\]")
_VALUE = re.compile(
    r"(?:\bshould (?:be|say|read)|\bis now|\bto|\bis|\bare|\bwas|\bhas|\bhave|=|:)\s+(.+)$", re.I
)
_APPROXIMATE = re.compile(r"^(?:actually|really|now|about|around|approximately)\s+", re.I)


class UnknownCorrection(ServiceError):
    status = 404
    code = "UNKNOWN_CORRECTION"

    def __init__(self, correction_id: str) -> None:
        super().__init__(f"Unknown correction: {correction_id}")


class CorrectionSettled(ServiceError):
    status = 409
    code = "CORRECTION_SETTLED"

    def __init__(self, state: str) -> None:
        super().__init__(f"This correction is already {state}, so it was left as it is.")


@dataclass(frozen=True)
class CorrectionRequest:
    correct: str
    question: str | None = None
    wrong: str | None = None
    documents: tuple[Mapping[str, Any], ...] = ()
    target: Mapping[str, Any] | None = None
    note: str | None = None
    answer_id: str | None = None
    channel: str = "api"
    by_agent: bool = False
    knowledge_base: str | None = None
    principal: str | None = None


@dataclass(frozen=True)
class Asked:
    said: str = ""
    question: str | None = None
    answer: str | None = None
    answer_id: str | None = None
    documents: tuple[Mapping[str, Any], ...] = ()
    knowledge_base: str | None = None


@dataclass(frozen=True)
class CorrectionQuery:
    state: str | None = None
    source_name: str | None = None
    path: str | None = None
    as_of: str | None = None
    limit: int = 50
    offset: int = 0
    knowledge_base: str | None = None


def _text(value: Any, name: str, *, needed: bool = False) -> str | None:
    text = str(value or "").strip()
    if needed and not text:
        raise InvalidRequest(f"{name} is required")
    if len(text) > MOST_TEXT:
        raise InvalidRequest(f"{name} is at most {MOST_TEXT} characters")
    return text or None


def _documents(context: ServiceContext, kb_id: str, given: Any) -> list[dict[str, Any]]:
    from pheasant.services import scope

    pages: dict[tuple[str, str], dict[str, Any]] = {}
    for one in list(given or ())[:MOST_DOCUMENTS]:
        source = str(one.get("source") or one.get("source_id") or "")
        path = str(one.get("path") or one.get("relative_path") or "")
        if (
            not source
            or not path
            or not kb_scope.owns(context.state, kb_id, source, context.config.knowledge_base_id)
        ):
            continue
        held = [r for r in scope.under(context, source, path) if r["relative_path"] == path]
        if held:
            pages[(source, path)] = {"source": source, "path": path, "id": str(held[0]["id"])}
    return list(pages.values())


def _corrector(name: str) -> Any:
    from pheasant.extensions import installed_extensions

    for extension in installed_extensions():
        if extension.id == name and extension.corrector is not None:
            return extension.corrector
    raise InvalidRequest(f"nothing here can correct a field of {name!r}")


def _checked(context: ServiceContext, kb_id: str, target: Any, value: Any) -> dict[str, Any]:
    extension = str(target.get("extension") or "")
    found = _corrector(extension).check(context, kb_id, target, value)
    return {
        "extension": extension,
        "source": found["source"],
        "id": found["id"],
        "field": found["field"],
        "label": found["label"],
        "key": f"{extension}:{found['source']}:{found['id']}:{found['field']}",
        "before": found.get("before"),
        "old": found.get("old"),
        "new": found["new"],
        "document": found.get("document"),
    }


def shown(value: Any) -> str:
    if value in (None, "", []):
        return ""
    if isinstance(value, list):
        return ", ".join(shown(one) for one in value)
    return str(value)


def add(context: ServiceContext, request: CorrectionRequest) -> dict[str, Any]:
    require_permission(WRITE)
    kb_id = context.knowledge_base(request.knowledge_base)
    knowledge_bases.require_writable(context, kb_id)
    correct = _text(request.correct, "the correct answer", needed=True) or ""
    question = _text(request.question, "question")
    wrong = _text(request.wrong, "what was wrong")
    with kb_scope.bound(kb_id):
        documents = _documents(context, kb_id, request.documents)
        target = _checked(context, kb_id, request.target, correct) if request.target else None
        if target:
            correct, wrong = shown(target["new"]), shown(target["old"]) or None
            if target["document"]:
                first = _documents(context, kb_id, [target["document"]])
                documents = [*first, *(page for page in documents if page not in first)]
        person = effective_principal(request.principal) or None
        page = documents[0] if documents else {}
        entry_id = uuid.uuid4().hex
        proposed = request.by_agent
        store.append(
            context.state,
            kb_id,
            store.PROPOSAL if proposed else store.CORRECTION,
            corrected.subject_key(question, target, correct),
            id=entry_id,
            question=question,
            wrong=wrong,
            correct=correct,
            source_id=page.get("source"),
            relative_path=page.get("path"),
            artifact_id=page.get("id"),
            documents_json=json.dumps(documents),
            target_json=json.dumps(target) if target else None,
            note=_text(request.note, "note"),
            person=person,
            channel=request.channel,
            answer_id=request.answer_id,
        )
        if target and not proposed:
            _change(context, kb_id, entry_id, target, person)
        _audit(context, kb_id, "proposed" if proposed else "added", entry_id)
        return {"correction": _view(context, _held(context, kb_id, entry_id))}


def _change(
    context: ServiceContext, kb_id: str, entry_id: str, target: dict[str, Any], person: str | None
) -> None:
    try:
        _corrector(target["extension"]).change(context, kb_id, target, target["new"])
    except Exception:
        store.append(
            context.state,
            kb_id,
            store.UNDO,
            f"target:{target['key']}",
            refers=entry_id,
            person=person,
            note="The field could not be changed, so nothing was corrected.",
        )
        raise


def _audit(context: ServiceContext, kb_id: str, action: str, entry_id: str) -> None:
    audit.record(
        context.state, f"correction.{action}", "correction", entry_id, knowledge_base=kb_id
    )


def _held(context: ServiceContext, kb_id: str, entry_id: str) -> dict[str, Any]:
    for entry in store.entries(context.state, kb_id):
        if entry["id"] == entry_id:
            return entry
    raise UnknownCorrection(entry_id)


def _own_or_manager(entry: dict[str, Any]) -> bool:
    if not allowed(WRITE):
        return False
    who = effective_principal(None)
    mine = not entry["person"] or not who or str(entry["person"]).lower() == who.lower()
    return mine or allowed("sources.manage")


def undo(
    context: ServiceContext,
    entry_id: str,
    knowledge_base: str | None = None,
    note: str | None = None,
    by_agent: bool = False,
) -> dict[str, Any]:
    require_permission(WRITE)
    kb_id = context.knowledge_base(knowledge_base)
    with kb_scope.bound(kb_id):
        entry = _held(context, kb_id, entry_id)
        if by_agent and entry["state"] == store.ACTIVE:
            raise NotPermitted("A person undoes a correction in use, in pheasant.")
        if entry["state"] not in (store.ACTIVE, store.PROPOSED):
            raise CorrectionSettled(entry["state"])
        if not _own_or_manager(entry):
            raise NotPermitted("Only its author or someone who manages sources can undo this.")
        target = entry["target"]
        if target and entry["state"] == store.ACTIVE:
            _corrector(target["extension"]).change(context, kb_id, target, None)
        _settle(context, kb_id, store.UNDO, entry, _text(note, "note"))
        return {"correction": _view(context, _held(context, kb_id, entry_id))}


def _settle(
    context: ServiceContext, kb_id: str, kind: str, entry: dict[str, Any], note: str | None
) -> None:
    store.append(
        context.state,
        kb_id,
        kind,
        entry["subject_key"],
        refers=entry["id"],
        source_id=entry["source_id"],
        relative_path=entry["relative_path"],
        artifact_id=entry["artifact_id"],
        person=effective_principal(None) or None,
        note=note,
    )
    _audit(context, kb_id, "undone" if kind == store.UNDO else "accepted", entry["id"])


def decide(
    context: ServiceContext, entry_id: str, action: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    require_permission(WRITE)
    if action not in (ACCEPT, REJECT):
        raise InvalidRequest(f"action is {ACCEPT} or {REJECT}")
    kb_id = context.knowledge_base(knowledge_base)
    with kb_scope.bound(kb_id):
        entry = _held(context, kb_id, entry_id)
        if entry["state"] != store.PROPOSED:
            raise CorrectionSettled(entry["state"])
        if action == ACCEPT and entry["target"]:
            target = entry["target"]
            _corrector(target["extension"]).change(context, kb_id, target, target["new"])
        _settle(context, kb_id, store.ACCEPT if action == ACCEPT else store.UNDO, entry, None)
        return {"correction": _view(context, _held(context, kb_id, entry_id))}


def _view(context: ServiceContext, entry: dict[str, Any]) -> dict[str, Any]:
    target = entry["target"]
    return {
        **{key: entry[key] for key in ("id", "state", "question", "wrong", "correct", "note")},
        "documents": [
            {"source": page["source"], "path": page["path"]} for page in entry["documents"]
        ],
        "field": {key: target[key] for key in ("extension", "source", "id", "field", "label")}
        if target
        else None,
        "person": entry["person"],
        "channel": entry["channel"],
        "answer_id": entry["answer_id"],
        "created_at": entry["created_at"],
        "since": entry["since"],
        "until": entry["until"],
        "ended_by": entry["ended_by"],
        "replaced_by": entry.get("replaced_by"),
        "undo_note": entry.get("undo_note"),
        "can_undo": entry["state"] in (store.ACTIVE, store.PROPOSED) and _own_or_manager(entry),
        "can_decide": entry["state"] == store.PROPOSED and allowed(WRITE),
    }


def _readable(context: ServiceContext, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from pheasant.services.graph import _identities

    admit = corrected.admitting(
        context.state, context.config.security, lambda: _identities(context, None, None)
    )
    return admit(entries) if admit else entries


def listing(context: ServiceContext, query: CorrectionQuery) -> dict[str, Any]:
    require_permission("knowledge.use")
    if query.state and query.state not in store.STATES:
        raise InvalidRequest(f"state is one of {', '.join(store.STATES)}")
    kb_id = context.knowledge_base(query.knowledge_base)
    try:
        instant = time_travel.parse(query.as_of)
    except time_travel.InvalidInstant as exc:
        raise InvalidRequest(str(exc)) from exc
    with kb_scope.bound(kb_id):
        entries = _readable(context, store.entries(context.state, kb_id, instant))
        counts = {state: 0 for state in store.STATES}
        for entry in entries:
            counts[entry["state"]] += 1
        chosen = [
            entry
            for entry in entries
            if (not query.state or entry["state"] == query.state)
            and (
                not query.source_name
                or any(
                    page["source"] == query.source_name
                    and (not query.path or page["path"] == query.path)
                    for page in entry["documents"]
                )
            )
        ]
        limit, offset = max(1, min(int(query.limit), 200)), max(0, int(query.offset))
        page = chosen[offset : offset + limit]
        return {
            "knowledge_base": kb_id,
            "as_of": instant,
            "total": len(chosen),
            "counts": counts,
            "can_correct": allowed(WRITE),
            "corrections": [_view(context, entry) for entry in page],
            "next_offset": offset + limit if offset + limit < len(chosen) else None,
        }


def of_document(context: ServiceContext, kb_id: str, source: str, path: str) -> list[dict]:
    return [
        corrected.brief(entry)
        for entry in store.entries(context.state, kb_id, time_travel.bound())
        if entry["state"] == store.ACTIVE and (source, path) in corrected.keys_of(entry)
    ]


def attach(context: ServiceContext, kb_id: str, query: str, payload: dict[str, Any]) -> None:
    entries = store.entries(context.state, kb_id, time_travel.bound())
    if not entries:
        return
    from pheasant.services.graph import _identities

    results = payload.get("results") or []
    admit = corrected.admitting(
        context.state, context.config.security, lambda: _identities(context, None, None)
    )
    found = corrected.matching(entries, query, results, admit)
    if not found:
        return
    for result in results:
        page = corrected.page_of(result)
        mine = [entry["id"] for entry in found if page in corrected.keys_of(entry)]
        if mine:
            result["corrected_by"] = mine
    payload["corrections"] = [corrected.brief(entry) for entry in found]


def _subjects(context: ServiceContext, kb_id: str, asked: Asked) -> list[dict[str, Any]]:
    from pheasant.extensions import installed_extensions

    if not allowed("sources.manage"):
        return []
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    for extension in installed_extensions():
        if extension.corrector is None:
            continue
        pages = [
            (str(one.get("source") or ""), str(one.get("path") or "")) for one in asked.documents
        ]
        named = " ".join(part for part in (asked.said, asked.question) if part)
        for source, path in [*extension.corrector.find(context, kb_id, named), *pages]:
            if len(found) >= MOST_SUBJECTS:
                break
            subject = extension.corrector.about(context, kb_id, source, path)
            if subject:
                key = (extension.id, str(subject["source"]), str(subject["id"]))
                found.setdefault(key, {"extension": extension.id, **subject})
    return list(found.values())


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def value_in(said: str) -> str:
    found = _VALUE.search(said.strip().rstrip("."))
    return _APPROXIMATE.sub("", found[1]).strip(" \"'") if found else ""


def _suggested(
    said: str, question: str | None, subjects: list[dict[str, Any]]
) -> dict[str, Any] | None:
    best: tuple[int, int, str] | None = None
    for place, subject in enumerate(subjects):
        for one in subject["fields"]:
            names = [_words(str(name)) for name in (one["label"], one["key"], *one["words"])]
            for text, weight in ((said, 10), (question or "", 1)):
                spoken = _words(text)
                hit = max((len(name) for name in names if name and name <= spoken), default=0)
                if hit and (best is None or hit * weight > best[0]):
                    best = (hit * weight, place, str(one["key"]))
    if best is None:
        return None
    return {"subject": best[1], "field": best[2], "value": value_in(said) or said}


def _wrong(answer: str | None, correct: str) -> str:
    best, held = "", 0
    wanted = corrected._stems(correct)
    for sentence in _SENTENCE.split(answer or ""):
        plain = _MARK.sub("", sentence).strip(" -*#|")
        shared = len(wanted & corrected._stems(plain))
        if shared > held and len(plain) <= 500:
            best, held = plain, shared
    return best


def draft(context: ServiceContext, asked: Asked) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(asked.knowledge_base)
    with kb_scope.bound(kb_id):
        subjects = _subjects(context, kb_id, asked)
        return {
            "type": "correction",
            "said": asked.said,
            "correct": asked.said,
            "wrong": _wrong(asked.answer, asked.said),
            "question": asked.question,
            "answer_id": asked.answer_id,
            "documents": [
                {"source": page["source"], "path": page["path"]}
                for page in _documents(context, kb_id, asked.documents)
            ],
            "subjects": subjects,
            "suggested": _suggested(asked.said, asked.question, subjects),
            "can_correct": allowed(WRITE),
        }
