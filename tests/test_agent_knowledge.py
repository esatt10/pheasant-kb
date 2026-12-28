from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import briefs, changes, findings, job_spaces, kb_scope
from pheasant.services.errors import (
    ClaimLost,
    FindingChanged,
    FindingNotFound,
    InvalidRequest,
    JobClosed,
    JobSpaceNotFound,
)
from tests.feed import until

pytestmark = pytest.mark.module_database

PAGES = {
    "billing.md": "# Invoice rounding\n\nInvoice totals are rounded half up in the ledger.\n",
    "payroll.md": "# Payroll\n\nThe payroll export runs on the last Friday.\n",
    "retry.md": "# Webhook retries\n\nThe webhook sender retries five times.\n",
}
TASK = "Fix the invoice rounding in the ledger totals"


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    root = tmp_path_factory.mktemp("agents")
    folder = root / "workspace" / "docs"
    folder.mkdir(parents=True)
    for name, text in PAGES.items():
        (folder / name).write_text(text, encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "shared",
                "state_path": str(root / "state"),
                "workspace_root": str(root / "workspace"),
                "exports_path": str(root / "exports"),
                "defaults": "standalone",
            },
            "server": {"host": "127.0.0.1"},
            "security": {"acl_enforced": True, "default_visibility": "public"},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(folder),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    tools.engine.reload_graph()
    tools.folder = folder
    tools.state.execute(
        "UPDATE artifacts SET acl=? WHERE relative_path='payroll.md'",
        ('{"public": false, "allow": ["ana", "user:ana"]}',),
    )
    kb_scope.invalidate()
    yield tools
    tools.engine.state.close()


@pytest.fixture
def client(region: Any, tmp_path: Path) -> TestClient:
    return TestClient(create_app(region.config, config_path=tmp_path / "pheasant.yaml"))


def _leave(region: Any, text: str, page: str = "billing.md", who: str = "ana", **more: Any) -> dict:
    kind = more.pop("kind", "fact")
    return findings.leave(
        region.services,
        findings.LeaveRequest(
            (findings.Finding(text, kind, ({"source": "docs", "path": page},), "read it"),),
            agent="coder",
            session="s1",
            principal=who,
            **more,
        ),
    )["findings"][0]


def _brief(region: Any, task: str = TASK, who: str = "ben", **more: Any) -> dict[str, Any]:
    return briefs.build(region.services, briefs.BriefRequest(task, principal=who, **more))


def _ids(brief: dict[str, Any]) -> set[str]:
    return {item["id"] for section in brief["sections"] for item in section["items"]}


def _confirm(region: Any, finding: dict[str, Any], who: str = "ana", **more: Any) -> dict:
    return findings.review(
        region.services, finding["id"], "confirm", finding["version"], principal=who, **more
    )


def test_a_finding_reaches_others_only_after_a_person_confirms(region):
    left = _leave(region, "Invoice rounding happens in the ledger, not in the cart.")
    assert left["state"] == "proposed" and left["evidence"][0]["sha256"]
    assert left["id"] not in _ids(_brief(region))
    assert left["id"] in _ids(_brief(region, who="ana")), "its writer's own agents see it"
    shared = _confirm(region, left)
    assert shared["state"] == "shared" and shared["record_id"]
    brief = _brief(region)
    assert left["id"] in _ids(brief)
    assert "confirmed by ana" in brief["text"] and "docs/billing.md" in brief["text"]


def test_a_brief_is_small_and_says_why_it_is_empty(region):
    nothing = _brief(region, "Repaint the harbour lighthouse stairwell")
    assert nothing["items"] == 0 and nothing["text"] == "" and "nothing" in nothing["reason"]
    small = _brief(region, max_tokens=200)
    assert len(small["text"]) <= 200 * briefs.CHARS_PER_TOKEN + 200
    with pytest.raises(InvalidRequest):
        _brief(region, "")


def test_a_finding_must_cite_a_page_the_writer_can_open(region):
    with pytest.raises(InvalidRequest):
        findings.leave(region.services, findings.LeaveRequest((findings.Finding("x"),)))
    with pytest.raises(InvalidRequest, match="not found"):
        _leave(region, "The payroll export is on Friday.", "payroll.md", who="ben")


