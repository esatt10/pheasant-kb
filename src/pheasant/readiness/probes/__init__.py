from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

PROBE_SOURCE = "__readiness__probe"

PROBE_MARKER = "zarquon-quilfeather"


@dataclass
class ProbeResult:
    probe_id: str
    passed: bool | None
    summary: str
    observed: dict[str, Any] = field(default_factory=dict)
    skipped_reason: str = ""
    duration_ms: float = 0.0

    @property
    def ran(self) -> bool:
        return self.passed is not None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "probe_id": self.probe_id,
            "passed": self.passed,
            "summary": self.summary,
            "observed": self.observed,
            "duration_ms": round(self.duration_ms, 3),
        }
        if self.skipped_reason:
            payload["skipped_reason"] = self.skipped_reason
        return payload


@dataclass
class ProbeContext:
    services: ServiceContext
    sync: Callable[[str], Any] | None = None
    run_id: str = ""

    @property
    def config(self) -> Any:
        return self.services.config

    @property
    def state(self) -> Any:
        return self.services.state

    def settings(self) -> Any:
        return getattr(self.config, "readiness", None)


PROBES: dict[str, Callable[[ProbeContext], ProbeResult]] = {}


def probe(probe_id: str) -> Callable[[Callable[..., ProbeResult]], Callable[..., ProbeResult]]:
    def decorate(fn: Callable[..., ProbeResult]) -> Callable[..., ProbeResult]:
        def wrapper(context: ProbeContext) -> ProbeResult:
            started = time.perf_counter()
            try:
                result = fn(context)
            except NotRunnable as exc:
                result = ProbeResult(probe_id, None, str(exc), skipped_reason=str(exc))
            except Exception as exc:  # noqa: BLE001 - a crash is a finding
                logger.warning("readiness: probe %s raised", probe_id, exc_info=True)
                result = ProbeResult(
                    probe_id,
                    False,
                    f"probe raised {type(exc).__name__}: {exc}",
                    observed={"exception": type(exc).__name__},
                )
            result.duration_ms = (time.perf_counter() - started) * 1000.0
            return result

        PROBES[probe_id] = wrapper
        return wrapper

    return decorate


class NotRunnable(RuntimeError): ...


PROBE_ORDER: tuple[str, ...] = (
    "service_identity",
    "mcp_discovery",
    "ingest_roundtrip",
    "idempotent_write",
    "partial_failure",
    "index_barrier",
    "reconciliation",
    "contamination_refused",
    "resolve_result",
    "retrieval_lineage",
    "memory_state_reported",
    "memory_export",
    "memory_as_of",
    "corpus_as_of",
    "principal_isolation",
    "structured_errors",
    "search_latency",
    "concurrent_writers",
    "snapshot_seal",
    "snapshot_drift_refused",
)


def run_probes(context: ProbeContext, only: tuple[str, ...] | None = None) -> list[ProbeResult]:
    selected = only or PROBE_ORDER
    unknown = [name for name in selected if name not in PROBES]
    if unknown:
        raise KeyError(f"unknown probes: {', '.join(unknown)}")
    return [PROBES[name](context) for name in selected]


def probe_source_id(config: Any) -> str:
    return f"{getattr(getattr(config, 'pheasant', None), 'name', 'pheasant')}:{PROBE_SOURCE}"


def new_run_id() -> str:
    return uuid.uuid4().hex[:8]


from pheasant.readiness.probes import identity as _identity  # noqa: E402,F401
from pheasant.readiness.probes import ingestion as _ingestion  # noqa: E402,F401
from pheasant.readiness.probes import integrity as _integrity  # noqa: E402,F401
from pheasant.readiness.probes import retrieval as _retrieval  # noqa: E402,F401
