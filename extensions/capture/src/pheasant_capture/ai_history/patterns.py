from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant_capture.ai_history import model, settings, views
from pheasant_capture.ai_history.errors import HistoryOff
from pheasant_capture.ai_history.store import rows
from pheasant_capture.ai_history.views import JOINED, Filters, Scope
from pheasant_capture.service import _principal

ASKED_AGAIN = 3
SAID = r"trim(regexp_replace(lower(t.text), '[^[:alnum:]]+', ' ', 'g'))"
COLUMNS = {
    "id": "VARCHAR",
    "at": "VARCHAR",
    "voice": "VARCHAR",
    "speaker": "VARCHAR",
    "product": "VARCHAR",
    "model": "VARCHAR",
    "text": "VARCHAR",
    "exchange": "BIGINT",
    "conversation_id": "VARCHAR",
    "conversation": "VARCHAR",
    "channel_id": "VARCHAR",
    "channel": "VARCHAR",
    "topics": "VARCHAR",
    "session_id": "VARCHAR",
    "session_guessed": "BOOLEAN",
    "mark": "VARCHAR",
    "route": "VARCHAR",
    "schema": "VARCHAR",
}


def _line(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "turn": row["turn_id"],
        "text": model.first_words(str(row["text"]), 240),
        "speaker": views.speaker(row),
        "at": model.iso(row["at"]),
        "conversation": {"id": row["conversation_id"], "title": row["title"]},
    }


def read(context: ServiceContext, given: Filters) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    state = context.state
    clauses, params = Scope(state, principal, given).turns()
    where = " AND ".join(clauses)
    counts = rows(
        state,
        "SELECT t.product, COUNT(DISTINCT (t.conversation_id, t.exchange)) AS exchanges,"
        " COUNT(DISTINCT t.conversation_id) AS conversations, MIN(t.at) AS first, MAX(t.at) AS last"
        f"{JOINED} WHERE {where} GROUP BY t.product ORDER BY exchanges DESC",
        params,
    )
    return {
        "view": "patterns",
        "products": [
            {
                "id": r["product"],
                "name": model.PRODUCTS[str(r["product"])],
                "exchanges": int(r["exchanges"]),
                "conversations": int(r["conversations"]),
                "from": model.iso(r["first"]),
                "to": model.iso(r["last"]),
            }
            for r in counts
        ],
        "asked_again": _asked_again(state, where, params),
        "disagreed": _disagreed(state, where, params),
        "never_confirmed": _never_confirmed(state, where, params),
    }


def _asked_again(state: Any, where: str, params: list[Any]) -> list[dict[str, Any]]:
    found = rows(
        state,
        f"SELECT {SAID} AS said, COUNT(*) AS times, MAX(t.at) AS last,"
        " COUNT(DISTINCT t.product) AS products,"
        " (array_agg(t.turn_id ORDER BY t.at DESC))[1:5] AS turns"
        f"{JOINED} WHERE {where} AND t.voice='you' AND length(t.text) BETWEEN 15 AND 400"
        " GROUP BY 1 HAVING COUNT(DISTINCT t.conversation_id) >= ? ORDER BY times DESC, last DESC"
        " LIMIT 20",
        (*params, ASKED_AGAIN),
    )
    lines = _lines(state, [t for r in found for t in r["turns"]])
    return [
        {
            "times": int(r["times"]),
            "products": int(r["products"]),
            "last_at": model.iso(r["last"]),
            "asked": [lines[t] for t in r["turns"] if t in lines],
        }
        for r in found
    ]


def _lines(state: Any, ids: list[str]) -> dict[str, dict[str, Any]]:
    clause, params = state.dialect.in_clause("t.turn_id", sorted(set(ids)))
    return {
        str(r["turn_id"]): _line(r)
        for r in rows(state, f"SELECT t.*, c.title{JOINED} WHERE {clause}", params)
    }


def _disagreed(state: Any, where: str, params: list[Any]) -> list[dict[str, Any]]:
    found = rows(
        state,
        f"WITH mine AS (SELECT t.turn_id, t.artifact_id{JOINED} WHERE {where}"
        " AND t.voice='assistant')"
        " SELECT a.turn_id AS one, b.turn_id AS two, e.claim, e.judged_at FROM evidence_stances e"
        " JOIN mine a ON a.artifact_id=e.a_document JOIN mine b ON b.artifact_id=e.b_document"
        " WHERE e.stance IN ('conflicting', 'opinions') ORDER BY e.judged_at DESC LIMIT 20",
        params,
    )
    lines = _lines(state, [t for r in found for t in (r["one"], r["two"])])
    return [
        {"about": r["claim"], "lines": [lines[r["one"]], lines[r["two"]]]}
        for r in found
        if r["one"] in lines and r["two"] in lines
    ]


def _never_confirmed(state: Any, where: str, params: list[Any]) -> list[dict[str, Any]]:
    return [
        {**_line(r), "times": int(r["used"])}
        for r in rows(
            state,
            f"SELECT t.*, c.title{JOINED} WHERE {where} AND t.voice='assistant' AND t.used>0"
            " AND NOT EXISTS (SELECT 1 FROM ai_turn_marks m WHERE m.turn_id=t.turn_id)"
            " ORDER BY t.used DESC, t.at DESC LIMIT 20",
            params,
        )
    ]


def parquet(context: ServiceContext) -> Path:
    require_permission("knowledge.use")
    from pheasant.services.source_export import parquet_of

    principal = _principal()
    if not settings.load(context.state, principal).get("source"):
        raise HistoryOff()
    with tempfile.NamedTemporaryFile(
        prefix="pheasant-ai-history-", suffix=".parquet", delete=False
    ) as out:
        path = Path(out.name)
        try:
            parquet_of(_records(context.state, principal), COLUMNS, out)
        except BaseException:
            out.close()
            path.unlink(missing_ok=True)
            raise
    return path


def _records(state: Any, principal: str) -> Iterator[dict[str, Any]]:
    scope = Scope(state, principal, Filters())
    after = None
    while page := views.turn_rows(state, scope, after, 2000, oldest=True):
        for r in page:
            yield {
                "id": r["turn_id"],
                "at": model.iso(r["at"]),
                "voice": r["voice"],
                "speaker": views.speaker(r),
                "product": r["product"],
                "model": r["model"],
                "text": r["text"],
                "exchange": int(r["exchange"]),
                "conversation_id": r["conversation_id"],
                "conversation": r["title"],
                "channel_id": r["in_channel"],
                "channel": r["channel_name"],
                "topics": json.dumps([t["name"] for t in r["topics"]], ensure_ascii=False),
                "session_id": r["session_id"],
                "session_guessed": not r["reported"],
                "mark": r["mark"],
                "route": r["route"],
                "schema": r["schema"],
            }
        after = (float(page[-1]["at"]), str(page[-1]["turn_id"]))
