from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import document_history, time_travel

logger = logging.getLogger(__name__)

SWEEP_BATCH = 500


def finish(engine: Any, source_name: str, mode: str, guard: Any) -> None:
    state = engine.state
    if not state.keep_history:
        return
    document_history.settle(state, source_name)
    screen = getattr(guard, "scanner", None)
    if screen is not None:
        wanted = None if mode == "full" else sorted(guard.masked_ids | guard.held_ids)
        if wanted is None or wanted:
            sweep(engine, source_name, screen, wanted)


def sweep(engine: Any, source_name: str, scanner: Any, artifact_ids: list[str] | None) -> int:
    state = engine.state
    after = ("", "")
    masked = 0
    withheld: set[str] = set()
    while True:
        rows = document_history.texts(state, source_name, artifact_ids, after, SWEEP_BATCH)
        if not rows:
            break
        changed: list[tuple[str, str, str]] = []
        for row in rows:
            text, count, actions = scanner._scan_text(  # noqa: SLF001 - same guard
                str(row["text"] or ""), row["start_line"], {}
            )
            if actions & {"hold", "block"}:
                withheld.add(str(row["artifact_id"]))
            elif count:
                changed.append((str(row["id"]), str(row["valid_from"]), text))
        if changed:
            document_history.rewrite(state, changed)
            masked += len(changed)
        after = (str(rows[-1]["id"]), str(rows[-1]["valid_from"]))
        if len(rows) < SWEEP_BATCH:
            break
    if withheld:
        with state.conn:
            document_history.purge_artifacts(state, sorted(withheld))
    if masked or withheld:
        logger.info(
            "source %s: masked %d past passage(s) and dropped the past versions of %d document(s)",
            source_name,
            masked,
            len(withheld),
        )
    return masked + len(withheld)


def cutoff(keep_days: int) -> str:
    return time_travel.stamp(datetime.now(UTC) - timedelta(days=keep_days))


def prune(state: Any, settings: Any) -> int:
    keep_days = getattr(settings, "keep_days", None)
    if not keep_days:
        return 0
    return document_history.prune(state, cutoff(int(keep_days)))
