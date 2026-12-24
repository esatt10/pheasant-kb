from __future__ import annotations

from typing import Any

from pheasant.assistant import claim_check, draft_writer
from pheasant.drafts import document as doc
from pheasant.services import ServiceContext, draft_checks
from pheasant.services import draft_evidence as evidence
from pheasant.services import draft_store as store
from pheasant.services.draft_store import Caller
from pheasant.services.errors import InvalidRequest

ACTIONS = ("trim", "find_support", "mine", "remove", "rewrite", "edit")
LABELS = {
    "trim": "Trim to source",
    "find_support": "Find support",
    "mine": "Mark as mine",
    "remove": "Remove a sentence",
    "rewrite": "Rewrite a sentence",
    "edit": "Edit a sentence",
}
CANDIDATES = 8


def fix(
    context: ServiceContext,
    draft_id: str,
    sentence_id: str,
    action: str,
    caller: Caller,
    *,
    text: str | None = None,
    instruction: str | None = None,
    expected: int | None = None,
    written_by: str = "person",
) -> dict[str, Any]:
    if action not in ACTIONS:
        raise InvalidRequest(f"action must be one of {', '.join(ACTIONS)}; got {action!r}")
    record = store.load(context, draft_id, caller.principal)
    document = store.document_of(record)
    found = doc.find_sentence(document, sentence_id)
    if found is None:
        raise InvalidRequest(f"this draft has no sentence {sentence_id}")
    unit = found[2]
    if action in {"trim", "rewrite"} and "cells" in unit:
        raise InvalidRequest("a table row can be edited, moved to your own view or removed")
    llm = draft_checks.writer_model(context, caller.credential)
    before = draft_checks.fingerprint(unit)
    outcome: dict[str, Any] = {"action": action, "sentence": sentence_id, "changed": True}
    if action == "trim":
        change = _trimmed(document, unit, llm)
    elif action == "find_support":
        change = _supported(context, record, document, unit, llm, caller, outcome)
    elif action == "rewrite":
        change = _rewritten(document, unit, instruction, llm)
    elif action == "edit":
        change = _edited(document, unit, text, written_by)
    else:
        change = {}
    if change is None:
        outcome["changed"] = False
        return _answered(record, outcome)

    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        held = doc.find_sentence(document, sentence_id)
        if held is None or draft_checks.fingerprint(held[2]) != before:
            raise InvalidRequest("this sentence has changed since; read the draft again")
        section, _block, unit = held
        if action == "remove":
            doc.drop_sentence(section, sentence_id)
            return
        if action == "mine":
            unit.update(origin="person", citations=[], edited=True)
            _forget_check(unit)
            return
        passages = change.pop("passages", None)
        if passages:
            change["citations"] = evidence.add_sources(document, passages)
            section["passages"] = list(dict.fromkeys([*section["passages"], *change["citations"]]))
        unit.update(change)
        _forget_check(unit)

    record, _ = store.change(
        context,
        draft_id,
        caller.principal,
        apply,
        expected=expected,
        undo=LABELS[action],
    )
    if action in {"trim", "find_support", "rewrite", "edit"}:
        record = recheck(context, draft_id, caller, llm, {sentence_id})
    return _answered(record, outcome)


def _forget_check(unit: dict[str, Any]) -> None:
    for key in ("check", "stale", "stale_by", "stale_note", "uncontested"):
        unit.pop(key, None)


