from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from pheasant.artifacts.store import MemoryRecord, MemoryStore, memory_source, record_owners
from pheasant.telemetry import metrics

MEMORY_TARGETED_ARCHIVE_MAX = 500


def run_memory_maintenance(engine: Any, *, now: datetime | None = None) -> dict[str, Any] | None:
    config = engine.config
    settings = getattr(config, "memory", None)
    if settings is None or not settings.consolidation_enabled:
        return None
    state = getattr(engine, "state", None)
    source = memory_source(config, state)
    pooled = [
        memory_source(config, state, owner)
        for owner in (record_owners(config, state) if state is not None else ())
        if owner != config.knowledge_base_id
    ]
    if source is None and not pooled:
        return None
    started = time.perf_counter()
    try:
        others = [_retain(engine, settings, each, now=now)[0] for each in pooled if each]
        if source is None:
            return {**others[0], "others": others[1:]}
        result = _run(engine, config, settings, source, now=now)
        return {**result, "others": others} if others else result
    finally:
        metrics.REGISTRY.observe(
            "pheasant_memory_maintenance_seconds", time.perf_counter() - started
        )


def _retain(
    engine: Any, settings: Any, source: Any, *, now: datetime | None
) -> tuple[dict[str, Any], MemoryStore, list[MemoryRecord], list[str]]:
    store = MemoryStore(source.path)
    kept = _restored_by_a_person(engine)
    records = [r for r in store.list_records() if r.path is None or str(r.path) not in kept]
    by_id: dict[str, MemoryRecord] = {r.record_id: r for r in records}
    report = store.consolidate(
        now=now,
        session_ttl_days=settings.session_ttl_days,
        user_ttl_days=settings.user_ttl_days,
        org_ttl_days=settings.org_ttl_days,
        supersede_retention_days=getattr(settings, "supersede_retention_days", 0) or 0,
        records=records,
    )
    result: dict[str, Any] = {"source": source.name, "report": report.as_dict()}
    pruned = _prune_to_capacity(engine, store, settings, now=now, held=set(by_id))
    if pruned:
        result["pruned"] = pruned
    archived_ids = [*report.archived_superseded, *report.archived_expired, *pruned]
    if archived_ids:
        result["sync"] = _drop_archived(engine, store, source, by_id, archived_ids)
    return result, store, records, archived_ids


def _run(engine: Any, config: Any, settings: Any, source: Any, *, now: datetime | None) -> dict:
    result, store, records, archived_ids = _retain(engine, settings, source, now=now)
    if getattr(settings, "compaction_enabled", False):
        archived = set(archived_ids)
        live_records = [r for r in records if r.record_id not in archived]
        from pheasant.artifacts.compaction import run_compaction

        compaction_started = time.perf_counter()
        compaction = run_compaction(engine, live_records, settings, now=now)
        metrics.REGISTRY.observe(
            "pheasant_memory_compaction_seconds", time.perf_counter() - compaction_started
        )
        if compaction.get("subsumed"):
            result["compaction"] = compaction
            metrics.REGISTRY.inc(
                "pheasant_memory_compactions_total", len(compaction["subsumed"]), op="subsume"
            )

    if getattr(getattr(settings, "formation", None), "enabled", False):
        from pheasant.artifacts.formation import (
            expire_candidates,
            run_candidate_rules,
            run_session_digests,
        )

        formation = run_session_digests(engine, now=now, records=store.list_records())
        candidates = run_candidate_rules(engine, now=now)
        expired = expire_candidates(engine, now=now)
        if candidates or expired:
            result["candidates"] = {**candidates, **({"expired": expired} if expired else {})}
            metrics.REGISTRY.replace(
                "pheasant_memory_candidates",
                {
                    status: float(count)
                    for status, count in engine.state.memory_candidate_counts().items()
                },
                label="status",
            )
        if formation:
            result["formation"] = formation
            for outcome, key in (("created", "created"), ("refined", "refined")):
                count = len(formation.get(key) or [])
                if count:
                    metrics.REGISTRY.inc(
                        "pheasant_memory_formations_total",
                        count,
                        rule_id=formation["rule_id"],
                        outcome=outcome,
                    )

    _record_scope_gauge(engine)
    return result