def test_safe_4_a_finding_is_hidden_from_anyone_who_cannot_open_every_page(region, client):
    left = _leave(region, "The payroll export runs on the last Friday.", "payroll.md")
    shared = _confirm(region, left)
    assert shared["state"] == "shared"
    assert shared["record_id"] is None, "its text never enters the shared search index"
    task = "When does the payroll export run"
    assert left["id"] in _ids(_brief(region, task, who="ana"))
    assert left["id"] not in _ids(_brief(region, task, who="ben"))
    with pytest.raises(FindingNotFound):
        findings.get(region.services, left["id"], principal="ben")
    listed = client.get("/artifacts/findings", params={"state": "shared", "principal": "ben"})
    assert left["id"] not in listed.text

    def seen(who: str) -> list[dict[str, Any]]:
        return changes.list_changes(region.services, principal=who, limit=200)["changes"]

    def told(feed: list[dict[str, Any]]) -> bool:
        return left["id"] in {change.get("finding") for change in feed}

    assert told(until(lambda: seen("ana"), told))
    feed = seen("ben")
    assert left["id"] not in {change.get("finding") for change in feed}
    assert "docs/payroll.md" not in {f"{c.get('source')}/{c.get('path')}" for c in feed}


def test_a_decision_is_bound_to_the_version_read_and_counts_once(region):
    left = _leave(region, "The ledger keeps four decimals before it rounds an invoice.")
    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(lambda _i: _try(lambda: _confirm(region, left)), range(4)))
    assert sorted(outcomes) == ["changed", "changed", "changed", "ok"]
    with pytest.raises(FindingChanged):
        findings.review(region.services, left["id"], "reject", 1, reason="no", principal="ana")
    again = _leave(region, "The ledger keeps four decimals before it rounds an invoice.")
    assert again["state"] == "shared" and again["times_left"] == 2, "a repeat keeps the decision"


def _try(work: Any) -> str:
    try:
        work()
        return "ok"
    except FindingChanged:
        return "changed"


def test_a_rejected_finding_stays_rejected_and_keeps_its_reason(region):
    left = _leave(region, "Invoice rounding is done by the printer.")
    with pytest.raises(InvalidRequest):
        findings.review(region.services, left["id"], "reject", 1, principal="ana")
    gone = findings.review(
        region.services, left["id"], "reject", 1, reason="guesswork", principal="ana"
    )
    assert gone["state"] == "rejected" and gone["state_reason"] == "guesswork"
    assert left["id"] not in _ids(_brief(region, who="ana"))


def test_a_flagged_finding_leaves_briefs_until_a_person_looks(region):
    left = _confirm(region, _leave(region, "Ledger invoice rounding ignores discounts."))
    flagged = findings.flag(region.services, left["id"], "discounts are included", principal="ben")
    assert flagged["flagged"] and flagged["state"] == "needs_a_look"
    assert left["id"] not in _ids(_brief(region))
    back = _confirm(region, flagged)
    assert back["state"] == "shared"


def test_a_changed_page_sends_its_finding_back_and_an_unused_one_expires(region):
    left = _confirm(region, _leave(region, "The webhook sender retries five times.", "retry.md"))
    old = _confirm(region, _leave(region, "Webhook retries wait a minute.", "retry.md"))
    region.state.execute("UPDATE artifacts SET sha256='changed' WHERE relative_path='retry.md'")
    moved = findings.recheck(region.services, unused_days=28)
    assert moved["needs_a_look"] == 2
    assert (
        "retry.md changed"
        in findings.get(region.services, left["id"], principal="ana")["state_reason"]
    )
    region.state.execute(
        "UPDATE memory_candidates SET last_used_at='2026-01-01T00:00:00+00:00' WHERE id=?",
        (old["id"],),
    )
    assert findings.recheck(region.services, unused_days=28)["expired"] == 1
    assert findings.get(region.services, old["id"], principal="ana")["state"] == "expired"


