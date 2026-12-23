from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import pack_tables
from pheasant.registry.kb_names import owner_of

logger = logging.getLogger(__name__)

WORST_DROP = 5.0
LOOKED_AT = 10
_HELD: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "pheasant_pack_switch", default=None
)


class SwitchHeld(RuntimeError):
    def __init__(self, before: float, after: float) -> None:
        super().__init__(
            f"the new version finds {after:.0f}% of the kept questions' documents and the "
            f"current one {before:.0f}%"
        )
        self.before = before
        self.after = after


class SwitchStopped(RuntimeError): ...


def held(name: str) -> Any:
    return (_HELD.get() or {}).get(name)


@contextmanager
def running(engine: Any, name: str, owner: str) -> Iterator[Any]:
    from pheasant.sync.cancellation import SyncRun

    already = held(name)
    if already is not None:
        yield already
        return
    with SyncRun(engine.state, name, owner=owner) as run:
        yield run


def later(engine: Any, callback: Callable[[], Any]) -> Any:
    if engine.state.backend.after_commit(callback):
        return None
    return callback()


def pending_of(state: Any, kb_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    rows = state.rows("SELECT * FROM opened_packs WHERE kb_id=?", (kb_id,))
    if not rows:
        return None
    detail = json.loads(rows[0]["detail_json"] or "{}")
    return (dict(rows[0]), detail) if detail.get("pending") else None


def _aside(hook: Any) -> tuple[Any, ThreadPoolExecutor | None]:
    if hook is None:
        return None, None
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pheasant-pack-progress")

    def tell(*args: Any, **kwargs: Any) -> None:
        pool.submit(contextvars.copy_context().run, hook, *args, **kwargs)

    return tell, pool


def run(engine: Any, source_name: str, mode: str, options: dict[str, Any]) -> Any:
    if mode == "validate_only" or _HELD.get() is not None:
        return None
    from pheasant.registry.source_registry import SourceRegistry

    if "~" not in source_name:
        return None
    SourceRegistry(engine.config, engine.state).adopt(source_name)
    source = next((s for s in engine.config.sources if s.name == source_name), None)
    if source is None or source.type.value != "pack":
        return None
    kb_id = owner_of(source_name, engine.config.knowledge_base_id)
    found = pending_of(engine.state, kb_id)
    if found is None:
        return None
    old = list(found[1].get("sources") or [])
    names = sorted({*old, *(p["name"] for p in found[1]["pending"]["payloads"])})
    with ExitStack() as locks:
        runs: dict[str, Any] = {}
        for name in names:
            owner = locks.enter_context(engine._source_write_lock(name))
            runs[name] = locks.enter_context(running(engine, name, owner))
        found = pending_of(engine.state, kb_id)
        if found is not None:
            return _guarded(engine, source_name, kb_id, *found, runs, options)
    return None


def _guarded(
    engine: Any,
    source_name: str,
    kb_id: str,
    row: dict[str, Any],
    detail: dict[str, Any],
    runs: dict[str, Any],
    options: dict[str, Any],
) -> Any:
    if any(run.predecessor_died for run in runs.values()):
        for name in detail.get("sources") or []:
            engine.reconcile_node_index(name, missing=True)
    before = _score(engine, detail)
    kept = list(engine.config.sources)
    token = _HELD.set(runs)
    hook, pool = _aside(options.get("on_progress"))
    results: dict[str, Any] = {}
    try:
        with engine._sync_mutex, engine.state.backend.atomic():
            engine._ensure_persisted_graph_loaded()
            _apply(engine, kb_id, row, detail, {**options, "on_progress": hook}, results)
            after = _score(engine, detail)
            if before is not None and after is not None and before - after > WORST_DROP:
                if not detail["pending"].get("accept_worse"):
                    raise SwitchHeld(before, after)
    except BaseException as failure:
        engine.config.sources = kept
        try:
            engine.reload_graph()
        finally:
            _record_failure(engine.state, kb_id, failure)
        raise
    finally:
        _HELD.reset(token)
        if pool is not None:
            pool.shutdown(wait=True)
        pack_tables.forget_partial()
    from pheasant.registry.kb_names import invalidate
    from pheasant.sync import post_sync

    invalidate()
    for name, result in results.items():
        if name != source_name:
            post_sync.run(engine, name, "incremental", result)
    if source_name in results:
        return results[source_name]
    from pheasant.sync.engine import SyncResult

    return SyncResult(source_name, 0, 0, *engine._graph_counts(), "healthy", {})


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _apply(
    engine: Any,
    kb_id: str,
    row: dict[str, Any],
    detail: dict[str, Any],
    options: dict[str, Any],
    results: dict[str, Any],
) -> None:
    from pheasant.registry.source_registry import SourceRegistry
    from pheasant.sync.removal import apply_source

    pending = detail["pending"]
    state = engine.state
    old = list(detail.get("sources") or [])
    new = [str(payload["name"]) for payload in pending["payloads"]]
    seen = _documents(state, sorted({*old, *new}))
    updated = {**detail, **pending["detail"], "sources": new, "switched_at": _now()}
    for name in ("pending", "held_back", "failed"):
        updated.pop(name, None)
    state.execute(
        "UPDATE opened_packs SET digest=?, file=?, status=?, detail_json=?, updated_at=? "
        "WHERE kb_id=?",
        (
            pending["digest"],
            pending["file"],
            _status(engine, updated),
            json.dumps(updated),
            _now(),
            kb_id,
        ),
    )
    registry = SourceRegistry(engine.config, state)
    for payload in pending["payloads"]:
        registry.install(payload)
    for name in old:
        if name not in new:
            apply_source(engine, name)
    unchanged = set(pending.get("unchanged") or [])
    for name in new:
        if name in unchanged:
            continue
        result = engine._sync_source_as_system(name, "incremental", **options)
        if result.status not in ("healthy", "degraded", "indexed"):
            raise SwitchStopped(f"{name} ended as {result.status}")
        results[name] = result
    if pending.get("quiet"):
        return
    _flag(state, kb_id, int(pending["detail"].get("version") or 0), seen, _documents(state, new))
    state.execute(
        "INSERT INTO pack_held(kb_id, digest, version, held_at) VALUES(?,?,?,?) "
        "ON CONFLICT(kb_id, digest) DO UPDATE SET version=excluded.version",
        (kb_id, pending["digest"], int(pending["detail"].get("version") or 0), _now()),
    )


def _status(engine: Any, detail: dict[str, Any]) -> str:
    if detail.get("index") == "pack" or not detail.get("sources"):
        return "ready"
    return "catching_up" if engine.vectors is not None else "text_only"


def _documents(state: Any, names: list[str]) -> dict[tuple[str, str], str]:
    clause, params = state.dialect.in_clause("source_id", names or [""])
    return {
        (str(row["source_id"]), str(row["relative_path"])): str(row["sha256"])
        for row in state.rows(
            f"SELECT source_id, relative_path, sha256 FROM artifacts WHERE {clause}",
            tuple(params),
        )
    }


def _flag(
    state: Any,
    kb_id: str,
    version: int,
    before: dict[tuple[str, str], str],
    after: dict[tuple[str, str], str],
) -> None:
    moved = {
        place: "changed" if place in after else "source removed"
        for place, sha in before.items()
        if after.get(place) != sha
    }
    if not moved:
        return
    for row in state.rows(
        "SELECT id, kind, payload_json FROM saved_artifacts WHERE kb_id=?",
        (kb_id,),
    ):
        payload = json.loads(row["payload_json"] or "{}")
        for citation in payload.get("citations") or []:
            place = (str(citation.get("source") or ""), str(citation.get("path") or ""))
            if place in moved:
                state.execute(
                    "INSERT INTO pack_flags(kb_id, kind, item, reason, path, version, created_at) "
                    "VALUES(?,?,?,?,?,?,?) ON CONFLICT(kb_id, kind, item) DO UPDATE SET "
                    "reason=excluded.reason, path=excluded.path, version=excluded.version, "
                    "created_at=excluded.created_at",
                    (
                        kb_id,
                        str(row["kind"]),
                        str(row["id"]),
                        moved[place],
                        place[1],
                        version,
                        _now(),
                    ),
                )
                break


def _score(engine: Any, detail: dict[str, Any]) -> float | None:
    questions = detail.get("questions") or []
    if not questions:
        return None
    from pheasant.search.ranking import resolver_for
    from pheasant.search.text_store import SearchStore

    store = SearchStore(engine.state, ranking=resolver_for(engine.config, engine.state))
    names = sorted(s.name for s in engine.config.sources if s.name in _names(engine, detail))
    found = 0
    for question in questions:
        hits = store.search(str(question["question"]), max_results=LOOKED_AT, source_names=names)
        wanted = [str(path).lower() for path in question.get("expect") or []]
        paths = [str(hit.get("relative_path") or hit.get("path") or "").lower() for hit in hits]
        found += any(want in path for want in wanted for path in paths)
    return 100.0 * found / len(questions)


def _names(engine: Any, detail: dict[str, Any]) -> set[str]:
    new = {str(p["name"]) for p in (detail.get("pending") or {}).get("payloads") or []}
    return {*map(str, detail.get("sources") or []), *new}


def _record_failure(state: Any, kb_id: str, failure: BaseException) -> None:
    try:
        found = pending_of(state, kb_id)
        if found is None:
            return
        _row, detail = found
        if isinstance(failure, SwitchHeld):
            detail["held_back"] = {
                "digest": detail["pending"]["digest"],
                "version": detail["pending"]["detail"].get("version"),
                "before": round(failure.before, 1),
                "after": round(failure.after, 1),
            }
            detail.pop("pending")
        else:
            detail["failed"] = {"at": _now(), "error": str(failure)[:300]}
        state.execute(
            "UPDATE opened_packs SET detail_json=?, updated_at=? WHERE kb_id=?",
            (json.dumps(detail), _now(), kb_id),
        )
    except Exception:  # noqa: BLE001 - the failure itself is what the caller needs
        logger.warning("could not record why %s was not switched", kb_id, exc_info=True)
