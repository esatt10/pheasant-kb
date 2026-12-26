from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from pheasant.persistence import reconcile_outbox
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

logger = logging.getLogger(__name__)

STAGES = ("words", "meaning", "links")
READY, LOADING, WAITING, PAUSED, OFF = "ready", "loading", "waiting", "paused", "off"
FIRST_EVERY_SECONDS = 5.0
FIRST_LIMIT = 200
MEASURED_AFTER = 20
SETTLE_SECONDS = 3600.0

REASONS = {
    "other_load": "waiting for another load to finish",
    "indexer": "waiting for the indexer to start",
    "retry": "waiting to try again",
    "host": "the site asks for its pages to be read slowly",
    "spend_limit": "the spend limit is reached, so matching by meaning is paused",
    "no_key": "the embedding model has no working key",
    "rate_limit": "the embedding model's rate limit is reached",
    "provider_error": "the embedding model did not answer",
    "failed": "it could not be read three times in a row, so it is paused",
}

_first_at: dict[str, float] = {}


def until(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if value not in STAGES:
        raise InvalidRequest(f"until must be one of {', '.join(STAGES)}, not {value!r}")
    return str(value)


def reached(found: dict[str, Any] | None, stage: str) -> bool:
    if not found:
        return False
    if found["words"]["state"] != READY:
        return False
    return stage == "words" or found[stage]["state"] in (READY, OFF)


def percent(part: int, whole: int, done: bool) -> int:
    if done:
        return 100
    return min(99, max(0, int(100 * part / whole))) if whole > 0 else 0


def _counts(state: Any, table: str, names: list[str]) -> dict[str, int]:
    if not names:
        return {}
    clause, params = state.dialect.in_clause("source_id", names)
    rows = state.rows(
        f"SELECT source_id, COUNT(*) AS n FROM {table} WHERE {clause} GROUP BY source_id",
        tuple(params),
    )
    return {str(row["source_id"]): int(row["n"]) for row in rows}


def _expected(state: Any, names: list[str]) -> dict[str, int]:
    from pheasant.sync.lanes import EXPECTED_SCOPE

    if not names:
        return {}
    scopes = {EXPECTED_SCOPE.format(name=name): name for name in names}
    clause, params = state.dialect.in_clause("scope", list(scopes))
    rows = state.rows(
        f"SELECT scope, fingerprint FROM sync_fingerprints WHERE {clause}", tuple(params)
    )
    return {scopes[str(row["scope"])]: int(row["fingerprint"]) for row in rows}


def of(
    context: ServiceContext, names: Iterable[str], *, queue: dict[str, Any] | None = None
) -> dict[str, dict[str, Any]]:
    from pheasant.sync import failures
    from pheasant.sync.cancellation import running_by_source

    state = context.state
    wanted = sorted({str(name) for name in names if name})
    if not wanted:
        return {}
    clause, params = state.dialect.in_clause("id", wanted)
    rows = {
        str(row["id"]): row
        for row in state.rows(
            f"SELECT id, last_indexed_at FROM sources WHERE {clause}", tuple(params)
        )
    }
    kb = context.config.knowledge_base_id
    owed = {row["source_id"]: row for row in reconcile_outbox.meaning_owed(state, kb)}
    linking = set(reconcile_outbox.lag(state, kb)["sources"])
    stopped = failures.paused(state)
    running = running_by_source(state, list(rows))
    first = [name for name, row in rows.items() if not row["last_indexed_at"]]
    documents, expected = _counts(state, "artifacts", first), _expected(state, first)
    passages = _counts(state, "chunks", [name for name in rows if name in owed])
    embeds = bool(context.config.search.embeddings.enabled)
    tasks = {str(task.get("source")): task for task in (queue or {}).get("tasks") or []}
    found: dict[str, dict[str, Any]] = {}
    for name, row in rows.items():
        loaded = bool(row["last_indexed_at"])
        done, total = documents.get(name, 0), expected.get(name, 0)
        words = {
            "state": READY if loaded else LOADING if name in running or done else WAITING,
            "percent": percent(done, total, loaded),
            "documents": None if loaded else done,
            "of": None if loaded else total or None,
            **({} if loaded else _words_left(running.get(name), done, total)),
        }
        debt = owed.get(name)
        left, held = int((debt or {}).get("left") or 0), passages.get(name, 0)
        blocked = (debt or {}).get("blocked")
        if not embeds:
            meaning = {"state": OFF, "percent": None, "left": 0}
        else:
            settled = loaded and debt is None
            meaning = {
                "state": READY if settled else PAUSED if blocked else LOADING,
                "percent": percent(max(0, held - left), held, settled),
                "left": left,
                **({} if settled or blocked else _meaning_left(debt, left, held)),
            }
        links = {
            "state": LOADING if name in linking or not loaded else READY,
            "percent": 100 if loaded and name not in linking else None,
        }
        found[name] = {
            "coverage": {"words": words, "meaning": meaning, "links": links},
            "waiting_for": _waiting(
                name, name in running, blocked, stopped.get(name), tasks.get(name), running
            ),
        }
    if any(item["waiting_for"] == {"reason": "other_load"} for item in found.values()):
        busy = _busiest(state)
        for name, item in found.items():
            if item["waiting_for"] == {"reason": "other_load"}:
                item["waiting_for"] = (
                    _reason("other_load", busy) if busy and busy != name else _reason("indexer")
                )
    return found


def _elapsed(since: Any) -> float:
    from datetime import UTC, datetime

    try:
        started = datetime.fromisoformat(str(since))
    except ValueError:
        return 0.0
    started = started if started.tzinfo else started.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - started).total_seconds())


