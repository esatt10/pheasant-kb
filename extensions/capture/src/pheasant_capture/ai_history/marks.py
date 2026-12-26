from __future__ import annotations

import time
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import settings, store
from pheasant_capture.ai_history.errors import HistoryNotFound, HistoryOff
from pheasant_capture.service import _principal

MARKS = {"confirm": "confirmed", "wrong": "wrong", "clear": None}
MAX_STATEMENT = 1000


def mark(context: ServiceContext, turn_id: str, given: str, note: str = "") -> dict[str, Any]:
    require_permission("knowledge.use")
    if given not in MARKS:
        raise InvalidRequest(f"mark is one of {', '.join(MARKS)}")
    principal = _principal()
    source = settings.load(context.state, principal).get("source")
    if not source:
        raise HistoryOff()
    row = store.one(
        context.state,
        "SELECT * FROM ai_turns WHERE turn_id=? AND principal=?",
        (turn_id, principal),
    )
    if row is None:
        raise HistoryNotFound("line", turn_id)
    before = store.one(
        context.state, "SELECT record_id FROM ai_turn_marks WHERE turn_id=?", (turn_id,)
    )
    record_id = None
    if given == "confirm":
        if row["voice"] != "assistant":
            raise InvalidRequest("only a line an assistant wrote needs confirming")
        record_id = _record(context, principal, row, note)
    with store.writing(context.state, principal) as conn:
        conn.execute("DELETE FROM ai_turn_marks WHERE turn_id=?", (turn_id,))
        if MARKS[given]:
            store.insert(
                conn,
                "ai_turn_marks",
                [
                    {
                        "turn_id": turn_id,
                        **store.owned(principal, str(source)),
                        "mark": MARKS[given],
                        "record_id": record_id,
                        "at": time.time(),
                    }
                ],
            )
        store.change(
            context.state,
            principal,
            str(source),
            action={"confirm": "confirmed", "wrong": "marked_wrong", "clear": "unmarked"}[given],
            kind="turn",
            object_id=turn_id,
            made_by=principal,
            conversation_id=row["conversation_id"],
        )
    if before and before["record_id"] and before["record_id"] != record_id:
        erase_records(context, principal, [str(before["record_id"])])
    return {"turn": turn_id, "mark": MARKS[given], "record": record_id}


def records_of(state: Any, turn_ids: list[str]) -> list[str]:
    clause, params = state.dialect.in_clause("turn_id", turn_ids)
    return [
        str(r["record_id"])
        for r in store.rows(
            state,
            f"SELECT record_id FROM ai_turn_marks WHERE record_id IS NOT NULL AND {clause}",
            tuple(params),
        )
    ]


def erase_records(context: ServiceContext, principal: str, record_ids: list[str]) -> None:
    from pheasant.services import artifact_records

    for record_id in record_ids:
        artifact_records.erase(context, record_id, principal)


def _record(context: ServiceContext, principal: str, row: dict[str, Any], note: str) -> str:
    from pheasant.services import artifact_records

    text = " ".join((note or str(row["text"])).split())[:MAX_STATEMENT]
    written = artifact_records.write(
        context,
        artifact_records.WriteRequest(
            text=text,
            scope="user",
            tags=("ai-history", str(row["conversation_id"]), str(row["turn_id"])),
            principal=principal,
            channel="ai-history",
        ),
    )
    return str(written["artifact_id"])
