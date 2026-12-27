from __future__ import annotations

import copy
import hashlib
import json
import logging
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.persistence import pack_tables, workspace_scope
from pheasant.search.vector_location import BASE_SPACE

logger = logging.getLogger(__name__)

BUILDING, SERVING, PREVIOUS = "building", "serving", "previous"
FAILED, CANCELLED, RETIRED = "failed", "cancelled", "retired"
MAX_ROUNDS = 8
SAMPLES = 20
SAMPLE_NEIGHBOURS = 10
SELF_SCORE = 0.999
SWEEP_AFTER_SECONDS = 120.0
RETIRE_GRACE = timedelta(minutes=10)
PROGRESS_SECONDS = 2.0
PAGE = 200


class CutoverRefused(RuntimeError): ...


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime | None = None) -> str:
    return (moment or _now()).isoformat(timespec="seconds")


@contextmanager
def _region() -> Iterator[None]:
    with workspace_scope.pool(), workspace_scope.system():
        yield


def pointer(state: Any, kb_id: str) -> dict[str, Any] | None:
    try:
        with _region():
            rows = state.rows(
                "SELECT p.space_id, p.previous_space_id, p.generation, p.swept_at, p.updated_at, "
                "s.entry_id, s.fingerprint FROM embedding_pointer p JOIN embedding_spaces s "
                "ON s.kb_id=p.kb_id AND s.space_id=p.space_id WHERE p.kb_id=?",
                (kb_id,),
            )
    except Exception:  # noqa: BLE001 - a state store with no schema yet has no pointer
        return None
    return dict(rows[0]) if rows else None


def spaces(state: Any, kb_id: str) -> list[dict[str, Any]]:
    with _region():
        rows = state.rows(
            "SELECT * FROM embedding_spaces WHERE kb_id=? ORDER BY created_at, space_id", (kb_id,)
        )
    return [dict(row) for row in rows]


def _set(state: Any, kb_id: str, space_id: str, /, **values: Any) -> None:
    values["updated_at"] = _stamp()
    names = sorted(values)
    with _region():
        state.execute(
            f"UPDATE embedding_spaces SET {', '.join(f'{name}=?' for name in names)} "
            "WHERE kb_id=? AND space_id=?",
            (*(values[name] for name in names), kb_id, space_id),
        )


def _identity(config: Any, entry: Any) -> dict[str, Any]:
    return {
        "provider": entry.provider,
        "base_url": entry.base_url,
        "model": entry.model,
        "dimensions": entry.dimensions,
        "store": config.search.vector_store.provider,
        "metric": "cosine",
    }


def _insert(state: Any, config: Any, entry: Any, space_id: str, status: str) -> None:
    from pheasant.search import embedding_selection

    now = _stamp()
    with _region():
        state.execute(
            "INSERT INTO embedding_spaces(kb_id, space_id, entry_id, fingerprint, identity_json, "
            "state, created_at, updated_at, serving_at) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(kb_id, space_id) DO NOTHING",
            (
                config.knowledge_base_id,
                space_id,
                str(entry.id),
                str(embedding_selection.space_of(config, str(entry.id))),
                json.dumps(_identity(config, entry), sort_keys=True),
                status,
                now,
                now,
                now if status == SERVING else None,
            ),
        )


def _new_id(entry_id: str, fingerprint: str) -> str:
    stem = "".join(char if char.isalnum() else "-" for char in entry_id.lower()).strip("-")[:40]
    digest = hashlib.sha256(f"{fingerprint}|{time.time_ns()}".encode()).hexdigest()[:10]
    return f"{stem or 'space'}-{digest}"


def _has_chunks(state: Any) -> bool:
    with _region():
        return bool(state.rows("SELECT 1 FROM chunks LIMIT 1"))


