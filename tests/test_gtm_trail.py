from __future__ import annotations

import pytest

pytest.importorskip("pheasant_capture")
pytest.importorskip("pheasant_gtm")

from pheasant_capture import trail  # noqa: E402
from pheasant_gtm import workflow  # noqa: E402

from pheasant.graph.entity_registry import Seeds  # noqa: E402


def test_gtm_research_reports_its_fetches_as_agent_reads() -> None:
    run: dict = {"run_id": "run-1"}
    workflow._after_read(run, "https://acme.example/about", None)
    workflow._after_read(run, "https://acme.example/blocked", RuntimeError("boom"))
    reads = workflow.agent_reads(run)
    assert [r["url"] for r in reads] == ["https://acme.example/about"]
    assert reads[0]["agent"] == "gtm" and reads[0]["task"] == "run-1"
    assert reads[0]["id"] == "gtm:run-1:https://acme.example/about"
    for n in range(workflow.AGENT_READS_KEPT + 5):
        workflow._after_read(run, f"https://acme.example/p{n}", None)
    assert len(run["agent_reads"]) == workflow.AGENT_READS_KEPT


def test_company_pages_resolve_through_the_entity_registry() -> None:
    seeds = Seeds.from_entries(
        [
            {"id": "gtm:acme", "label": "Acme", "names": ["Acme"], "domains": ["acme.example"]},
            {"id": "gtm:zeta", "label": "Zeta", "names": ["Zeta"], "domains": ["zeta.example"]},
        ]
    )
    assert trail._company(None, "kb", "https://www.acme.example/careers", "Jobs", seeds) == "acme"
    assert trail._company(None, "kb", "https://zeta.example/", "", seeds) == "zeta"
    assert trail._company(None, "kb", "https://other.example/", "Other", seeds) is None