def _words_left(run: dict[str, Any] | None, done: int, total: int) -> dict[str, Any]:
    from pheasant.services import address_check as rates

    if not run or not total:
        return {"remaining_seconds": None, "slow": False}
    spent, left = _elapsed(run["started_at"]), max(0, total - done)
    usual = rates.span(total * rates.PASSAGES_PER_FILE, rates.WORDS_PER_SECOND)
    if done >= MEASURED_AFTER and spent > 0:
        expected = left * spent / done
        span = {"low": round(expected * 0.7), "high": max(1, round(expected * 1.6))}
    else:
        span = rates.span(left * rates.PASSAGES_PER_FILE, rates.WORDS_PER_SECOND)
    return {"remaining_seconds": span, "slow": spent > usual["high"]}


def _meaning_left(debt: dict[str, Any] | None, left: int, held: int) -> dict[str, Any]:
    from pheasant.services import address_check as rates

    if not debt or not left:
        return {"remaining_seconds": None, "slow": False}
    usual = rates.span(held, rates.MEANING_PER_SECOND)
    return {
        "remaining_seconds": rates.span(left, rates.MEANING_PER_SECOND),
        "slow": _elapsed(debt.get("created_at")) > usual["high"],
    }


def _reason(code: str, source: str | None = None) -> dict[str, Any]:
    return {"reason": code, "source": source, "detail": REASONS[code]}


def _busiest(state: Any) -> str | None:
    from pheasant.sync.cancellation import _stale_before
    from pheasant.sync.locks import SOURCE_STALE_SECONDS

    rows = state.rows(
        "SELECT source_id FROM sync_runs WHERE heartbeat_at >= ? ORDER BY started_at LIMIT 1",
        (_stale_before(SOURCE_STALE_SECONDS),),
    )
    return str(rows[0]["source_id"]) if rows else None


def _waiting(
    name: str,
    active: bool,
    blocked: str | None,
    stopped: dict[str, Any] | None,
    task: dict[str, Any] | None,
    running: dict[str, Any],
) -> dict[str, Any] | None:
    if stopped is not None and not active:
        from pheasant.sync.failures import WORDS

        return {**_reason("failed"), "cause": stopped["reason"], "fix": WORDS[stopped["reason"]]}
    if task is not None and not active:
        if task.get("state") == "retry_scheduled":
            return _reason("retry")
        if task.get("state") == "awaiting_claim":
            return {"reason": "other_load"}
    return _reason(blocked) if blocked in REASONS else None


