from __future__ import annotations

import logging
import math
import threading
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import stage_latency
from pheasant.telemetry.metrics import REGISTRY

logger = logging.getLogger(__name__)

BASE = 1.2
FLUSH_SECONDS = 30.0
MOST_ROWS = 20_000
TOTAL, UNNAMED = "total", "unnamed"
ANSWER, SEARCH, AGENT = "answer", "search", "agent"


def bucket_of(milliseconds: float) -> int:
    if milliseconds <= 1.0:
        return 0
    return math.ceil(math.log(milliseconds) / math.log(BASE) - 1e-9)


def upper(bucket: int) -> float:
    return BASE ** max(0, bucket)


def durations(report: dict[str, Any]) -> dict[str, float]:
    found: dict[str, float] = {}
    for one in report.get("stages") or []:
        name = str(one.get("stage") or "")
        found[name] = found.get(name, 0.0) + float(one.get("ms") or 0.0)
    found[TOTAL] = float(report.get("total_ms") or 0.0)
    found[UNNAMED] = float(report.get("unnamed_ms") or 0.0)
    for mark in ("first_passages", "first_words"):
        if f"{mark}_ms" in report:
            found[mark] = float(report[f"{mark}_ms"])
    return found


class StageLedger:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[stage_latency.Key, int] = {}
        self._flushed = time.monotonic()
        self._swept = ""
        self._writing = False

    def record(self, state: Any, kb_id: str, kind: str, report: dict[str, Any]) -> None:
        from pheasant.telemetry.usage import current_channel

        surface = current_channel() or "unattributed"
        day = datetime.now(UTC).date().isoformat()
        timed = durations(report)
        for name, milliseconds in timed.items():
            REGISTRY.observe(
                "pheasant_answer_stage_seconds",
                milliseconds / 1000.0,
                stage=name if kind == ANSWER else f"{kind}:{name}",
                surface=surface,
            )
        with self._lock:
            for name, milliseconds in timed.items():
                key = (kb_id, day, kind, surface, name, bucket_of(milliseconds))
                if key in self._rows or len(self._rows) < MOST_ROWS:
                    self._rows[key] = self._rows.get(key, 0) + 1
            due = time.monotonic() - self._flushed >= FLUSH_SECONDS and not self._writing
            if due:
                self._writing = True
        if due:
            threading.Thread(
                target=self._background, args=(state,), name="pheasant-stage-flush", daemon=True
            ).start()

    def _background(self, state: Any) -> None:
        try:
            self.flush(state)
        finally:
            with self._lock:
                self._writing = False

    def flush(self, state: Any) -> int:
        with self._lock:
            rows, self._rows = self._rows, {}
            self._flushed = time.monotonic()
        day = datetime.now(UTC).date().isoformat()
        try:
            if rows:
                stage_latency.add(state, rows)
            if self._swept != day:
                stage_latency.sweep(state)
                self._swept = day
        except Exception:
            logger.warning("stage times could not be written; kept for later", exc_info=True)
            with self._lock:
                for key, count in rows.items():
                    self._rows[key] = self._rows.get(key, 0) + count
            return 0
        return len(rows)


LEDGER = StageLedger()


def quantile(counts: dict[int, int], share: float) -> float | None:
    total = sum(counts.values())
    if not total:
        return None
    wanted, seen = share * total, 0
    for bucket in sorted(counts):
        held = counts[bucket]
        if seen + held >= wanted:
            low = upper(bucket - 1) if bucket > 0 else 0.0
            return round(low + (upper(bucket) - low) * ((wanted - seen) / held), 1)
        seen += held
    return round(upper(max(counts)), 1)
