from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA = """
-- Speech already made, so the same words in the same voice are paid for once
-- (`services/speech.py`). `making` belongs to one maker until it is ready.
CREATE TABLE IF NOT EXISTS speech_clips (
  id TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  voice TEXT NOT NULL,
  model TEXT NOT NULL,
  characters INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'making',
  maker TEXT NOT NULL,
  audio BYTEA,
  created_at TEXT NOT NULL,
  ready_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_speech_clips_age ON speech_clips(created_at);
"""

REQUIRED_COLUMNS = {"speech_clips": "ready_at"}
READY = "ready"


def _now() -> datetime:
    return datetime.now(UTC)


def clip_id(kb_id: str, provider: str, model: str, voice: str, text: str) -> str:
    return hashlib.sha256("\x1f".join((kb_id, provider, model, voice, text)).encode()).hexdigest()


def ready(state: Any, clip: str) -> bytes | None:
    rows = state.rows("SELECT audio FROM speech_clips WHERE id=? AND state='ready'", (clip,))
    return bytes(rows[0]["audio"]) if rows else None


def made(state: Any, clips: list[str]) -> set[str]:
    rows = state.rows(
        "SELECT id FROM speech_clips WHERE id = ANY(?::text[]) AND state='ready'", (clips,)
    )
    return {str(row["id"]) for row in rows}


def claim(state: Any, clip: str, maker: str, values: dict[str, Any], stale_seconds: float) -> bool:
    now = _now()
    return bool(
        state.execute_returning(
            "INSERT INTO speech_clips(id, kb_id, voice, model, characters, maker, created_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET maker=excluded.maker, "
            "created_at=excluded.created_at "
            "WHERE speech_clips.state='making' AND speech_clips.created_at < ? RETURNING id",
            (
                clip,
                *(values[name] for name in ("kb_id", "voice", "model", "characters")),
                maker,
                now.isoformat(),
                (now - timedelta(seconds=stale_seconds)).isoformat(),
            ),
        )
    )


def keep(state: Any, clip: str, maker: str, audio: bytes) -> bool:
    return bool(
        state.execute_returning(
            "UPDATE speech_clips SET state='ready', audio=?, ready_at=? "
            "WHERE id=? AND maker=? AND state='making' RETURNING id",
            (audio, _now().isoformat(), clip, maker),
        )
    )


def drop(state: Any, clip: str, maker: str) -> None:
    state.execute(
        "DELETE FROM speech_clips WHERE id=? AND maker=? AND state='making'", (clip, maker)
    )


def going(state: Any, clip: str) -> bool:
    return bool(state.rows("SELECT id FROM speech_clips WHERE id=?", (clip,)))
