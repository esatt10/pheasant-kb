from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import model

OURS = "ai.pheasant.history"
VERSION = "ATIF-v2.0"
SOURCES = {
    "you": "user",
    "other": "user",
    "assistant": "agent",
    "tool": "agent",
    "product": "system",
}
TURN = (
    "session_id",
    "exchange",
    "exchange_key",
    "native_id",
    "voice",
    "speaker",
    "masked_json",
    "route",
    "reader",
    "schema",
    "seen_json",
    "aside",
    "used",
)
CALL = ("exchange_key", "target", "ok")


def moment(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _without_none(value: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in value.items() if v is not None}


def _line(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def lines(
    talk: dict[str, Any],
    turns: Iterable[dict[str, Any]],
    calls: Iterable[dict[str, Any]],
    at: float,
) -> Iterator[str]:
    talk_id = str(talk["conversation_id"])
    yield _line(
        {
            "type": "meta",
            "meta": {
                "schema_version": VERSION,
                "document_type": "events",
                "create_time": moment(at),
            },
        }
    )
    trajectory = {
        "title": talk["title"] or None,
        "agent": {"name": model.PRODUCTS[str(talk["product"])]},
        "parent_trajectory_id": talk["parent_id"] or talk["branch_of"],
    }
    yield _event(
        talk_id,
        f"{talk_id}-start",
        float(talk["started_at"]),
        1,
        trajectory=_without_none(trajectory),
    )
    entries = [(float(t["at"]), 0, str(t["turn_id"]), t) for t in turns]
    entries += [(float(c["at"]), 1, str(c["call_id"]), c) for c in calls]
    entries.sort(key=lambda e: e[:3])
    for seq, (when, kind, event_id, row) in enumerate(entries, start=2):
        step = _call(row) if kind else _turn(row)
        yield _event(talk_id, event_id, when, seq, step=step)


def _event(talk_id: str, event_id: str, at: float, seq: int, **payload: Any) -> str:
    event = {"event_id": event_id, "timestamp": moment(at), "seq": seq, **payload}
    return _line({"type": "event", "trajectory_id": talk_id, "event": event})


def _turn(row: dict[str, Any]) -> dict[str, Any]:
    own = _without_none({name: row[name] for name in TURN})
    own["label"] = model.VOICE_WORDS[str(row["voice"])]
    step: dict[str, Any] = {
        "source": SOURCES[str(row["voice"])],
        "content": [{"type": "text", "text": row["text"]}],
        "extensions": {OURS: {**own, "at": float(row["at"])}},
    }
    if row.get("model"):
        step["model"] = {"name": row["model"]}
    return step


def _call(row: dict[str, Any]) -> dict[str, Any]:
    own = _without_none({name: row[name] for name in CALL})
    action = {
        "action_id": row["call_id"],
        "type": "tool",
        "name": row["name"] or "tool",
        "arguments": {"target": row["target"]} if row["target"] else {},
        "extensions": {OURS: {**own, "at": float(row["at"])}},
    }
    if row["ok"] is not None and not row["ok"]:
        action["errored"] = True
    return {"source": "agent", "actions": [action]}


def read(data: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    turns, calls = [], []
    records = data.decode("utf-8", "replace").splitlines()
    for number, line in enumerate(records):
        try:
            record = json.loads(line)
        except ValueError as exc:
            if number == len(records) - 1:
                break
            raise InvalidRequest(f"line {number + 1} of a turn file isn't readable") from exc
        if not number and str((record.get("meta") or {}).get("schema_version")) < "ATIF-v2":
            raise InvalidRequest("a turn file isn't ATIF 2")
        event = record.get("event") if record.get("type") == "event" else None
        step = event.get("step") if isinstance(event, dict) else None
        if not isinstance(step, dict):
            continue
        own = (step.get("extensions") or {}).get(OURS)
        for action in step.get("actions") or []:
            held = (action.get("extensions") or {}).get(OURS)
            if held:
                calls.append(
                    {
                        "call_id": action["action_id"],
                        "name": action.get("name") or "",
                        **{name: held.get(name) for name in CALL},
                        "target": held.get("target") or "",
                        "at": float(held["at"]),
                    }
                )
        if own and own.get("voice") in model.VOICES:
            turns.append(
                {
                    "turn_id": event["event_id"],
                    **{name: own.get(name) for name in TURN},
                    "model": (step.get("model") or {}).get("name"),
                    "text": "".join(str(p.get("text") or "") for p in step.get("content") or []),
                    "at": float(own["at"]),
                }
            )
    return turns, calls
