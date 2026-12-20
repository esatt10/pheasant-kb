from __future__ import annotations

import dataclasses

import pytest

from pheasant.decision import (
    EmptyGateSet,
    Gate,
    GateSet,
    all_passed,
    blocking_failures,
)


def test_a_gate_set_cannot_be_constructed_empty() -> None:
    with pytest.raises(EmptyGateSet) as refused:
        GateSet([])
    assert "at least one gate" in str(refused.value)
    assert "GateSet.of()" in str(refused.value)


def test_no_gates_is_absence_rather_than_an_empty_set() -> None:
    assert GateSet.of([]) is None
    assert GateSet.of(None) is None
    assert GateSet.of([Gate("g", True)]) is not None


def test_a_decision_against_no_gates_has_not_passed_them() -> None:
    assert all_passed([]) is False
    assert all_passed(None) is False
    assert all_passed([Gate("g", passed=True)]) is True
    assert all_passed([Gate("a", True), Gate("b", False)]) is False


def test_the_invariant_holds_for_both_payload_shapes() -> None:
    assert all_passed([{"gate_id": "x", "passed": True}]) is True
    assert all_passed([{"gate_id": "x", "passed": False}]) is False
    assert all_passed([{"gate_id": "x"}]) is False


def test_blocking_failures_names_only_the_gates_that_may_veto() -> None:
    gates = [
        Gate("hard", passed=False, blocking=True),
        Gate("soft", passed=False, blocking=False),
        Gate("fine", passed=True, blocking=True),
    ]
    assert blocking_failures(gates) == ["hard"]
    assert GateSet(gates).blocking_failures == ["hard"]
    assert blocking_failures([]) == []
    assert all_passed([]) is False


def test_a_gate_set_is_always_truthy() -> None:
    assert bool(GateSet([Gate("g", True)])) is True
    assert len(GateSet([Gate("a", True), Gate("b", True)])) == 2


def test_a_gate_is_frozen() -> None:
    gate = Gate("g", passed=False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        gate.passed = True  # type: ignore[misc]


def test_the_evaluation_plane_delegates() -> None:
    from pheasant.evaluation.contracts import GateResult
    from pheasant.evaluation.runner import RunOutcome

    skipped = RunOutcome(run_id="r", snapshot_id="s", status="skipped")
    assert skipped.gates == []
    assert skipped.gates_passed is False

    ran = RunOutcome(
        run_id="r",
        snapshot_id="s",
        status="completed",
        gates=[GateResult(gate_id="acl", passed=True, observed=0.0, maximum=0.0)],
    )
    assert ran.gates_passed is True


def test_the_tuning_plane_delegates() -> None:
    from pheasant.tuning.contracts import Decision

    empty = Decision(decision_id="d", experiment_id="e", outcome="declined", reason="no")
    assert empty.gates_passed is False

    decided = Decision(
        decision_id="d",
        experiment_id="e",
        outcome="promoted",
        reason="yes",
        gates=({"gate_id": "holdout", "passed": True},),
    )
    assert decided.gates_passed is True


def test_the_tuning_gate_builder_keeps_its_wire_shape() -> None:
    from pheasant.tuning.gates import gate

    built = gate("holdout", True, summary="confirmed", observed=0.1, threshold=0.005)
    assert set(built) == {"gate_id", "passed", "blocking", "summary", "observed", "threshold"}
    assert built["gate_id"] == "holdout"
    assert built["passed"] is True
    assert built["blocking"] is True


def test_neither_plane_still_spells_the_guard_itself() -> None:
    import re
    from pathlib import Path

    from pheasant import decision as decision_module

    root = Path(decision_module.__file__).resolve().parent
    offenders: list[str] = []
    pattern = re.compile(r"bool\(\s*(?:self\.)?gates\s*\)\s*and\s+all\(")
    for path in sorted(root.rglob("*.py")):
        if path.name == "decision.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(root)}:{number}")
    assert not offenders, (
        "the empty-gate guard is spelled by hand again in: "
        + ", ".join(offenders)
        + " — use pheasant.decision.all_passed, which cannot be vacuous."
    )
