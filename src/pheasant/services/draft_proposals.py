from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pheasant.assistant import claim_check, draft_writer
from pheasant.drafts import document as doc
from pheasant.services import ServiceContext, draft_checks
from pheasant.services import draft_store as store
from pheasant.services.errors import InvalidRequest

MOST = 5
ASK = (
    "A page this sentence cites has changed. Say what the passages say now and keep the rest of "
    "the sentence. If they no longer say anything about it, answer with nothing."
)


def stale(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        unit
        for _section, unit in doc.sentences(document)
        if unit.get("stale") and "cells" not in unit
    ]


def read(context: ServiceContext, draft_id: str, who: str | None) -> dict[str, Any]:
    return store.document_of(store.load(context, draft_id, who))


def propose(
    context: ServiceContext,
    document: dict[str, Any],
    check: Callable[[], None],
) -> list[dict[str, Any]]:
    llm = draft_checks.writer_model(context)
    if llm is None:
        raise InvalidRequest("no model is connected to rewrite a sentence")
    edits = []
    for unit in stale(document)[:MOST]:
        passages = draft_checks.passages_for(document, unit)
        if not passages:
            continue
        check()
        text = draft_writer.reworded(unit["text"], ASK, passages, llm)
        check()
        if not text or text == unit["text"]:
            continue
        edits.append(
            {
                "sentence": unit["id"],
                "before": unit["text"],
                "text": text,
                "seen": draft_checks.fingerprint(unit),
                "passages": passages,
            }
        )
    if not edits:
        return []
    judged = claim_check.check(
        [{"id": e["sentence"], "text": e["text"], "passages": e["passages"]} for e in edits], llm
    )
    check()
    return [
        {
            **{key: edit[key] for key in ("sentence", "before", "text", "seen")},
            "sources": [
                {"source": p.get("source"), "path": p.get("path"), "quote": str(p["text"])[:400]}
                for p in edit["passages"]
            ],
        }
        for edit in edits
        if judged.get(edit["sentence"], {}).get("state") == "backed"
    ]


def apply(
    context: ServiceContext, draft_id: str, request: dict[str, Any], who: str | None
) -> dict[str, Any]:
    edits = {str(edit["sentence"]): edit for edit in request.get("edits") or []}
    if not edits:
        raise InvalidRequest("choose at least one sentence")

    def change(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        for sentence, edit in edits.items():
            found = doc.find_sentence(document, sentence)
            if found is None or draft_checks.fingerprint(found[2]) != edit["seen"]:
                raise InvalidRequest("a sentence has changed since; read the draft again")
            text = doc.read_marks(" ".join(str(edit["text"]).split()))[0]
            if not text:
                raise InvalidRequest("a sentence cannot be empty")
            found[2]["text"] = text
            for key in ("check", "stale", "stale_by", "stale_note", "uncontested"):
                found[2].pop(key, None)

    record, _ = store.change(
        context,
        draft_id,
        who,
        change,
        expected=int(request["revision"]),
        undo="Use prepared changes",
    )
    return {"draft": draft_id, "revision": store.document_of(record)["revision"]}


def still_wanted(context: ServiceContext, draft_id: str, request: dict[str, Any]) -> bool | None:
    rows = context.state.rows(
        "SELECT payload_json FROM saved_artifacts WHERE id=? AND archived_at IS NULL", (draft_id,)
    )
    if not rows:
        return None
    import json

    document = json.loads(rows[0]["payload_json"])["draft"]
    wanted = {str(edit["sentence"]) for edit in request.get("edits") or []}
    wanted = wanted or set(request.get("sentences") or [])
    return bool(wanted & {unit["id"] for unit in stale(document)})