def load_receipt(context: ServiceContext, name: str) -> dict[str, Any] | None:
    from pheasant.services import address_check
    from pheasant.services.sync_wait import last_sync

    state = context.state
    synced = last_sync(state, name)
    if not synced:
        return None
    clause = "SELECT COUNT(*) AS n, SUM(token_estimate) AS tokens FROM chunks WHERE source_id=?"
    held = state.rows(clause, (name,))[0]
    documents = state.rows("SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (name,))
    span = state.rows(
        "SELECT created_at, done_at FROM reconcile_outbox"
        " WHERE kb_id=? AND source_id=? AND kind=? AND done_at IS NOT NULL",
        (context.config.knowledge_base_id, name, reconcile_outbox.MEANING),
    )
    tokens = int(held["tokens"] or 0)
    return {
        "documents": int(documents[0]["n"]),
        "passages": int(held["n"]),
        "left_out": synced["unreadable_items"],
        "left_out_sample": synced["unreadable"],
        "words_seconds": _between(synced["started_at"], synced["finished_at"]),
        "meaning_seconds": _between(span[0]["created_at"], span[0]["done_at"]) if span else None,
        "cost_at_most": address_check.embedding_cost(context, tokens),
    }


def _between(start: Any, end: Any) -> float | None:
    from datetime import datetime

    try:
        spent = datetime.fromisoformat(str(end)) - datetime.fromisoformat(str(start))
    except (TypeError, ValueError):
        return None
    return round(max(0.0, spent.total_seconds()), 1)


def one(context: ServiceContext, name: str) -> dict[str, Any]:
    return of(context, [name]).get(name) or {"coverage": None, "waiting_for": None}


def meaning_behind(
    context: ServiceContext, names: Iterable[str], vectors: bool = True
) -> list[dict[str, Any]]:
    if not vectors:
        return []
    wanted = set(names)
    owed = reconcile_outbox.meaning_owed(context.state, context.config.knowledge_base_id)
    return [
        {"source": row["source_id"], "passages": row["left"], "reason": row.get("blocked")}
        for row in owed
        if row["source_id"] in wanted
    ]


def settle(
    context: ServiceContext,
    names: Iterable[str],
    note: Callable[[int], None],
    *,
    every: float = 2.0,
    at_most: float = SETTLE_SECONDS,
) -> None:
    wanted, deadline = list(names), time.monotonic() + at_most
    while time.monotonic() < deadline:
        behind = meaning_behind(context, wanted)
        if not behind or all(row["reason"] for row in behind):
            return
        note(sum(int(row["passages"] or 0) for row in behind))
        time.sleep(every)


def loading(
    context: ServiceContext,
    kb_id: str,
    only: Iterable[str] | None = None,
    exclude: Iterable[str] = (),
) -> list[dict[str, Any]]:
    from pheasant.services import kb_scope
    from pheasant.sync.cancellation import _stale_before
    from pheasant.sync.locks import SOURCE_STALE_SECONDS

    state, configured = context.state, context.config.knowledge_base_id
    owed = {row["source_id"] for row in reconcile_outbox.meaning_owed(state, configured)}
    first = {
        str(row["source_id"])
        for row in state.rows(
            "SELECT s.id AS source_id FROM sources s WHERE s.last_indexed_at IS NULL AND ("
            "EXISTS (SELECT 1 FROM sync_runs r WHERE r.source_id=s.id AND r.heartbeat_at >= ?)"
            " OR EXISTS (SELECT 1 FROM sync_requests q"
            " WHERE q.source_id=s.id AND q.finished_at IS NULL))",
            (_stale_before(SOURCE_STALE_SECONDS),),
        )
    }
    names = owed | first
    if only is not None:
        names &= set(only)
    names -= set(exclude)
    names = {name for name in names if kb_scope.owns(state, kb_id, name, configured)}
    found = of(context, names)
    return [
        {"source": name, **item}
        for name, item in sorted(found.items())
        if not (reached(item["coverage"], "words") and reached(item["coverage"], "meaning"))
    ]


def attach(
    context: ServiceContext,
    payload: dict[str, Any],
    kb_id: str,
    only: Iterable[str] | None = None,
    exclude: Iterable[str] = (),
    hits: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    try:
        behind = loading(context, kb_id, only, exclude)
    except Exception:  # noqa: BLE001 - a note beside the result, never its failure
        logger.warning("could not say which sources are still loading", exc_info=True)
        return payload
    if behind:
        payload["loading"] = behind
        found = payload.get("citations") or [] if hits is None else hits
        _want_first(context, {item["source"] for item in behind}, found)
    return payload


def _want_first(context: ServiceContext, names: set[str], hits: Iterable[dict[str, Any]]) -> None:
    now = time.monotonic()
    wanted: dict[str, list[str]] = {}
    for hit in hits:
        source = str(hit.get("source_id") or (hit.get("provenance") or {}).get("source_id") or "")
        chunk = hit.get("chunk_id")
        if chunk and source in names and now - _first_at.get(source, 0.0) >= FIRST_EVERY_SECONDS:
            wanted.setdefault(source, []).append(str(chunk))
    if not wanted:
        return
    _first_at.update(dict.fromkeys(wanted, now))
    kb = context.config.knowledge_base_id

    def note() -> None:
        try:
            for source, chunks in wanted.items():
                reconcile_outbox.want_first(context.state, kb, source, chunks[:FIRST_LIMIT])
        except Exception:  # noqa: BLE001 - an order, never the work itself
            logger.debug("could not note passages to embed first", exc_info=True)

    from contextvars import copy_context

    threading.Thread(target=copy_context().run, args=(note,), daemon=True).start()
