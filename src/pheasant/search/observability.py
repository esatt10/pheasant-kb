from __future__ import annotations

import hashlib
import logging
from typing import Any

logger = logging.getLogger(__name__)

ARMS: tuple[str, ...] = ("text", "vector", "graph")

EMPTY_STAGES: tuple[str, ...] = ("no_candidates", "filters", "fusion")


def observe_search(payload: dict[str, Any], stages: dict[str, Any] | None) -> None:
    try:
        _emit(payload, stages)
    except Exception:  # noqa: BLE001 - telemetry must never fail a search
        logger.debug("retrieval telemetry failed", exc_info=True)


def _emit(payload: dict[str, Any], stages: dict[str, Any] | None) -> None:
    from pheasant.telemetry import metrics

    registry = metrics.REGISTRY
    counts = payload.get("counts") or {}
    results = payload.get("results") or []

    failed = set((stages or {}).get("arms_failed") or [])
    skipped = set(payload.get("arms_skipped") or [])
    ran = set((stages or {}).get("arms_run") or []) or {arm for arm in ARMS if arm in counts}
    for arm in ARMS:
        if arm not in ran and arm not in counts:
            continue
        size = int(counts.get(arm) or 0)
        outcome = "ok" if size else "empty"
        if arm in failed:
            outcome = "failed"
        elif arm in skipped:
            outcome = "skipped"
        registry.inc("pheasant_retrieval_arm_total", arm=arm, outcome=outcome)
        registry.observe("pheasant_retrieval_arm_candidates", float(size), arm=arm)

    for item in results:
        arms = str(item.get("retrieved_by") or "")
        if arms:
            registry.inc("pheasant_retrieval_fusion_contributions_total", arms=arms)

    if not stages:
        if not results:
            registry.inc(
                "pheasant_retrieval_empty_total",
                stage="no_candidates" if not any(counts.get(a) for a in ARMS) else "fusion",
            )
        return

    for name, per_arm in (stages.get("filters") or {}).items():
        for arm, dropped in (per_arm or {}).items():
            if dropped:
                registry.inc(
                    "pheasant_retrieval_filtered_total",
                    float(len(dropped)),
                    filter=str(name),
                    arm=str(arm),
                )

    fused = list((stages.get("fusion") or {}).get("ranked") or [])
    registry.observe("pheasant_retrieval_fusion_depth", float(len(fused)))
    if len(fused) > len(results):
        registry.inc("pheasant_retrieval_truncated_total")

    if not results:
        registry.inc("pheasant_retrieval_empty_total", stage=empty_stage(stages))


def empty_stage(stages: dict[str, Any]) -> str:
    candidates = stages.get("candidates") or {}
    if not any(candidates.get(arm) for arm in ARMS):
        return "no_candidates"
    surviving = stages.get("surviving") or {}
    if not any(surviving.get(arm) for arm in ARMS):
        return "filters"
    return "fusion"


def stage_digest(payload: dict[str, Any], stages: dict[str, Any] | None) -> dict[str, Any]:
    counts = payload.get("counts") or {}
    digest: dict[str, Any] = {
        "returned": len(payload.get("results") or []),
        "arms": {arm: int(counts.get(arm) or 0) for arm in ARMS if arm in counts},
    }
    if not stages:
        return digest
    digest["arms_failed"] = sorted(stages.get("arms_failed") or [])
    if stages.get("arms_skipped"):
        digest["arms_skipped"] = sorted(stages["arms_skipped"])
    filters = {
        name: sum(len(dropped) for dropped in (per_arm or {}).values())
        for name, per_arm in (stages.get("filters") or {}).items()
    }
    if any(filters.values()):
        digest["filtered"] = {name: n for name, n in filters.items() if n}
    fused = list((stages.get("fusion") or {}).get("ranked") or [])
    digest["fused_depth"] = len(fused)
    digest["truncated"] = len(fused) > digest["returned"]
    parameters = stages.get("parameters") or {}
    if parameters.get("bundle_id"):
        digest["bundle_id"] = parameters["bundle_id"]
    digest["provenance"] = parameters.get("provenance", "")
    if not digest["returned"]:
        digest["empty_stage"] = empty_stage(stages)
    return digest


def should_sample(rate: float, trace_id: str) -> bool:
    if rate <= 0.0:
        return False
    if rate >= 1.0:
        return True
    if not trace_id:
        return False
    digest = hashlib.blake2b(trace_id.encode("utf-8"), digest_size=8).digest()
    return (int.from_bytes(digest, "big") / float(1 << 64)) < rate


def count_lexical(index: str, path: str) -> None:
    try:
        from pheasant.telemetry import metrics

        metrics.REGISTRY.inc("pheasant_retrieval_lexical_total", index=index, path=path)
    except Exception:  # noqa: BLE001 - telemetry must never fail a search
        logger.debug("lexical telemetry failed", exc_info=True)
