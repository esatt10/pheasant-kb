from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

SCOPE = "pack-attach:{name}"
WAITING = "waiting"
SHOWN = 20


def begin(state: Any, name: str, now: str) -> None:
    state.set_fingerprint(SCOPE.format(name=name), WAITING, now)


def settle(state: Any, name: str) -> None:
    state.clear_fingerprint(SCOPE.format(name=name))


def review(state: Any, name: str) -> dict[str, Any] | None:
    held = state.get_fingerprint(SCOPE.format(name=name))
    if not held:
        return None
    if held == WAITING:
        return {"status": "waiting"}
    return {"status": "needs_review", **json.loads(held)}


def gentle(engine: Any, name: str, mode: Any) -> Any:
    if mode == "full" and engine.state.get_fingerprint(SCOPE.format(name=name)):
        logger.info("source %s: its first sync since it was attached keeps what it has", name)
        return "incremental"
    return mode


def hold(engine: Any, name: str, gone: list[str], listed: int) -> bool:
    scope = SCOPE.format(name=name)
    if not engine.state.get_fingerprint(scope):
        return False
    from pheasant.ingestion.pipeline import utc_now

    if not gone:
        engine.state.clear_fingerprint(scope)
        return False
    engine.state.set_fingerprint(
        scope,
        json.dumps({"missing": len(gone), "listed": listed, "examples": gone[:SHOWN]}),
        utc_now(),
    )
    logger.warning(
        "source %s: %d document(s) from the pack are not in the attached place; removing none "
        "until someone confirms",
        name,
        len(gone),
    )
    return True
