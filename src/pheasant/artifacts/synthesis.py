from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from pheasant.artifacts.compaction import _bucket_key, mean_pairwise_jaccard
from pheasant.artifacts.policy import STEERING_KINDS
from pheasant.artifacts.store import MemoryRecord, MemoryStore
from pheasant.connections import environment as connection_environment
from pheasant.telemetry import metrics

RULE_ID = "llm-synthesis-v1"

DEFAULT_MAX_JACCARD = 0.55

SYNTHESIZED_TAG = "llm-synthesized"

_SYSTEM_PROMPT = (
    "You merge near-duplicate notes from an agent's memory store into one "
    "consolidated note. Rules: state every distinct fact present in the "
    "inputs exactly once; invent nothing that is not present in the "
    "inputs; do not add commentary, headers, disclaimers, or explanation; "
    "output only the merged note itself, as plain prose, one to three "
    "sentences."
)


def _prompt(members: list[MemoryRecord]) -> str:
    lines = [f"{i + 1}. {member.text.strip()}" for i, member in enumerate(members)]
    return "Merge these into one note:\n" + "\n".join(lines)


def _resolve_provider(settings: Any, env: dict[str, str]) -> dict[str, Any] | None:
    from pheasant.assistant.providers import PROVIDERS, resolve_auto_provider

    if not getattr(settings, "enabled", False):
        return None
    configured = str(getattr(settings, "provider", "auto") or "auto")
    if configured == "none":
        return None
    if configured == "auto":
        configured = resolve_auto_provider(env)
        if configured is None:
            return None
    spec = PROVIDERS.get(configured)
    if spec is None:
        return None
    env_name = getattr(settings, "api_key_env", None) or spec.api_key_env
    api_key = env.get(env_name)
    if not api_key:
        return None
    return {
        "provider": configured,
        "api_key": api_key,
        "model": getattr(settings, "model", None),
        "base_url": getattr(settings, "base_url", None),
        "source": "environment",
    }


def _candidate_clusters(
    records: list[MemoryRecord],
    tiers: dict[str, str],
    *,
    min_cluster_size: int,
    max_jaccard: float = DEFAULT_MAX_JACCARD,
) -> dict[tuple[str, str, str, str], list[MemoryRecord]]:
    buckets: dict[tuple[str, str, str, str], list[MemoryRecord]] = {}
    for record in records:
        if record.kind in STEERING_KINDS:
            continue
        if tiers.get(record.record_id, "hot") != "hot":
            continue
        if not record.subject:
            continue
        buckets.setdefault(_bucket_key(record), []).append(record)
    return {
        key: sorted(members, key=lambda r: r.record_id)
        for key, members in buckets.items()
        if len(members) >= min_cluster_size
        and mean_pairwise_jaccard([r.text for r in members]) <= max_jaccard
    }


def params_hash(*, model_id: str, member_ids: list[str]) -> str:
    key = f"{RULE_ID}|model={model_id}|members={','.join(sorted(member_ids))}"
    return hashlib.blake2b(key.encode("utf-8"), digest_size=8).hexdigest()


def run_synthesis(
    engine: Any,
    records: list[MemoryRecord],
    settings: Any,
    source: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not getattr(settings, "enabled", False):
        return {"skipped": "memory.synthesis.enabled is false"}

    from pheasant.assistant.llm import llm_from_selection

    selection = _resolve_provider(settings, connection_environment())
    llm = llm_from_selection(selection, settings)
    if llm is None:
        return {"skipped": "no model reachable"}

    instant = (now or datetime.now(tz=UTC)).astimezone(UTC)
    when = instant.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    rows = engine.state.memory_compaction_rows()
    tiers = {str(row["record_id"]): str(row.get("tier") or "hot") for row in rows}
    observations = {str(row["record_id"]): int(row.get("observations") or 0) for row in rows}

    min_size = int(getattr(settings, "min_cluster_size", 3) or 3)
    max_similarity = float(getattr(settings, "max_jaccard", DEFAULT_MAX_JACCARD))
    max_chars = int(getattr(settings, "max_input_chars", 6000) or 6000)
    max_calls = int(getattr(settings, "max_calls_per_pass", 20) or 20)

    buckets = _candidate_clusters(
        records, tiers, min_cluster_size=min_size, max_jaccard=max_similarity
    )
    store = MemoryStore(source.path)

    attempted = 0
    cached = 0
    written: list[dict[str, Any]] = []
    for key in sorted(buckets):
        if attempted >= max_calls:
            break
        members = buckets[key]
        if sum(len(m.text) for m in members) > max_chars:
            continue
        member_ids = [m.record_id for m in members]
        hash_ = params_hash(model_id=llm.model_id, member_ids=member_ids)

        if engine.state.memory_compaction_ledger(params_hash=hash_):
            cached += 1
            metrics.REGISTRY.inc("pheasant_memory_synthesis_calls_total", outcome="cached")
            continue

        attempted += 1
        completion = llm.try_complete(_SYSTEM_PROMPT, _prompt(members))
        if not completion or not completion.strip():
            metrics.REGISTRY.inc("pheasant_memory_synthesis_calls_total", outcome="empty")
            continue

        scope, subject, kind, _acl_class = key
        writer = next((m.written_by for m in members if m.written_by), None)
        record, created = store.append(
            completion.strip(),
            scope=scope,
            subject=subject or None,
            kind=kind,
            tags=(SYNTHESIZED_TAG,),
            written_by=writer,
            now=instant,
        )
        if not created:
            metrics.REGISTRY.inc("pheasant_memory_synthesis_calls_total", outcome="collision")
            continue
        metrics.REGISTRY.inc("pheasant_memory_synthesis_calls_total", outcome="synthesized")
        written.append(
            {
                "record_id": record.record_id,
                "member_ids": member_ids,
                "absorbed": sum(observations.get(m, 0) for m in member_ids) + len(member_ids),
                "params_hash": hash_,
            }
        )

    if not written:
        return {"attempted": attempted, "synthesized": 0, "cached": cached, "records": []}

    engine.sync_source(source.name, "incremental")

    demoted_total = 0
    for entry in written:
        demoted_total += engine.state.subsume_records(
            entry["record_id"],
            entry["member_ids"],
            absorbed_observations=entry["absorbed"],
            now=when,
            rule_id=RULE_ID,
            params_hash=entry["params_hash"],
            op="synthesize",
        )
    if demoted_total:
        metrics.REGISTRY.inc("pheasant_memory_compactions_total", demoted_total, op="synthesize")

    try:
        engine.graph_builder.add_memory_edges(engine.state, engine.config.memory.about_max_targets)
    except Exception:
        pass

    return {
        "attempted": attempted,
        "synthesized": len(written),
        "cached": cached,
        "records": [entry["record_id"] for entry in written],
    }
