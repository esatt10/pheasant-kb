from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


class StateReinforcementIndex:
    def __init__(self, state: Any):
        self.state = state

    def find(self, canon_digest: str, *, now: str) -> str | None:
        try:
            return self.state.find_canonical_record(canon_digest, now=now)
        except Exception:
            return None

    def foldable(self, record_id: str, *, now: str) -> str | None:
        try:
            return self.state.foldable_record(record_id, now=now)
        except Exception:
            return record_id

    def reinforce(self, record_id: str, *, submitted_text: str, now: datetime) -> None:
        when = now.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        try:
            self.state.reinforce_memory_record(record_id, submitted_text, when)
        except Exception:
            pass