def test_safe_3_an_agents_ranking_rule_waits_for_a_person(region, client):
    answer = client.post(
        "/artifacts/records",
        json={"text": "ledger => billing", "kind": "alias", "scope": "org", "agent": "coder"},
    ).json()
    assert answer["status"] == "proposed" and answer["artifact_id"] is None
    assert client.get("/artifacts/records", params={"scope": "org"}).json()["records"] == [
        record
        for record in client.get("/artifacts/records", params={"scope": "org"}).json()["records"]
        if record["kind"] != "alias"
    ]
    assert answer["finding"]["id"] not in client.get("/artifacts/candidates").text
    refused = client.post(f"/artifacts/candidates/{answer['finding']['id']}/promote")
    assert refused.status_code == 404, "the older queue cannot confirm around the version check"


def test_api_2_an_org_record_without_evidence_starts_proposed(region, client):
    bare = client.post("/artifacts/records", json={"text": "Rounding is hard.", "scope": "org"})
    assert bare.status_code == 200 and bare.json()["status"] == "proposed"
    cited = client.post(
        "/artifacts/records",
        json={
            "text": "Ledger totals are rounded half up.",
            "scope": "org",
            "evidence": [{"source": "docs", "path": "billing.md"}],
        },
    ).json()
    assert cited["artifact_id"] and "billing.md" in cited["record"]["text"]


def test_five_agents_share_a_job_and_no_two_get_the_same_part(region):
    names = [f"question {number}" for number in range(5)]
    request = job_spaces.OpenRequest(TASK, tuple(names), agent="lead", principal="ana")
    opened = [job_spaces.open_space(region.services, request) for _ in range(2)]
    job = opened[0]["job"]
    assert opened[1]["job"] == job and not opened[1]["opened"], "asking twice opens one job"

    def work(number: int) -> int:
        claim = job_spaces.ClaimRequest(job, f"helper-{number}", principal="ana")
        return int(job_spaces.claim(region.services, claim)["claimed"]["part"])

    with ThreadPoolExecutor(5) as pool:
        assert sorted(pool.map(work, range(5))) == [1, 2, 3, 4, 5]
    empty = job_spaces.claim(region.services, job_spaces.ClaimRequest(job, principal="ana"))
    assert empty["claimed"] is None

    note = _leave(region, "The cart passes unrounded invoice lines.", job=job)
    seen = job_spaces.claim(region.services, job_spaces.ClaimRequest(job, principal="ana"))
    assert [f["id"] for f in seen["findings"]] == [note["id"]]
    with pytest.raises(JobSpaceNotFound):
        job_spaces.get(region.services, job, principal="ben")


def test_a_lost_claim_cannot_finish_the_part(region):
    request = job_spaces.OpenRequest("Audit webhook retries", ("one",), principal="ana")
    job = job_spaces.open_space(region.services, request)["job"]
    first = job_spaces.claim(region.services, job_spaces.ClaimRequest(job, "a", principal="ana"))
    region.state.execute(
        "UPDATE agent_job_parts SET claimed_until='2026-01-01T00:00:00+00:00' WHERE job_id=?",
        (job,),
    )
    second = job_spaces.claim(region.services, job_spaces.ClaimRequest(job, "b", principal="ana"))
    part, epoch = second["claimed"]["part"], second["claimed"]["epoch"]
    assert epoch == first["claimed"]["epoch"] + 1

    def finish(agent: str, held: int) -> dict[str, Any]:
        return job_spaces.claim(
            region.services,
            job_spaces.ClaimRequest(job, agent, part, held, True, "ok", principal="ana"),
        )

    with pytest.raises(ClaimLost):
        finish("a", first["claimed"]["epoch"])
    assert finish("b", epoch)["left"] == 0
    assert job_spaces.close(region.services, job, principal="ana")["state"] == "closed"
    with pytest.raises(JobClosed):
        _leave(region, "Too late.", job=job)


