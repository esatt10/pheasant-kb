from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from pheasant.search.criteria import Within
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import model
from pheasant_capture.ai_history.store import rows
from pheasant_capture.ai_history.views import JOINED, Filters, Scope
from pheasant_capture.service import _principal, normalize_url


def _voices(value: Any) -> list[str]:
    wanted = [value] if isinstance(value, str) else list(value or ())
    wrong = sorted(set(map(str, wanted)) - set(model.VOICES))
    if wrong:
        raise InvalidRequest(f"voices are {', '.join(model.VOICES)}; got {', '.join(wrong)}")
    return wanted


def within(context: Any, given: Mapping[str, Any]) -> Within:
    scope = Scope(
        context.state,
        _principal(),
        Filters(
            channel=given.get("channel"),
            topic=given.get("topic"),
            since=given.get("since"),
            until=given.get("until"),
        ),
    )
    clauses, params = scope.turns()
    if voices := _voices(given.get("voices")):
        clause, wanted = context.state.dialect.in_clause("t.voice", voices)
        clauses.append(clause)
        params += wanted
    sql = f"SELECT t.artifact_id{JOINED} WHERE {' AND '.join(clauses)}"

    def holds(ids: list[str]) -> set[str]:
        clause, wanted = context.state.dialect.in_clause("t.artifact_id", ids)
        return {
            str(r["artifact_id"])
            for r in context.state.rows(f"{sql} AND {clause}", (*params, *wanted))
        }

    return Within(sql, params, holds)


def day_of(at: float) -> str:
    moment = datetime.fromtimestamp(at, UTC)
    return f"{moment.day} {moment:%B %Y}"


def label(state: Any, hits: list[dict[str, Any]]) -> None:
    ids: dict[str, list[dict[str, Any]]] = {}
    for hit in hits:
        found = Within.id_of(hit)
        path = str(hit.get("relative_path") or "")
        if f":{model.SOURCE_NAME}:cv_" not in found and f"~{model.SOURCE_NAME}:cv_" not in found:
            if not path.startswith("cv_") or "/tn_" not in path:
                continue
            found = f"file:{hit.get('source_id')}:{path}:branch=none"
        ids.setdefault(found, []).append(hit)
    if not ids:
        return
    clause, params = state.dialect.in_clause("t.artifact_id", list(ids))
    for row in rows(
        state,
        "SELECT t.artifact_id, t.turn_id, t.conversation_id, t.voice, t.product, t.model,"
        " t.speaker, t.at, t.text, t.exchange, c.title, m.mark FROM ai_turns t"
        " JOIN ai_conversations c ON c.conversation_id=t.conversation_id"
        f" LEFT JOIN ai_turn_marks m ON m.turn_id=t.turn_id WHERE {clause}",
        params,
    ):
        said = attribution(row)
        if row["voice"] == "assistant":
            original = _original(state, str(row["text"]))
            if original:
                said["original"] = original
        for hit in ids[str(row["artifact_id"])]:
            hit["title"] = row["title"]
            hit["attribution"] = said


def attribution(row: dict[str, Any]) -> dict[str, Any]:
    product = model.PRODUCTS[str(row["product"])]
    voice = str(row["voice"])
    name = {
        "you": "you",
        "assistant": str(row.get("speaker") or product),
        "tool": f"a tool in {product}",
        "other": str(row.get("speaker") or "someone else"),
        "product": product,
    }[voice]
    words = model.VOICE_WORDS[voice]
    pasted = voice == "you" and model.may_be_pasted(str(row["text"]))
    label_text = f"{words}, in {product}, {day_of(float(row['at']))}"
    if pasted:
        label_text += ", may be pasted"
    if row.get("mark") == "wrong":
        label_text += ", you marked this wrong"
    if row.get("mark") == "confirmed":
        label_text += ", you confirmed this"
    return {
        "voice": voice,
        "said": words,
        "name": name,
        "product": product,
        "model": row.get("model"),
        "at": model.iso(row["at"]),
        "label": label_text,
        "quoted": voice in ("tool", "other", "product"),
        "confirmed": row.get("mark") == "confirmed",
        "wrong": row.get("mark") == "wrong",
        "conversation": row["conversation_id"],
        "turn": row["turn_id"],
        "exchange": int(row["exchange"]),
        "open": f"/ai-history?open={row['conversation_id']}&turn={row['turn_id']}",
        "may_be_pasted": pasted,
    }


def _original(state: Any, text: str) -> dict[str, Any] | None:
    norms = []
    for link in model.LINK.findall(text)[:20]:
        try:
            norms.append(normalize_url(link.rstrip(".,;:")))
        except InvalidRequest:
            continue
    if not norms:
        return None
    clause, params = state.dialect.in_clause("c.url_norm", norms)
    found = rows(
        state,
        "SELECT c.source_id, c.relative_path, c.title, c.url, a.id FROM capture_items c"
        " JOIN artifacts a ON a.source_id=c.source_id AND a.relative_path=c.relative_path"
        f" WHERE c.principal=? AND c.deleted_at IS NULL AND {clause} LIMIT 1",
        (_principal(), *params),
    )
    if not found:
        clause, params = state.dialect.in_clause("a.path", [*norms, *(f"{n}/" for n in norms)])
        found = rows(
            state,
            "SELECT a.source_id, a.relative_path, a.path AS title, a.path AS url, a.id"
            f" FROM artifacts a WHERE a.acl IS NULL AND {clause} LIMIT 1",
            params,
        )
    if not found:
        return None
    row = found[0]
    return {
        "node_id": row["id"],
        "source_id": row["source_id"],
        "relative_path": row["relative_path"],
        "title": row["title"],
        "url": row["url"],
    }
