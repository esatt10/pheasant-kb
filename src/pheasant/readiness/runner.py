from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pheasant.readiness.contract import build_contract
from pheasant.readiness.gates import GATE_SETS, evaluate_gates
from pheasant.readiness.probes import (
    PROBE_ORDER,
    ProbeContext,
    ProbeResult,
    new_run_id,
    run_probes,
)
from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

DEFAULT_GATE_SETS = tuple(GATE_SETS)


def run_readiness_check(
    services: ServiceContext,
    *,
    sync: Callable[[str], Any] | None = None,
    gate_sets: tuple[str, ...] = DEFAULT_GATE_SETS,
    probes: tuple[str, ...] = PROBE_ORDER,
    run_id: str | None = None,
) -> dict[str, Any]:
    context = ProbeContext(services=services, sync=sync, run_id=run_id or new_run_id())
    results = run_probes(context, probes)
    by_id: dict[str, ProbeResult] = {result.probe_id: result for result in results}

    verdicts: dict[str, Any] = {}
    for name in gate_sets:
        gates, skipped = evaluate_gates(name, by_id)
        verdicts[name] = {
            "passed": _verdict(gates, skipped),
            "evaluated": 0 if gates is None else len(gates),
            "blocking_failures": [] if gates is None else gates.blocking_failures,
            "gates": [] if gates is None else gates.as_dicts(),
            "skipped": skipped,
        }

    proven = {result.probe_id: bool(result.passed) for result in results if result.ran}
    return {
        "run_id": context.run_id,
        "checked_at": datetime.now(tz=UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "knowledge_base": services.knowledge_base(None),
        "verdict": _overall(verdicts),
        "gate_sets": verdicts,
        "probes": [result.as_dict() for result in results],
        "contract": build_contract(services.config, proven=proven),
        "summary": _summarise(verdicts, results),
    }


def _verdict(gates: Any, skipped: list[dict[str, Any]]) -> bool | None:
    if gates is None:
        return None
    if not gates.passed:
        return False
    return None if skipped else True


def _now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _overall(verdicts: dict[str, Any]) -> str:
    core = verdicts.get("core") or {}
    if core.get("passed") is None:
        return "incomplete"
    if not core.get("passed"):
        return "no-go"
    unevaluated = [name for name, row in verdicts.items() if row.get("passed") is None]
    if any(row.get("passed") is False for row in verdicts.values()):
        return "core-only"
    return "incomplete-beyond-core" if unevaluated else "go"


def _summarise(verdicts: dict[str, Any], results: list[ProbeResult]) -> dict[str, Any]:
    ran = [result for result in results if result.ran]
    return {
        "probes_run": len(ran),
        "probes_passed": sum(1 for result in ran if result.passed),
        "probes_failed": sorted(result.probe_id for result in ran if not result.passed),
        "probes_skipped": {
            result.probe_id: result.skipped_reason for result in results if not result.ran
        },
        "gate_sets_passed": sorted(
            name for name, row in verdicts.items() if row.get("passed") is True
        ),
        "gate_sets_failed": sorted(
            name for name, row in verdicts.items() if row.get("passed") is False
        ),
        "gate_sets_incomplete": sorted(
            name for name, row in verdicts.items() if row.get("passed") is None
        ),
    }


def render_report(report: dict[str, Any]) -> str:
    lines = [
        f"# Readiness — {report['knowledge_base']}",
        "",
        f"**Verdict: {report['verdict'].upper()}** · run `{report['run_id']}` · "
        f"{report['checked_at']} · contract `{report['contract']['digest']}`",
        "",
    ]
    summary = report["summary"]
    lines += [
        f"{summary['probes_passed']}/{summary['probes_run']} probes passed, "
        f"{len(summary['probes_skipped'])} skipped.",
        "",
    ]

    for name, row in report["gate_sets"].items():
        if row["passed"] is True:
            state = "PASS"
        elif row["passed"] is False:
            state = "FAIL"
        elif row["evaluated"]:
            state = f"INCOMPLETE ({row['evaluated']} of "
            state += f"{row['evaluated'] + len(row['skipped'])} gates evaluated)"
        else:
            state = "NOT EVALUATED"
        lines.append(f"## {name} — {state}")
        lines.append("")
        for gate in row["gates"]:
            mark = "x" if gate["passed"] else " "
            lines.append(f"- [{mark}] `{gate['gate_id']}` — {gate['summary']}")
        for skip in row["skipped"]:
            lines.append(f"- [~] `{skip['gate_id']}` — not evaluated: {skip['reason']}")
        lines.append("")

    failing = [probe for probe in report["probes"] if probe["passed"] is False]
    if failing:
        lines += ["## Failing probes", ""]
        for probe in failing:
            lines.append(f"### `{probe['probe_id']}`")
            lines.append("")
            lines.append(probe["summary"])
            lines.append("")
            for key, value in sorted(probe["observed"].items()):
                lines.append(f"- {key}: `{value}`")
            lines.append("")

    unsupported = report["contract"]["unsupported"]
    if unsupported:
        lines += ["## Declared unsupported", ""]
        for capability in report["contract"]["capabilities"]:
            if capability["status"] != "unsupported":
                continue
            lines.append(
                f"- **{capability['logical']}** ({capability['gap']}) — "
                f"{capability.get('detail') or capability['summary']}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
