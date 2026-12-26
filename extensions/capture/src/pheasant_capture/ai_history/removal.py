from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from pheasant.services import ServiceContext, kb_scope
from pheasant_capture.ai_history import model, store

DAY = 86400.0


def _now_text() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def take_out(
    context: ServiceContext, principal: str, chosen: dict[str, Any], turns: list[tuple[str, str]]
) -> Any:
    from pheasant.persistence import workspace_scope
    from pheasant.services.archive import _apply_removal
    from pheasant_capture.service import _owner_acting

    if not turns:
        return None
    source, kb_id = str(chosen["source"]), str(chosen["knowledge_base"])
    now = _now_text()
    items = [
        {
            "source_id": source,
            "relative_path": model.path_of(conversation, turn),
            "artifact_id": model.artifact_of(source, conversation, turn),
            "kind": "removed",
            "archived_at": now,
            "archived_by": principal,
        }
        for conversation, turn in turns
    ]
    ids = [i["artifact_id"] for i in items]
    one, params = context.state.dialect.in_clause("a_document", ids)
    two, more = context.state.dialect.in_clause("b_document", ids)
    with context.state.conn as conn:
        store.insert(conn, "archived_documents", items)
        conn.execute(f"DELETE FROM evidence_stances WHERE {one} OR {two}", (*params, *more))
        conn.execute("DELETE FROM answer_reuse WHERE sources LIKE ?", (f"%|{source}|%",))
    with (
        workspace_scope.pool(),
        kb_scope.bound_owner(context.state, kb_id),
        _owner_acting(context, kb_id),
    ):
        return _apply_removal(context, source)


def _turns(context: ServiceContext, conversation: str) -> list[tuple[str, str]]:
    return [
        (conversation, str(r["turn_id"]))
        for r in context.state.rows(
            "SELECT turn_id FROM ai_turns WHERE conversation_id=?", (conversation,)
        )
    ]


def hold(
    context: ServiceContext, principal: str, chosen: dict[str, Any], conversation: str, reason: str
) -> bool:
    with store.writing(context.state, principal) as conn:
        done = conn.execute(
            "UPDATE ai_conversations SET held_until=?, held_reason=?, revision=revision+1"
            " WHERE conversation_id=? AND principal=? AND held_until IS NULL",
            (time.time() + model.HOLD_DAYS * DAY, reason, conversation, principal),
        )
        if not done.rowcount:
            return False
        store.change(
            context.state,
            principal,
            str(chosen["source"]),
            action="held",
            kind="conversation",
            object_id=conversation,
            made_by="pheasant",
            after={"reason": reason, "days": model.HOLD_DAYS},
            conversation_id=conversation,
        )
    take_out(context, principal, chosen, _turns(context, conversation))
    return True


def release(
    context: ServiceContext, principal: str, chosen: dict[str, Any], conversation: str
) -> None:
    from pheasant_capture.service import _start_sync

    turns = _turns(context, conversation)
    source = str(chosen["source"])
    with store.writing(context.state, principal) as conn:
        conn.execute(
            "UPDATE ai_conversations SET held_until=NULL, held_reason=NULL, revision=revision+1"
            " WHERE conversation_id=? AND principal=?",
            (conversation, principal),
        )
        conn.execute(
            "DELETE FROM archived_documents WHERE source_id=? AND starts_with(relative_path, ?)",
            (source, f"{conversation}/"),
        )
        seqs = store.next_seq(context.state, len(turns))
        conn.executemany(
            "UPDATE ai_turns SET seq=? WHERE turn_id=?",
            [(seq, turn) for seq, (_c, turn) in zip(seqs, turns, strict=True)],
        )
        store.change(
            context.state,
            principal,
            source,
            action="restored",
            kind="conversation",
            object_id=conversation,
            made_by="pheasant",
            conversation_id=conversation,
        )
    _start_sync(context, str(chosen["knowledge_base"]), source)
