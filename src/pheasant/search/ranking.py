from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any

logger = logging.getLogger(__name__)

OVERLAY_TTL_SECONDS = 30.0

PARAMETER_STAGES: dict[str, str] = {
    "title_weight": "lexical_candidates",
    "path_weight": "lexical_candidates",
    "heading_weight": "lexical_candidates",
    "text_weight": "lexical_candidates",
    "depth_prior": "structural_prior",
    "test_prior": "structural_prior",
    "sample_prior": "structural_prior",
    "prefer_bonus": "structural_prior",
    "prior_floor": "structural_prior",
    "rrf_k": "fusion",
    "text_arm_weight": "fusion",
    "vector_arm_weight": "fusion",
    "graph_arm_weight": "fusion",
    "filter_overfetch": "filters",
}

BOUNDS: dict[str, tuple[float, float]] = {
    "title_weight": (0.0, 64.0),
    "path_weight": (0.0, 64.0),
    "heading_weight": (0.0, 64.0),
    "text_weight": (0.0, 64.0),
    "depth_prior": (0.0, 2.0),
    "test_prior": (0.0, 8.0),
    "sample_prior": (0.0, 8.0),
    "prefer_bonus": (0.0, 4.0),
    "prior_floor": (0.01, 4.0),
    "rrf_k": (1.0, 1000.0),
    "text_arm_weight": (0.0, 8.0),
    "vector_arm_weight": (0.0, 8.0),
    "graph_arm_weight": (0.0, 8.0),
    "filter_overfetch": (1.0, 10.0),
}


DEFAULT_FILTER_OVERFETCH = 3.0


def clamp(name: str, value: float) -> float:
    low, high = BOUNDS.get(name, (float("-inf"), float("inf")))
    return min(max(float(value), low), high)


@dataclass(frozen=True)
class RankingParameters:
    title_weight: float = 8.0
    path_weight: float = 3.0
    heading_weight: float = 2.0
    text_weight: float = 1.0
    depth_prior: float = 0.05
    test_prior: float = 0.60
    sample_prior: float = 0.30
    prefer_bonus: float = 0.35
    prior_floor: float = 0.25
    rrf_k: float = 60.0
    text_arm_weight: float = 1.0
    vector_arm_weight: float = 1.0
    graph_arm_weight: float = 1.0
    filter_overfetch: float = DEFAULT_FILTER_OVERFETCH
    provenance: str = "default"
    bundle_id: str = ""

    def __post_init__(self) -> None:
        for name in PARAMETER_STAGES:
            object.__setattr__(self, name, clamp(name, getattr(self, name)))

    def overfetch(self, max_results: int, *, filtering: bool) -> int:
        if not filtering:
            return max(0, int(max_results))
        return max(int(max_results), int(int(max_results) * self.filter_overfetch))

    @property
    def bm25_weights(self) -> str:
        return (
            f"0.0, 0.0, 0.0, {float(self.title_weight)}, "
            f"{float(self.path_weight)}, {float(self.heading_weight)}, {float(self.text_weight)}"
        )

    @property
    def ts_rank_weights(self) -> str:
        weights = [self.text_weight, self.heading_weight, self.path_weight, self.title_weight]
        scale = max(weights) or 1.0
        return ", ".join(str(round(value / scale, 6)) for value in weights)

    def arm_weight(self, arm: str) -> float:
        return {
            "text": self.text_arm_weight,
            "vector": self.vector_arm_weight,
            "graph": self.graph_arm_weight,
        }.get(arm, 1.0)

    def values(self) -> dict[str, float]:
        return {name: float(getattr(self, name)) for name in sorted(PARAMETER_STAGES)}

    def with_overlay(self, overlay: dict[str, Any], *, provenance: str, bundle_id: str = ""):
        changes: dict[str, Any] = {}
        for name, value in (overlay or {}).items():
            if name not in PARAMETER_STAGES:
                logger.debug("ranking: ignoring unknown overlay parameter %r", name)
                continue
            try:
                changes[name] = clamp(name, float(value))
            except (TypeError, ValueError):
                logger.warning("ranking: overlay parameter %r is not a number", name)
        return replace(self, **changes, provenance=provenance, bundle_id=bundle_id)

    @classmethod
    def from_config(cls, config: Any) -> RankingParameters:
        settings = getattr(getattr(config, "search", None), "ranking", None)
        if settings is None:
            return cls()
        values = {
            name: getattr(settings, name)
            for name in PARAMETER_STAGES
            if getattr(settings, name, None) is not None
        }
        return cls(**values, provenance="config")

    def describe(self) -> dict[str, Any]:
        return {
            "provenance": self.provenance,
            "bundle_id": self.bundle_id,
            "values": self.values(),
        }


DEFAULT_RANKING = RankingParameters()


def resolver_for(config: Any, state: Any) -> RankingResolver:
    return RankingResolver(
        base=RankingParameters.from_config(config),
        state=state,
        kb_id=str(getattr(config, "knowledge_base_id", "") or ""),
    )


@dataclass
class RankingResolver:
    base: RankingParameters = field(default_factory=RankingParameters)
    state: Any = None
    kb_id: str = ""
    ttl_seconds: float = OVERLAY_TTL_SECONDS
    _current: RankingParameters | None = field(default=None, repr=False)
    _checked_at: float = field(default=0.0, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def current(self) -> RankingParameters:
        with self._lock:
            now = time.monotonic()
            if self._current is not None and (now - self._checked_at) < self.ttl_seconds:
                return self._current
            self._checked_at = now
            self._current = self._resolve()
            return self._current

    def invalidate(self) -> None:
        with self._lock:
            self._current = None
            self._checked_at = 0.0

    def _resolve(self) -> RankingParameters:
        if self.state is None or not self.kb_id:
            return self.base
        try:
            from pheasant.tuning.store import active_overlay

            overlay = active_overlay(self.state, self.kb_id)
        except Exception:  # noqa: BLE001 - ranking must survive a missing plane
            logger.debug("ranking: could not read the active overlay", exc_info=True)
            return self.base
        if not overlay:
            return self.base
        return self.base.with_overlay(
            overlay.get("parameters") or {},
            provenance="bundle",
            bundle_id=str(overlay.get("bundle_id") or ""),
        )