def test_the_change_list_continues_from_its_cursor(region):
    left = _leave(region, "Credit notes use the same ledger rounding.")
    cursor: str | None = None
    heard: list[dict[str, Any]] = []

    def mine() -> list[str]:
        nonlocal cursor
        page = changes.list_changes(region.services, principal="ana", cursor=cursor, limit=3)
        cursor = page["next"]
        heard.extend(page["changes"])
        return [c["kind"] for c in heard if c.get("finding") == left["id"]]

    assert until(mine) == ["finding.proposed"]
    for _ in range(3):
        assert mine() == ["finding.proposed"], "a cursor never hands back a change twice"
    with pytest.raises(InvalidRequest):
        changes.list_changes(region.services, cursor="yesterday")


def test_every_route_answers(region, client):
    brief = client.post("/briefs", json={"task": TASK, "principal": "ben"})
    assert brief.status_code == 200 and brief.json()["sections"]
    left = client.post(
        "/artifacts/findings",
        json={
            "findings": [
                {
                    "text": "Refund totals follow the invoice rounding.",
                    "evidence": [{"source": "docs", "path": "billing.md", "quote": "half up"}],
                    "reason": "same function",
                }
            ],
            "agent": "coder",
        },
    ).json()["findings"][0]
    url = f"/artifacts/records/{left['id']}/review"
    body = {"action": "confirm", "version": left["version"]}
    assert client.post(url, json=body).json()["state"] == "shared"
    twice = client.post(url, json=body)
    assert twice.status_code == 409 and twice.json()["code"] == "FINDING_CHANGED"
    assert until(lambda: client.get("/changes", params={"kinds": "findings"}).json()["changes"])
    job = client.post("/agent-jobs", json={"task": TASK, "parts": ["a", "b"]}).json()
    claimed = client.post(f"/agent-jobs/{job['job']}/claim", json={"agent": "x"}).json()
    assert claimed["claimed"]["title"] == "a"
    assert job["job"] in client.get("/agent-jobs").text
    assert client.get(f"/agent-jobs/{job['job']}").json()["left"] == 2
    assert client.post(f"/agent-jobs/{job['job']}/close").json()["state"] == "closed"
    assert client.get("/agent-jobs/aj-none").status_code == 404


def test_a_brief_is_quick(region):
    took = []
    for number in range(20):
        started = time.perf_counter()
        _brief(region, f"{TASK} {number}")
        took.append(time.perf_counter() - started)
    print("brief p95 seconds", sorted(took)[18])
    assert sorted(took)[18] < 1.5


def test_a_change_lists_the_findings_on_its_files(region: Any, monkeypatch, capsys) -> None:
    from pheasant.mcp_server import brief_command

    note = _leave(region, "Invoice totals follow the ledger, rounded half up")
    findings.review(region.services, note["id"], "confirm", note["version"], principal="ana")
    found = briefs.build(region.services, briefs.BriefRequest("", paths=("src/docs/billing.md",)))
    assert note["id"] in str(found["sections"]) and "retry" not in found["text"]
    none = briefs.build(region.services, briefs.BriefRequest("", paths=("src/other.py",)))
    assert none["items"] == 0
    hook = briefs.for_hook(region.services, "SessionStart", briefs.BriefRequest(TASK))
    said = hook["hookSpecificOutput"]["additionalContext"]
    assert "half up" in said and "leave_findings" in said and len(said) < 10_000
    nothing = briefs.for_hook(region.services, "SubagentStart", briefs.BriefRequest("zyx qwv"))
    assert "Nothing relevant" in nothing["hookSpecificOutput"]["additionalContext"]
    monkeypatch.setattr(brief_command, "changed_files", lambda base: ["docs/billing.md"])

    monkeypatch.setattr(
        brief_command,
        "_local",
        lambda path, body: briefs.build(
            region.services, briefs.BriefRequest(**{**body, "paths": tuple(body["paths"])})
        ),
    )
    import argparse

    parser = argparse.ArgumentParser()
    brief_command.configure(parser)
    assert brief_command.run(parser.parse_args(["--diff", "--url", ""])) == 0
    assert "half up" in capsys.readouterr().out


def test_an_agent_cannot_confirm_through_mcp(region: Any) -> None:
    note = _leave(region, "The payroll export is not a finding an agent may share")
    with pytest.raises(InvalidRequest, match="a person confirms"):
        findings.review(region.services, note["id"], "confirm", note["version"], by_agent=True)
