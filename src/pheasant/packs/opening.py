from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import pack_tables
from pheasant.registry.kb_names import owner_of

logger = logging.getLogger(__name__)

OPENING = "opening"
CATCHING_UP = "catching_up"
TEXT_ONLY = "text_only"
READY = "ready"
FINISHED = (READY, TEXT_ONLY)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def after_sync(engine: Any, source_name: str, mode: str, result: Any) -> None:
    held = next((s for s in engine.config.sources if s.name == source_name), None)
    if held is None or held.type.value != "pack":
        return
    kb_id = owner_of(source_name, engine.config.knowledge_base_id)
    state = engine.state
    rows = state.rows("SELECT * FROM opened_packs WHERE kb_id=?", (kb_id,))
    if not rows:
        return
    detail = json.loads(rows[0]["detail_json"] or "{}")
    names = list(detail.get("sources") or [])
    if not names or not all(_read(state, name) for name in names):
        return
    if rows[0]["status"] == OPENING:
        set_status(state, kb_id, CATCHING_UP if engine.vectors is not None else TEXT_ONLY)
        state.execute(
            "UPDATE knowledge_base_lifecycle SET status='active', updated_at=? "
            "WHERE kb_id=? AND status='opening'",
            (_now(), kb_id),
        )
    if detail.get("index") == "pack":
        set_status(state, kb_id, READY, passages_waiting=0)
        return
    if engine.vectors is None:
        return
    embed_rest(engine, kb_id, names, detail)


def _read(state: Any, name: str) -> bool:
    row = state.get_source(name)
    return bool(row and row.get("last_indexed_at"))


def embed_rest(engine: Any, kb_id: str, names: list[str], detail: dict[str, Any]) -> None:
    from pheasant.packs.connector import offer_vectors

    held = {source.name: source for source in engine.config.sources}
    for name in names:
        engine.vectors.release(name)
        if name in held:
            offer_vectors(engine, held[name], detail)
        engine.heal_vectors(name)
        engine.vectors.withdraw(name)
    missing = lacking(engine, names)
    behind = TEXT_ONLY if detail.get("model_usable") is False else CATCHING_UP
    set_status(engine.state, kb_id, behind if missing else READY, passages_waiting=missing)


def caught_up(engine: Any, source_name: str) -> None:
    kb_id = owner_of(source_name, engine.config.knowledge_base_id)
    rows = engine.state.rows(
        "SELECT detail_json FROM opened_packs WHERE kb_id=? AND status=?", (kb_id, CATCHING_UP)
    )
    if not rows:
        return
    names = list(json.loads(rows[0]["detail_json"] or "{}").get("sources") or [])
    missing = lacking(engine, names)
    set_status(engine.state, kb_id, CATCHING_UP if missing else READY, passages_waiting=missing)


def lacking(engine: Any, names: list[str]) -> int:
    missing = 0
    for name in names:
        ids = [
            str(row["id"])
            for row in engine.state.rows("SELECT id FROM chunks WHERE source_id=?", (name,))
        ]
        missing += len(set(ids) - set(engine.vectors.store.existing_ids(ids)))
    return missing


def set_status(state: Any, kb_id: str, status: str, **detail: Any) -> None:
    rows = state.rows("SELECT detail_json FROM opened_packs WHERE kb_id=?", (kb_id,))
    held = json.loads(rows[0]["detail_json"] or "{}") if rows else {}
    state.execute(
        "UPDATE opened_packs SET status=?, detail_json=?, updated_at=? WHERE kb_id=?",
        (status, json.dumps({**held, **detail}), _now(), kb_id),
    )
    pack_tables.forget_partial()
