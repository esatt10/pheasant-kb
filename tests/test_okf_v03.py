from __future__ import annotations

from pheasant.graph.okf import plan_source
from pheasant.graph.okf_index import freshness
from pheasant.ingestion.okf import parse_okf
from tests.test_okf_bundles import _artifacts

ROOT = (
    "---\nokf_version: {v}\ntitle: Retail\n---\n\n# All\n\n* [Old](metrics/old.md)\n"
)
OLD = "---\ntype: Metric\nstatus: deprecated\nsuperseded_by: /metrics/new.md\n---\nMoved.\n"
NEW = (
    "---\ntype: Metric\ntitle: New\ngenerated: { by: bot/1, at: '2026-06-20T00:00:00Z' }\n"
    "verified: { by: 'human:kim', at: '2026-06-01T00:00:00Z' }\n---\nSee [x](metrics/other.md).\n"
)
OTHER = "---\ntype: Metric\ntitle: Other\n---\nText.\n"


def plan(version: str):
    files = {
        "index.md": ROOT.format(v=version),
        "metrics/old.md": OLD,
        "metrics/new.md": NEW,
        "metrics/other.md": OTHER,
    }
    return plan_source("kb", "docs", _artifacts(files))


def edges(found, kind: str) -> set[tuple[str, str]]:
    return {(e.source, e.target) for e in found.edges if e.type == kind}


def bundle(found) -> dict:
    return next(n.attrs for n in found.nodes if n.type == "okf_bundle")


def test_a_moved_page_supersedes_and_only_current_checks_count() -> None:
    new = plan('"0.3"')
    moved = [e for e in new.edges if e.type == "supersedes"]
    assert [e.attrs["rule"] for e in moved] == ["superseded_by"]
    assert "new.md" in moved[0].source and "old.md" in moved[0].target
    assert bundle(new)["trust_counts"] == {"unverified": 3}
    assert bundle(new)["bundle_title"] == "Retail"


def test_an_earlier_bundle_reads_as_it_did() -> None:
    old = plan('"0.2"')
    assert bundle(old)["trust_counts"] == {"human-reviewed": 1, "unverified": 2}
    assert "bundle_title" not in bundle(old)
    linked = {t for _s, t in edges(old, "links_to")}
    assert any("other.md" in t for t in linked)
    assert not any("other.md" in t for _s, t in edges(plan('"0.3"'), "links_to"))


def test_a_date_that_does_not_parse_is_never_fresh() -> None:
    okf = parse_okf("a.md", "---\ntype: Metric\nstale_after: next spring\n---\nx\n")
    assert freshness({"listed": True, "statement": "current"}, okf)["verdict"] == "stale"