def begin(config: Any, state: Any, previous_id: str | None, target_id: str) -> dict | None:
    from pheasant.search import embedding_selection
    from pheasant.sync.fingerprint import EMBEDDING_SCOPE

    if not config.search.vector_store.side_by_side:
        return None
    kb_id = config.knowledge_base_id
    entries = {str(entry.id): entry for entry in embedding_selection.catalog(config)}
    target = entries.get(target_id)
    held = pointer(state, kb_id)
    if target is None:
        return None
    if held is None:
        previous = entries.get(str(previous_id))
        if previous is None or previous_id == target_id or not _has_chunks(state):
            return None
        space = embedding_selection.space_of(config, previous_id)
        recorded = state.get_fingerprint(EMBEDDING_SCOPE) or embedding_selection.default_space(
            config
        )
        if recorded != space:
            return None
        _insert(state, config, previous, BASE_SPACE, SERVING)
        now = _stamp()
        with _region():
            state.execute(
                "INSERT INTO embedding_pointer(kb_id, space_id, generation, swept_at, updated_at) "
                "VALUES(?,?,1,?,?) ON CONFLICT(kb_id) DO NOTHING",
                (kb_id, BASE_SPACE, now, now),
            )
        held = pointer(state, kb_id)
    wanted = embedding_selection.space_of(config, target_id)
    chosen: dict[str, Any] | None = None
    for row in spaces(state, kb_id):
        if row["space_id"] == held["space_id"]:
            continue
        if row["entry_id"] == target_id and row["fingerprint"] == wanted:
            if row["state"] in {BUILDING, PREVIOUS, CANCELLED, FAILED} and chosen is None:
                chosen = row
                continue
        if row["state"] == BUILDING:
            _set(state, kb_id, row["space_id"], state=CANCELLED, note="another model was chosen")
    if held["entry_id"] == target_id and held["fingerprint"] == wanted:
        if chosen is not None and chosen["state"] == BUILDING:
            _set(state, kb_id, chosen["space_id"], state=CANCELLED, note="switched back")
        return {"space": held["space_id"], "state": SERVING}
    if chosen is None:
        space_id = _new_id(target_id, str(wanted))
        _insert(state, config, target, space_id, BUILDING)
        return {"space": space_id, "state": BUILDING, "reused": False}
    _set(state, kb_id, chosen["space_id"], state=BUILDING, note=None)
    return {"space": chosen["space_id"], "state": BUILDING, "reused": True}


def serving(config: Any, state: Any) -> tuple[str, str] | None:
    from pheasant.search import embedding_selection

    if not embedding_selection.catalog(config):
        return None
    held = pointer(state, config.knowledge_base_id)
    if held is None:
        return None
    if embedding_selection.space_of(config, held["entry_id"]) != held["fingerprint"]:
        return None
    return str(held["entry_id"]), str(held["space_id"])


def place(config: Any, space_id: str | None) -> None:
    config.search.vector_store._space = space_id


def view(config: Any, entry: Any, space_id: str) -> Any:
    from pheasant.search import embedding_selection

    seen = copy.copy(config)
    seen.search = copy.copy(config.search)
    seen.search.embeddings = copy.copy(config.search.embeddings)
    seen.search.vector_store = copy.copy(config.search.vector_store)
    embedding_selection.point(seen.search.embeddings, entry)
    place(seen, space_id)
    return seen


def _indexer(engine: Any, entry: Any, space_id: str) -> Any:
    from pheasant.search.vector_store import vector_indexer_from_config

    return vector_indexer_from_config(
        view(engine.config, entry, space_id), background=True, state=engine.state
    )


def _living(state: Any, source: str | None = None) -> set[str]:
    apart = pack_tables.own_index_sources(state)
    where, params = ("WHERE source_id=?", (source,)) if source else ("", ())
    rows = state.rows(f"SELECT id, source_id FROM chunks {where}", params)
    return {str(row["id"]) for row in rows if row["source_id"] not in apart}


def _embed(state: Any, indexer: Any, ids: list[str], done: Callable[[int], None]) -> int:
    embedded = 0
    for start in range(0, len(ids), PAGE):
        clause, params = state.dialect.in_clause("id", ids[start : start + PAGE])
        by_artifact: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in state.rows(
            f"SELECT id, artifact_id, source_id, text, text_hash FROM chunks WHERE {clause}",
            tuple(params),
        ):
            key = (str(row["source_id"]), str(row["artifact_id"]))
            by_artifact.setdefault(key, []).append(dict(row))
        for (source_id, artifact_id), chunks in by_artifact.items():
            embedded += indexer.index_artifact(source_id, artifact_id, chunks)
        done(min(start + PAGE, len(ids)))
    return embedded


def level(
    state: Any, indexer: Any, source: str | None = None, done: Callable[[int], None] | None = None
) -> tuple[int, int]:
    living = _living(state, source)
    held = (
        indexer.store.source_chunk_ids(source) if source is not None else indexer.store.chunk_ids()
    )
    missing, stale = sorted(living - held), sorted(held - living)
    if missing:
        _embed(state, indexer, missing, done or (lambda _count: None))
    if stale:
        indexer.drop(stale)
    if missing or stale:
        indexer.flush()
    return len(missing), len(stale)


