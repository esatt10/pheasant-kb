from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import change_events

logger = logging.getLogger(__name__)

SCOPE = "source:{name}:failures"
PAUSE_AFTER = 3
SPACED_SECONDS = 600.0

NOT_FOUND, SIGN_IN, MISSING, TOO_LARGE = "not_found", "sign_in", "path_missing", "too_large"
NETWORK, OTHER = "network", "error"
DEFINITE = frozenset({NOT_FOUND, SIGN_IN, MISSING, TOO_LARGE})

_REASONS = (
    (NETWORK, ("could not resolve", "timed out", "timeout", "connection refused", "unreachable")),
    (
        SIGN_IN,
        (
            "rejected the configured token",
            "authentication failed",
            "permission denied",
            "unauthorized",
            "http 401",
            "http 403",
            "sign in again",
        ),
    ),
    (
        NOT_FOUND,
        (
            "could not read username",
            "repository not found",
            "remote branch",
            "not found",
            "http 404",
            "does not appear to be a git repository",
        ),
    ),
    (MISSING, ("path does not exist", "source path does not exist")),
    (TOO_LARGE, ("limit exceeded", "over its limit", "too many files")),
)

WORDS = {
    NOT_FOUND: "Nothing public at this address. It may be private, renamed or moved.",
    SIGN_IN: "The host refused the sign-in for this source.",
    MISSING: "The folder this source points at isn't there.",
    TOO_LARGE: "It is larger than the limit set for this source.",
    NETWORK: "The host could not be reached.",
    OTHER: "It could not be read.",
}

_QUEUED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pheasant_queued_sync", default=False
)
_STAGE: contextvars.ContextVar[dict[str, bool] | None] = contextvars.ContextVar(
    "pheasant_sync_stage", default=None
)


@contextmanager
def staged() -> Iterator[dict[str, bool]]:
    stage = {"known": False, "wrote": False}
    token = _STAGE.set(stage)
    try:
        yield stage
    finally:
        _STAGE.reset(token)


def reading() -> None:
    if (stage := _STAGE.get()) is not None:
        stage["known"] = True


def writing() -> None:
    if (stage := _STAGE.get()) is not None:
        stage["wrote"] = True


@contextmanager
def queued() -> Iterator[None]:
    token = _QUEUED.set(True)
    try:
        yield
    finally:
        _QUEUED.reset(token)


def reason_of(error: str) -> str:
    text = str(error or "").lower()
    return next((code for code, words in _REASONS if any(w in text for w in words)), OTHER)


def _identity(source: Any) -> str:
    repo = getattr(source, "repo", None)
    connector = getattr(source, "connector", None)
    parts = (
        getattr(source, "path", ""),
        getattr(repo, "clone_url", ""),
        getattr(repo, "clone_ref", ""),
        sorted(getattr(source, "urls", None) or []),
        getattr(connector, "connection", ""),
    )
    return hashlib.sha256(repr([str(part) for part in parts]).encode()).hexdigest()[:16]


def _same(error: str) -> str:
    return hashlib.sha256(re.sub(r"\d+", "#", str(error)).encode()).hexdigest()[:16]


def record_of(state: Any, name: str) -> dict[str, Any] | None:
    held = state.get_fingerprint(SCOPE.format(name=name))
    return json.loads(held) if held else None


def note(state: Any, source: Any, name: str, error: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    reason = reason_of(error)
    held = record_of(state, name) or {}
    if not held:
        change_events.sync_turned(state, name, True, reason)
    identity, same = _identity(source), _same(error)
    count = int(held.get("count") or 0)
    if held.get("identity") != identity or held.get("same") != same:
        count, held = 0, {}
    counted_at = held.get("counted_at")
    if reason in DEFINITE or not counted_at or _age(counted_at, now) >= SPACED_SECONDS:
        count, counted_at = count + 1, now.isoformat()
    record = {
        "identity": identity,
        "same": same,
        "reason": reason,
        "error": str(error)[:600],
        "count": count,
        "counted_at": counted_at,
        "first_at": held.get("first_at") or now.isoformat(),
        "paused": count >= PAUSE_AFTER,
    }
    state.set_fingerprint(SCOPE.format(name=name), json.dumps(record), now.isoformat())
    return record


def _age(stamp: str, now: datetime) -> float:
    return (now - datetime.fromisoformat(stamp)).total_seconds()


def clear(state: Any, name: str) -> None:
    scope = SCOPE.format(name=name)
    if state.get_fingerprint(scope) is not None:
        state.clear_fingerprint(scope)
        change_events.sync_turned(state, name, False)


def records(state: Any) -> dict[str, dict[str, Any]]:
    try:
        rows = state.rows(
            "SELECT scope, fingerprint, updated_at FROM sync_fingerprints"
            " WHERE scope LIKE 'source:%:failures'"
        )
    except Exception:  # noqa: BLE001 - no record is no pause
        return {}
    return {
        str(row["scope"])[len("source:") : -len(":failures")]: {
            **json.loads(row["fingerprint"]),
            "at": row["updated_at"],
        }
        for row in rows
    }


def paused(state: Any) -> dict[str, dict[str, Any]]:
    return {name: held for name, held in records(state).items() if held.get("paused")}


def not_paused(sources: list[Any], state: Any) -> list[Any]:
    held = paused(state) if state is not None else {}
    return [
        source
        for source in sources
        if source.name not in held or held[source.name].get("identity") != _identity(source)
    ]


def contained(engine: Any, name: str, work: Callable[[], Any]) -> Any:
    from pheasant.cancel_scope import Stopped
    from pheasant.job_snapshots import FAILED_SYNC_STATUSES
    from pheasant.persistence.commit_fence import FencedOut
    from pheasant.sync.cancellation import SyncCancelled
    from pheasant.sync.engine import SyncResult
    from pheasant.sync.locks import SourceLeaseError

    def source() -> Any:
        return next((s for s in engine.config.sources if s.name == name), None)

    try:
        result = work()
    except (Stopped, SyncCancelled, FencedOut, SourceLeaseError):
        raise
    except Exception as exc:
        held = note(engine.state, source(), name, str(exc))
        if not (held["paused"] and _QUEUED.get()):
            raise
        logger.warning("%s: paused after %d identical failures: %s", name, held["count"], exc)
        details = {"error": str(exc), "paused": True, "reason": held["reason"]}
        return SyncResult(name, 0, 0, *engine._graph_counts(), "failed", details)
    if result.status in FAILED_SYNC_STATUSES:
        error = str(result.details.get("error") or result.status)
        held = note(engine.state, source(), name, error)
        if held["paused"]:
            result.details.update(paused=True, reason=held["reason"])
    elif result.status not in {"skipped", "cancelled", "validated", "path_missing"}:
        clear(engine.state, name)
    return result
