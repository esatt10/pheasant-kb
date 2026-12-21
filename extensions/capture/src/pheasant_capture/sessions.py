from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from pheasant_capture.gates import overlap

IDLE_SECONDS = 180.0
TOPIC_WORDS = 6
TOPIC_SHIFT = 0.1
TOPIC_KEEP = 40


def _day(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d")


def folder_of(session_id: str, started_at: float) -> str:
    return f"trail/{_day(started_at)}/{session_id}"


def shifted(topic: list[str], words: list[str]) -> bool:
    if len(topic) < TOPIC_WORDS or len(words) < TOPIC_WORDS:
        return False
    return overlap(topic, words) < TOPIC_SHIFT


def assign(state: Any, principal: str, kb_id: str, at: float, words: list[str]) -> tuple[str, str]:
    rows = state.rows(
        "SELECT * FROM trail_sessions WHERE principal=? AND started_at <= ?"
        " ORDER BY ended_at DESC LIMIT 1",
        (principal, at + IDLE_SECONDS),
    )
    last = dict(rows[0]) if rows else None
    if last is not None:
        topic = json.loads(last.get("topic_json") or "[]")
        idle = at - float(last["ended_at"])
        if idle <= IDLE_SECONDS and not shifted(topic, words):
            merged = list(dict.fromkeys([*words, *topic]))[:TOPIC_KEEP]
            state.execute(
                "UPDATE trail_sessions SET ended_at=?, events=events+1, topic_json=?"
                " WHERE session_id=?",
                (max(at, float(last["ended_at"])), json.dumps(merged), last["session_id"]),
            )
            return str(last["session_id"]), str(last["folder"])
    digest = hashlib.sha256(f"{principal}\x1f{at:.3f}\x1f{' '.join(words[:8])}".encode())
    session_id = f"s-{_day(at).replace('-', '')}-{digest.hexdigest()[:10]}"
    folder = folder_of(session_id, at)
    state.execute(
        "INSERT INTO trail_sessions(session_id, kb_id, principal, private_owner, folder,"
        " topic_json, started_at, ended_at, events) VALUES(?,?,?,?,?,?,?,?,1)"
        " ON CONFLICT(session_id) DO NOTHING",
        (session_id, kb_id, principal, principal, folder, json.dumps(words[:TOPIC_KEEP]), at, at),
    )
    return session_id, folder