def _answered(record: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
    document = store.document_of(record)
    found = doc.find_sentence(document, outcome["sentence"])
    outcome["revision"] = document["revision"]
    outcome["support"] = document.get("support")
    if found:
        outcome["result"] = {
            key: found[2].get(key) for key in ("id", "text", "citations", "origin", "state")
        }
        outcome["result"]["note"] = (found[2].get("check") or {}).get("note")
    return outcome


def recheck(
    context: ServiceContext, draft_id: str, caller: Caller, llm: Any, only: set[str] | None
) -> dict[str, Any]:
    document = store.document_of(store.load(context, draft_id, caller.principal))
    seen = draft_checks.fingerprints(document)
    found = draft_checks.judge(document, llm, only=only)

    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        draft_checks.record(document, found, seen)
        document["checked_by"] = claim_check.model_name(llm)

    return store.change(context, draft_id, caller.principal, apply, quiet=True)[0]


def _trimmed(document: dict[str, Any], unit: dict[str, Any], llm: Any) -> dict[str, Any]:
    passages = draft_checks.passages_for(document, unit)
    if not passages:
        raise InvalidRequest("this sentence cites nothing to trim to; find support for it first")
    text = draft_writer.trimmed(unit["text"], passages, llm)
    if not text:
        raise InvalidRequest(
            "its passage says nothing close enough to trim to; find support or mark it as yours"
        )
    return {"text": text}


def _rewritten(
    document: dict[str, Any], unit: dict[str, Any], instruction: str | None, llm: Any
) -> dict[str, Any]:
    if not str(instruction or "").strip():
        raise InvalidRequest("rewrite needs an instruction: what to change about the sentence")
    if llm is None:
        raise InvalidRequest("rewriting needs a connected model; edit the sentence instead")
    text = draft_writer.reworded(
        unit["text"], str(instruction), draft_checks.passages_for(document, unit), llm
    )
    if not text:
        raise InvalidRequest("the model sent nothing back; try again or edit the sentence")
    return {"text": text}


def _edited(
    document: dict[str, Any], unit: dict[str, Any], text: str | None, written_by: str
) -> dict[str, Any]:
    if not str(text or "").strip():
        raise InvalidRequest("edit needs the sentence's new text")
    if "cells" in unit:
        cells = [cell.strip() for cell in str(text).split("|")]
        if len(cells) != len(unit["cells"]):
            raise InvalidRequest(
                f"this row has {len(unit['cells'])} cells; separate their text with |"
            )
        change: dict[str, Any] = {
            "cells": [doc.read_marks(cell)[0] for cell in cells],
        }
        columns = next(
            block["columns"]
            for _section, block, held in [doc.find_sentence(document, unit["id"])]
            if held is not None
        )
        change["text"] = doc.row_text(columns, change["cells"])
    elif unit.get("text", "").count("\n"):
        change = {"text": str(text).strip("\n")}
    else:
        change = {"text": doc.read_marks(" ".join(str(text).split()))[0]}
    known = set(doc.source_by_index(document))
    marked = [n for n in doc.read_marks(str(text))[1] if n in known]
    citations = marked or list(unit["citations"])
    change["citations"] = citations
    if written_by == "person":
        change["edited"] = True
    if citations:
        change["origin"] = "source"
    else:
        change["origin"] = "person" if written_by == "person" else "added"
    return change


def _supported(
    context: ServiceContext,
    record: dict[str, Any],
    document: dict[str, Any],
    unit: dict[str, Any],
    llm: Any,
    caller: Caller,
    outcome: dict[str, Any],
) -> dict[str, Any] | None:
    passages, _withheld = evidence.gather(
        context,
        unit["text"],
        knowledge_base=document["knowledge_base"],
        principal=caller.principal,
        groups=caller.groups,
        scope=str(record["payload"].get("scope") or "org"),
        limit=CANDIDATES,
        within=document.get("within"),
    )
    own = {s["hash"] for s in draft_checks.passages_for(document, unit)}
    candidates = [p for p in passages if p["hash"] not in own]
    items = [
        {"id": str(n), "text": unit["text"], "passages": [{**passage, "index": 1}]}
        for n, passage in enumerate(candidates)
    ]
    judged = claim_check.check(items, llm)
    order = {"backed": 0, "partly": 1}
    ranked = sorted(
        (order[judged[item["id"]]["state"]], int(item["id"]))
        for item in items
        if judged[item["id"]]["state"] in order
    )
    if ranked and (ranked[0][0] == 0 or (unit["origin"] == "source" and unit["state"] != "partly")):
        chosen = candidates[ranked[0][1]]
        return {"origin": "source", "passages": [chosen]}
    outcome["note"] = "No passage in this knowledge base backs this sentence."
    if ranked:
        near = candidates[ranked[0][1]]
        outcome["note"] = "The closest passage backs only part of this sentence."
        outcome["closest"] = {"source": near["source"], "path": near["path"]}
    return None
