from __future__ import annotations

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.decision import EmptyGateSet, GateSet
from pheasant.readiness.contract import CAPABILITIES, build_contract, resolve
from pheasant.readiness.gates import GATE_SETS, evaluate_gates
from pheasant.readiness.probes import PROBE_ORDER, PROBES, ProbeResult


@pytest.mark.parametrize("capability", CAPABILITIES, ids=lambda cap: cap.logical)
def test_every_declared_implementation_exists(capability) -> None:
    if capability.unsupported_reason:
        assert not capability.implementation, (
            f"{capability.logical} is declared unsupported and also names an "
            "implementation. Pick one: a capability that exists is not unsupported."
        )
        return
    missing = [path for path in capability.implementation if resolve(path) is None]
    assert not missing, f"{capability.logical} names symbols nothing provides: {missing}"


@pytest.mark.parametrize("capability", CAPABILITIES, ids=lambda cap: cap.logical)
def test_every_declared_mcp_tool_is_served(capability) -> None:
    from pheasant.security.permissions import MCP_PERMISSIONS

    missing = [name for name in capability.mcp_tools if name not in MCP_PERMISSIONS]
    assert not missing, f"{capability.logical} names tools the server does not serve: {missing}"


@pytest.mark.parametrize("capability", CAPABILITIES, ids=lambda cap: cap.logical)
def test_every_declared_http_route_is_served(capability) -> None:
    from pheasant.security.permissions import HTTP_PERMISSIONS

    served = {path for _method, path in HTTP_PERMISSIONS}
    missing = [path for path in capability.http_routes if path != "*" and path not in served]
    assert not missing, f"{capability.logical} names routes the API does not serve: {missing}"


@pytest.mark.parametrize("capability", CAPABILITIES, ids=lambda cap: cap.logical)
def test_every_declared_probe_is_registered(capability) -> None:
    missing = [name for name in capability.probes if name not in PROBES]
    assert not missing, f"{capability.logical} names probes that do not exist: {missing}"


def test_every_registered_probe_runs_in_a_check() -> None:
    assert set(PROBES) == set(PROBE_ORDER)


def test_every_gate_names_probes_that_exist() -> None:
    for gate_set, specs in GATE_SETS.items():
        for spec in specs:
            missing = [name for name in spec.probes if name not in PROBES]
            assert not missing, f"{gate_set}.{spec.gate_id} names unknown probes: {missing}"


def test_the_contract_digest_ignores_probe_results() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": "digest"}})
    bare = build_contract(config)
    with_probes = build_contract(config, proven={"search_latency": True})
    assert bare["digest"] == with_probes["digest"]


def test_a_capability_with_no_probe_is_never_proven() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": "status"}})
    rows = {row["logical"]: row for row in build_contract(config)["capabilities"]}
    for capability in CAPABILITIES:
        if capability.probes or capability.unsupported_reason:
            continue
        assert rows[capability.logical]["status"] == "supported"


def test_an_unrun_capability_reports_declared_untested() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": "untested"}})
    rows = {row["logical"]: row for row in build_contract(config)["capabilities"]}
    assert rows["search"]["status"] == "declared_untested"

    proven = build_contract(config, proven={"retrieval_lineage": True, "search_latency": True})
    rows = {row["logical"]: row for row in proven["capabilities"]}
    assert rows["search"]["status"] == "proven"


def test_the_refusal_code_table_is_derived_from_the_exception_classes() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": "codes"}})
    codes = {row["code"] for row in build_contract(config)["refusal_codes"]}
    assert {"UNKNOWN_SOURCE", "SNAPSHOT_DRIFTED", "CORPUS_DENYLISTED", "REGION_BUSY"} <= codes


def test_a_gate_set_cannot_be_built_from_nothing() -> None:
    with pytest.raises(EmptyGateSet):
        GateSet([])


def test_a_gate_set_whose_probes_all_skipped_is_none_not_passing() -> None:
    skipped = ProbeResult("memory_export", None, "skipped", skipped_reason="memory is off")
    gates, not_evaluated = evaluate_gates("memory", {"memory_export": skipped})
    assert gates is None
    assert any(row["gate_id"] == "memory_auditable" for row in not_evaluated)
    assert "memory is off" in str(not_evaluated)


def test_a_partly_skipped_gate_set_does_not_report_passing() -> None:
    from pheasant.readiness.runner import _verdict

    passing = ProbeResult("memory_state_reported", True, "ok")
    gates, skipped = evaluate_gates("memory", {"memory_state_reported": passing})
    assert gates is not None
    assert gates.passed is True
    assert skipped
    assert _verdict(gates, skipped) is None


def test_a_failure_stands_even_when_other_gates_were_skipped() -> None:
    from pheasant.readiness.runner import _verdict

    failing = ProbeResult("memory_state_reported", False, "no memory state reported")
    gates, skipped = evaluate_gates("memory", {"memory_state_reported": failing})
    assert _verdict(gates, skipped) is False


@pytest.mark.parametrize(
    "patterns",
    [
        ("benchmark/*",),
        ("**/*.json",),
        ("*.answers.json",),
        ("eval/**",),
        ("benchmark/*", "*.answers.json"),
    ],
)
def test_the_contamination_probe_derives_a_path_that_is_actually_refused(
    patterns: tuple[str, ...],
) -> None:
    from pheasant.readiness.probes.ingestion import _first_matching_name
    from pheasant.services.errors import ContaminationRefused
    from pheasant.services.ingestion import check_denylist

    candidate = _first_matching_name(patterns)
    with pytest.raises(ContaminationRefused):
        check_denylist(candidate, patterns)


def test_an_underivable_denylist_skips_rather_than_failing() -> None:
    from pheasant.readiness.probes import NotRunnable
    from pheasant.readiness.probes.ingestion import _first_matching_name

    with pytest.raises(NotRunnable):
        _first_matching_name(("[!a-z]",))