def check(state: Any, indexer: Any, width: int | None, old: Any = None) -> dict[str, Any]:
    from pheasant.search.vector_scope import VectorScope

    living = _living(state)
    held = indexer.store.chunk_ids()
    report: dict[str, Any] = {
        "passages": len(living),
        "covered": len(living & held),
        "extra": len(held - living),
        "width": indexer.store.dimensions(),
        "expected_width": width,
        "sampled": 0,
        "found_itself": 0,
        "outside_its_source": 0,
    }
    ordered = sorted(living & held)
    step = max(1, len(ordered) // SAMPLES)
    sample = ordered[::step][:SAMPLES]
    overlap: list[float] = []
    if sample:
        clause, params = state.dialect.in_clause("id", sample)
        source_of = {
            str(row["id"]): str(row["source_id"])
            for row in state.rows(f"SELECT id, source_id FROM chunks WHERE {clause}", tuple(params))
        }
        vectors = indexer.store.vectors_for(sample)
        before = _old_vectors(old, sample)
        for chunk_id in sample:
            source = source_of.get(chunk_id)
            if source is None or chunk_id not in vectors:
                continue
            report["sampled"] += 1
            scoped = indexer.store.search(
                vectors[chunk_id], SAMPLE_NEIGHBOURS, VectorScope(include=frozenset({source}))
            )
            best = scoped[0][1] if scoped else 0.0
            report["found_itself"] += int(best >= SELF_SCORE)
            report["outside_its_source"] += sum(
                1 for _, _, payload in scoped if str(payload.get("source_id")) != source
            )
            if chunk_id in before:
                now = {hit[0] for hit in indexer.store.search(vectors[chunk_id], SAMPLE_NEIGHBOURS)}
                then = {hit[0] for hit in old.store.search(before[chunk_id], SAMPLE_NEIGHBOURS)}
                overlap.append(len(now & then) / max(1, len(then)))
    if overlap:
        report["neighbour_overlap"] = round(sum(overlap) / len(overlap), 3)
    problems = []
    if report["covered"] != report["passages"]:
        problems.append("passages are missing")
    if report["extra"]:
        problems.append("removed passages are still there")
    if living and width and report["width"] != int(width):
        problems.append("the vectors have another width")
    if report["found_itself"] != report["sampled"]:
        problems.append("a passage did not find itself")
    if report["outside_its_source"]:
        problems.append("a search inside one source returned another")
    return {**report, "problems": problems, "ok": not problems}


def _old_vectors(old: Any, sample: list[str]) -> dict[str, list[float]]:
    try:
        return old.store.vectors_for(sample) if old is not None else {}
    except Exception:  # noqa: BLE001 - the overlap is reported, never required
        return {}


def _cut_over(engine: Any, held: dict[str, Any], row: dict[str, Any], indexer: Any) -> None:
    from pheasant.ingestion.pipeline import utc_now
    from pheasant.persistence import commit_fence
    from pheasant.sync.fingerprint import EMBEDDING_SCOPE

    state, kb_id, now = engine.state, engine.config.knowledge_base_id, _now()
    keep = timedelta(hours=float(engine.config.search.vector_store.keep_previous_hours))
    version = commit_fence.lance_version(indexer)
    with _region(), state.conn:
        moved = state.conn.execute(
            "UPDATE embedding_pointer SET space_id=?, previous_space_id=?, "
            "generation=generation+1, swept_at=NULL, updated_at=? WHERE kb_id=? AND generation=? "
            "AND EXISTS (SELECT 1 FROM embedding_spaces WHERE kb_id=? AND space_id=? AND state=?)",
            (
                row["space_id"],
                held["space_id"],
                _stamp(now),
                kb_id,
                held["generation"],
                kb_id,
                row["space_id"],
                BUILDING,
            ),
        )
        if moved.rowcount != 1:
            raise CutoverRefused("the embedding index changed hands while this one was built")
        state.conn.execute(
            "UPDATE embedding_spaces SET state=?, retire_after=?, updated_at=? "
            "WHERE kb_id=? AND space_id=?",
            (
                PREVIOUS,
                _stamp(now + max(keep, RETIRE_GRACE)),
                _stamp(now),
                kb_id,
                held["space_id"],
            ),
        )
        state.conn.execute(
            "UPDATE embedding_spaces SET state=?, serving_at=?, retire_after=NULL, note=NULL, "
            "updated_at=? WHERE kb_id=? AND space_id=?",
            (SERVING, _stamp(now), _stamp(now), kb_id, row["space_id"]),
        )
        state.conn.execute(
            "INSERT INTO sync_fingerprints (scope, fingerprint, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(scope) DO UPDATE SET fingerprint=excluded.fingerprint, "
            "updated_at=excluded.updated_at",
            (EMBEDDING_SCOPE, row["fingerprint"], utc_now()),
        )
        if version is not None:
            for table in ("source_watermark", "artifact_receipts"):
                state.conn.execute(
                    f"UPDATE {table} SET lance_version=? WHERE lance_version IS NOT NULL",
                    (int(version),),
                )


def pending(engine: Any) -> tuple[dict[str, Any], dict[str, Any], Any] | None:
    from pheasant.search import embedding_selection

    kb_id = engine.config.knowledge_base_id
    held = pointer(engine.state, kb_id)
    if held is None:
        return None
    entries = {str(entry.id): entry for entry in embedding_selection.catalog(engine.config)}
    for row in spaces(engine.state, kb_id):
        entry = entries.get(row["entry_id"])
        if row["state"] == BUILDING and row["space_id"] != held["space_id"] and entry is not None:
            if embedding_selection.space_of(engine.config, row["entry_id"]) == row["fingerprint"]:
                return held, row, entry
    return None


def advance(engine: Any) -> dict[str, Any] | None:
    from pheasant.search.embedding_selection import EMBEDDING_LEASE
    from pheasant.sync.locks import SourceLease

    if pending(engine) is None and not _due(engine):
        return None
    lease = SourceLease(engine.state, EMBEDDING_LEASE)
    if not lease.try_acquire():
        return None
    try:
        with _region():
            work = pending(engine)
            if work is not None:
                return _build(engine, *work)
            _sweep(engine)
            _retire(engine)
    finally:
        lease.release()
    return None


def _build(engine: Any, held: dict[str, Any], row: dict[str, Any], entry: Any) -> dict[str, Any]:
    state, kb_id, space_id = engine.state, engine.config.knowledge_base_id, row["space_id"]
    started = time.monotonic()
    indexer = _indexer(engine, entry, space_id)
    if indexer is None:
        _set(state, kb_id, space_id, state=FAILED, note="the vector store could not be opened")
        return {"change": "side_by_side", "embedded": 0, "dropped": False, "state": FAILED}
    already = len(indexer.store.chunk_ids())
    _set(state, kb_id, space_id, built=already, expected=len(_living(state)))
    beat = {"at": 0.0}

    def done(count: int) -> None:
        if time.monotonic() - beat["at"] >= PROGRESS_SECONDS:
            beat["at"] = time.monotonic()
            _set(state, kb_id, space_id, built=already + count)
            if not _wanted(state, kb_id, space_id):
                raise CutoverRefused("the switch was cancelled")

    embedded, rounds = 0, 0
    logger.info("Building embedding index %s beside %s", space_id, held["space_id"])
    try:
        while rounds < MAX_ROUNDS:
            rounds += 1
            missing, stale = level(state, indexer, done=done)
            embedded += missing
            if not missing and not stale:
                break
        with engine._sync_mutex:
            more, _ = level(state, indexer)
            embedded += more
            report = check(state, indexer, entry.dimensions, getattr(engine, "vectors", None))
            report |= {"embedded": embedded, "seconds": round(time.monotonic() - started, 1)}
            _set(
                state,
                kb_id,
                space_id,
                built=report["covered"],
                expected=report["passages"],
                checks_json=json.dumps(report, sort_keys=True),
            )
            if not report["ok"]:
                raise CutoverRefused("; ".join(report["problems"]))
            _cut_over(engine, held, row, indexer)
    except CutoverRefused as refused:
        if _wanted(state, kb_id, space_id):
            _set(state, kb_id, space_id, state=FAILED, note=str(refused))
        logger.warning("Embedding index %s was not put in service: %s", space_id, refused)
        return {"change": "side_by_side", "embedded": embedded, "dropped": False, "state": FAILED}
    except Exception as failed:
        _set(state, kb_id, space_id, note=f"{type(failed).__name__}: retried at the next sync")
        raise
    finally:
        indexer.close()
    logger.info("Embedding index %s is in service (%d embedded)", space_id, embedded)
    adopt(engine)
    return {"change": "side_by_side", "embedded": embedded, "dropped": False, "state": SERVING}


def _wanted(state: Any, kb_id: str, space_id: str) -> bool:
    return any(
        row["space_id"] == space_id and row["state"] == BUILDING for row in spaces(state, kb_id)
    )


def adopt(engine: Any) -> bool:
    from pheasant.search import embedding_selection

    with engine.space_lock:
        if engine.syncing > 1:
            return False
        before = getattr(getattr(engine, "vectors", None), "store", None)
        embedding_selection.forget(engine.config)
        embedding_selection.follow_engine(engine)
        after = getattr(getattr(engine, "vectors", None), "store", None)
        return before is not after


@contextmanager
def prepared(engine: Any, source: str) -> Iterator[None]:
    from pheasant.search import embedding_selection

    embedding_selection.ensure_space(engine)
    with engine.space_lock:
        engine.syncing += 1
        engine.unsettled.add(source)
    try:
        yield
    finally:
        _settle(engine)


def _settle(engine: Any) -> None:
    try:
        used = getattr(getattr(getattr(engine, "vectors", None), "store", None), "space", None)
        held = pointer(engine.state, engine.config.knowledge_base_id)
        moved = held is not None and used is not None and held["space_id"] != used
        if moved and adopt(engine):
            with _region():
                for source in sorted(engine.unsettled):
                    level(engine.state, engine.vectors, source)
            engine.unsettled.clear()
        elif not moved and engine.syncing <= 1:
            engine.unsettled.clear()
    except Exception:  # noqa: BLE001 - the sweep after a switch covers what this missed
        logger.warning("Could not carry a sync over to the new embedding index", exc_info=True)
    finally:
        with engine.space_lock:
            engine.syncing -= 1


def _due(engine: Any) -> bool:
    held = pointer(engine.state, engine.config.knowledge_base_id)
    if held is None:
        return False
    if held["swept_at"] is None and _age(held["updated_at"]) >= SWEEP_AFTER_SECONDS:
        return True
    return any(_expired(row) for row in spaces(engine.state, engine.config.knowledge_base_id))


def _age(stamp: str) -> float:
    return (_now() - datetime.fromisoformat(stamp)).total_seconds()


def _expired(row: dict[str, Any]) -> bool:
    if row["state"] == PREVIOUS:
        return bool(row["retire_after"]) and row["retire_after"] <= _stamp()
    return row["state"] in {FAILED, CANCELLED} and _age(row["updated_at"]) >= 86_400.0


def _sweep(engine: Any) -> None:
    kb_id = engine.config.knowledge_base_id
    held = pointer(engine.state, kb_id)
    vectors = getattr(engine, "vectors", None)
    if held is None or held["swept_at"] is not None or vectors is None:
        return
    if getattr(vectors.store, "space", None) != held["space_id"]:
        return
    if _age(held["updated_at"]) < SWEEP_AFTER_SECONDS:
        return
    missing, stale = level(engine.state, vectors)
    if missing or stale:
        logger.info("After the switch: embedded %d more, removed %d", missing, stale)
    engine.state.execute(
        "UPDATE embedding_pointer SET swept_at=? WHERE kb_id=? AND generation=?",
        (_stamp(), kb_id, held["generation"]),
    )


def _retire(engine: Any) -> None:
    from pheasant.search import embedding_selection
    from pheasant.search.vector_store import build_vector_store

    kb_id = engine.config.knowledge_base_id
    held = pointer(engine.state, kb_id)
    entries = {str(entry.id): entry for entry in embedding_selection.catalog(engine.config)}
    for row in spaces(engine.state, kb_id):
        if held is None or row["space_id"] == held["space_id"] or not _expired(row):
            continue
        entry = entries.get(row["entry_id"]) or next(iter(entries.values()))
        store = build_vector_store(view(engine.config, entry, row["space_id"]))
        removed = store.reset()
        folder = getattr(store, "directory", None)
        if row["space_id"] != BASE_SPACE and isinstance(folder, Path):
            shutil.rmtree(folder, ignore_errors=True)
        _set(engine.state, kb_id, row["space_id"], state=RETIRED, retire_after=None)
        logger.info("Retired embedding index %s (%d vectors)", row["space_id"], removed)


def describe(config: Any, state: Any) -> dict[str, Any] | None:
    held = pointer(state, config.knowledge_base_id)
    if held is None:
        return None
    out: dict[str, Any] = {"serving": held["entry_id"], "building": None, "previous": None}
    for row in spaces(state, config.knowledge_base_id):
        if row["state"] in {BUILDING, FAILED} and row["space_id"] != held["space_id"]:
            out["building"] = {
                "embedding": row["entry_id"],
                "state": row["state"],
                "built": int(row["built"]),
                "expected": int(row["expected"]),
                "note": row["note"],
            }
        elif row["state"] == PREVIOUS:
            out["previous"] = {"embedding": row["entry_id"], "kept_until": row["retire_after"]}
        elif row["space_id"] == held["space_id"]:
            checks = json.loads(row["checks_json"] or "{}")
            out["checks"] = checks or None
    return out