def _restored_by_a_person(engine: Any) -> set[str]:
    rows = engine.state.rows(
        "SELECT path FROM upkeep_items WHERE rule='archived_notes' AND state='restored'"
    )
    return {str(row["path"]).removesuffix(".archived") for row in rows}


def _drop_archived(
    engine: Any,
    store: MemoryStore,
    source: Any,
    by_id: dict[str, MemoryRecord],
    archived_ids: list[str],
) -> dict[str, Any]:
    from pheasant.artifacts.projection import artifact_id_for, project
    from pheasant.artifacts.versioning import capture_records

    capture_records(
        engine.state,
        engine.config.knowledge_base_id,
        source.name,
        [by_id[record_id] for record_id in archived_ids if record_id in by_id],
    )
    if archived_ids:
        with engine.state.conn:
            for offset in range(0, len(archived_ids), 200):
                batch = archived_ids[offset : offset + 200]
                engine.state.conn.execute(
                    "UPDATE artifact_publications SET status='deprecated',deprecated_at=? "
                    "WHERE kb_id=? AND status='published' AND artifact_id IN ("
                    + ",".join("?" for _ in batch)
                    + ")",
                    (datetime.now(UTC).isoformat(), engine.config.knowledge_base_id, *batch),
                )

    if len(archived_ids) >= MEMORY_TARGETED_ARCHIVE_MAX:
        return engine.sync_source(source.name, "full").__dict__

    artifact_ids = [
        artifact_id_for(source.name, by_id[record_id])
        for record_id in archived_ids
        if record_id in by_id
    ]
    if artifact_ids:
        engine.state.delete_artifacts(artifact_ids)
        engine.graph_builder.remove_artifact_nodes(artifact_ids)
        if engine.vectors is not None:
            live_chunk_ids = {
                str(row["id"])
                for row in engine.state.rows(
                    "SELECT id FROM chunks WHERE source_id=?", (source.name,)
                )
            }
            engine.vectors.prune_source(source.name, live_chunk_ids)
    engine.state.replace_memory_records(source.name, project(source.name, store.list_records()))
    return {"mode": "targeted", "removed": sorted(set(archived_ids))}


def _record_scope_gauge(engine: Any) -> None:
    counts = {
        (str(row["scope"]), str(row["tier"])): int(row["n"])
        for row in engine.state.memory_scope_tier_counts()
    }
    for scope in ("session", "user", "org"):
        for tier in ("hot", "cold"):
            metrics.REGISTRY.set(
                "pheasant_memory_records",
                float(counts.get((scope, tier), 0)),
                scope=scope,
                tier=tier,
            )


def _prune_to_capacity(
    engine: Any, store: MemoryStore, settings: Any, *, now=None, held: set[str]
) -> list[str]:
    from pheasant.artifacts.policy import STEERING_KINDS
    from pheasant.artifacts.salience import (
        over_capacity,
        over_scope_capacity,
        over_subject_capacity,
        salience,
    )

    max_records = getattr(settings, "max_records", None)
    scope_caps = {
        "session": getattr(settings, "session_max_records", None),
        "user": getattr(settings, "user_max_records", None),
        "org": getattr(settings, "org_max_records", None),
    }
    max_per_subject = getattr(settings, "max_records_per_subject", None)
    rows = [r for r in engine.state.memory_salience_rows() if str(r["record_id"]) in held]
    if not rows:
        return []

    engine.state.set_memory_salience({str(r["record_id"]): salience(r, now=now) for r in rows})
    if not max_records and not any(scope_caps.values()) and not max_per_subject:
        return []

    prunable = [row for row in rows if str(row.get("kind") or "") not in STEERING_KINDS]
    if not prunable:
        return []

    doomed: dict[str, Any] = {}
    for row in over_scope_capacity(prunable, scope_caps, now=now):
        doomed[str(row["record_id"])] = row
    for row in over_subject_capacity(prunable, max_per_subject, now=now):
        doomed[str(row["record_id"])] = row
    remaining = [row for row in prunable if str(row["record_id"]) not in doomed]
    for row in over_capacity(remaining, max_records, now=now):
        doomed[str(row["record_id"])] = row

    if not doomed:
        return []
    doomed_ids = set(doomed.keys())
    archived: list[str] = []
    for record in store.list_records():
        if record.record_id in doomed_ids:
            store.archive(record)
            archived.append(record.record_id)
    return sorted(archived)
