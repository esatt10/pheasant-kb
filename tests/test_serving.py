from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import workspace_scope  # noqa: E402
from pheasant.services import kb_scope, served, served_gate, served_limits  # noqa: E402
from pheasant.services.served_projection import FIELDS  # noqa: E402
from tests.test_workspace_tenants import HEADER, KB, ORG, _write, region  # noqa: E402,F401

ATLAS = {
    "rates.md": "# Rates\n\nThe quokka tariff is nine euros a day. Key AKIAQ7RT2BNWX4KD9PLM.\n",
    "policy.md": "# Policy\n\nThe quokka policy needs two approvals. ![x](http://e.example/x.png)\n",
}
HIDDEN = {"salaries.md": "# Salaries\n\nThe quokka payroll canary-hidden is confidential.\n"}


class Two:
    def __init__(self, held: dict[str, Any], root: Path) -> None:
        self.client, self.tools = held["client"], held["tools"]
        self.op, self.kim, self.bob = held["op"], held["kim"], held["bob"]
        self.state = self.client.app.state.state
        self.root = root

    def call(self, who: dict, method: str, path: str, status: int = 200, **kw: Any) -> Any:
        found = self.client.request(method, path, headers={**who, **kw.pop("headers", {})}, **kw)
        assert found.status_code == status, found.text
        return found.json()

    def source(self, kb: str, name: str, files: dict[str, str]) -> str:
        _write(self.root / "ws" / kb / name, files)
        with workspace_scope.pool():
            self.tools.register_source(
                kb,
                name,
                "markdown_folder",
                path=str(self.root / "ws" / kb / name),
                include=["**/*.md"],
            )
        self.tools.engine.sync_source(f"{kb}~{name}", "full")
        kb_scope.invalidate()
        return f"{kb}~{name}"

    def invite(self, **body: Any) -> dict[str, Any]:
        body = {"sources": ["atlas~handbook"], **body}
        return self.call(self.op, "POST", "/knowledge-bases/atlas/grants", json=body)

    def serve(self, **body: Any) -> str:
        made = self.invite(**body)
        accepted = self.call(
            self.kim,
            "POST",
            "/knowledge-bases/grants/accept",
            json={"invitation": made["invitation"], "name": "partner"},
        )
        assert accepted["served"]["status"] == "waiting"
        path = f"/knowledge-bases/atlas/grants/{made['grant']}/confirm"
        assert self.call(self.op, "POST", path)["status"] == "active"
        return made["grant"]

    def ask(self, query: str = "quokka", status: int = 200, **body: Any) -> dict[str, Any]:
        body = {"query": query, "knowledge_base": "partner", **body}
        return self.call(self.kim, "POST", "/search", status, json=body)


@pytest.fixture
def two(region: dict[str, Any], tmp_path: Path) -> Iterator[Two]:  # noqa: F811
    held = Two(region, tmp_path)
    for email, organization in (("kim@contoso.com", ORG), ("bob@example.com", None)):
        body = {"email": email, "role": "Admin"}
        if organization:
            body["organization"] = organization
        held.call(held.op, "POST", "/access/grants", json=body)
    held.call(held.op, "POST", "/knowledge-bases", json={"name": "atlas"})
    held.source("atlas", "handbook", ATLAS)
    held.source("atlas", "payroll", HIDDEN)
    with served._LOCK:
        served._FAILED.clear()
    yield held


def test_an_invitation_opens_nothing_until_a_person_confirms_the_company(two: Two) -> None:
    made = two.invite()
    token = made["invitation"]
    assert made["status"] == "invited" and token not in json.dumps(
        two.call(two.op, "GET", "/knowledge-bases/atlas/grants")
    )
    seen = two.call(two.kim, "POST", "/knowledge-bases/grants/inspect", json={"invitation": token})
    assert seen["name"] == "atlas" and "handbook" not in json.dumps(seen)
    body = {"invitation": token, "name": "partner"}
    two.call(two.bob, "POST", "/knowledge-bases/grants/accept", 422, json=body)
    two.call(two.kim, "POST", "/knowledge-bases/grants/accept", json=body)
    assert two.ask(status=409)["code"] == "GRANT_WAITING"
    again = two.call(two.kim, "POST", "/knowledge-bases/grants/accept", 410, json=body)
    assert again["code"] == "INVITATION_CLOSED"
    listed = two.call(two.op, "GET", "/knowledge-bases/atlas/grants")["grants"][0]
    assert listed["who"]["name"] == "Contoso" and listed["who"]["tenant"] == ORG
    path = f"/knowledge-bases/atlas/grants/{made['grant']}/confirm"
    shared = {"Authorization": "Bearer shared-admin"}
    assert two.call(shared, "POST", path, 403)["code"] == "PERSON_REQUIRED"
    assert two.call(two.op, "POST", path)["status"] == "active"
    assert two.ask()["results"]


def test_a_passage_carries_the_allowed_fields_and_nothing_else(two: Two) -> None:
    two.serve()
    found = two.ask()
    text = json.dumps(found)
    assert {h["title"] for h in found["results"]} == {"rates", "policy"}
    for leak in ("AKIA", "atlas~", "rates.md", "payroll", "canary-hidden", "e.example", "ws/"):
        assert leak not in text, leak
    crossed = []
    real = served_gate.cross
    served.served_gate.cross = lambda c, call: crossed.append(real(c, call)) or crossed[-1]
    try:
        two.ask()
    finally:
        served.served_gate.cross = real
    for passage in crossed[0]["passages"]:
        assert set(passage) == set(FIELDS) and len(passage["text"]) <= 500
        assert passage["trust"] == "external" and passage["link"] is None
    assert found["origins"] == [
        {
            "knowledge_base": "partner",
            "origin": "served",
            "by": found["results"][0]["served_by"],
            "answered": True,
            "passages": 2,
        }
    ]


def test_four_operations_open_and_everything_else_is_refused(two: Two) -> None:
    two.serve()
    bound = {HEADER: "partner"}
    cite = two.ask()["results"][0]["cite"]
    assert two.call(two.kim, "GET", "/knowledge-bases/partner")["served"]["status"] == "active"
    opened = two.call(two.kim, "GET", "/documents/content", params={"path": cite}, headers=bound)
    assert opened["passage"]["cite"] == cite and opened["origin"] == "served"
    answer = two.call(
        two.kim,
        "POST",
        "/assistant/chat",
        json={"question": "what is the quokka tariff"},
        headers=bound,
    )
    assert answer["citations"][0]["origin"] == "served" and "nine euros" in json.dumps(answer)
    for method, path in (
        ("GET", "/sources"),
        ("GET", "/documents"),
        ("GET", "/documents/tree"),
        ("GET", "/graph/overview"),
        ("GET", "/taxonomy"),
        ("GET", "/entities"),
        ("GET", "/knowledge-base/overview"),
        ("GET", "/sources/atlas~handbook/export"),
        ("POST", "/sources"),
        ("POST", "/artifacts/records"),
        ("DELETE", "/sources/atlas~handbook"),
    ):
        got = two.client.request(method, path, headers={**two.kim, **bound}, json={})
        assert got.status_code in (403, 404), (path, got.status_code, got.text)
    two.call(two.kim, "POST", "/knowledge-bases/partner/packs", 403, json={"preview": True})
    two.call(two.kim, "POST", "/knowledge-bases/partner/grants", 403, json={"preview": True})
    two.call(two.bob, "GET", "/knowledge-bases/partner", 404)
    two.call(two.bob, "POST", "/search", 404, json={"query": "q", "knowledge_base": "partner"})
    assert KB and "partner" not in json.dumps(two.call(two.bob, "GET", "/knowledge-bases"))


def test_ending_a_grant_stops_the_next_question(two: Two) -> None:
    grant = two.serve()
    cite = two.ask()["results"][0]["cite"]
    two.call(two.op, "DELETE", f"/knowledge-bases/atlas/grants/{grant}")
    assert two.ask(status=403)["code"] == "GRANT_ENDED"
    gone = two.call(
        two.kim,
        "GET",
        "/documents/content",
        403,
        params={"path": cite},
        headers={HEADER: "partner"},
    )
    assert gone["code"] == "GRANT_ENDED"
    held = two.call(two.kim, "GET", "/knowledge-bases/partner")
    assert held["served"]["status"] == "ended" and held["served"]["next"]["who"]


def test_a_new_source_is_not_served_until_it_is_added(two: Two) -> None:
    grant = two.serve()
    two.source("atlas", "extra", {"new.md": "# New\n\nThe wombat clause.\n"})
    assert two.ask("wombat clause")["results"] == [] or "wombat" not in json.dumps(
        two.ask("wombat clause")
    )
    body = {"sources": ["atlas~handbook", "atlas~extra"]}
    path = f"/knowledge-bases/atlas/grants/{grant}"
    shared = {"Authorization": "Bearer shared-admin"}
    assert two.call(shared, "PATCH", path, 403, json=body)["code"] == "PERSON_REQUIRED"
    two.call(two.op, "PATCH", path, json=body)
    assert "wombat" in json.dumps(two.ask("wombat clause"))


def test_the_limits_hold_and_say_when_they_reset(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    grant = two.serve(per_minute=2)
    monkeypatch.setattr(served_limits, "FLOOR", 1)
    two.ask(max_results=1)
    known = two.ask(max_results=8)
    assert len(known["results"]) == 1
    refused = two.ask(status=429)
    assert refused["code"] == "SERVED_LIMIT" and "resets at" in refused["detail"]
    held = two.call(two.op, "GET", "/knowledge-bases/atlas/grants")["grants"][0]
    assert held["parts"][0]["near"] and held["parts"][0]["passages"] == 1
    told = two.state.rows("SELECT 1 FROM audit_events WHERE action='grant.limit_near'")
    assert len(told) == 1 and grant


def test_both_sides_record_one_crossing_without_the_words(two: Two) -> None:
    two.serve()
    two.ask("quokka tariff")
    rows = [
        dict(r) for r in two.state.rows("SELECT * FROM served_crossings WHERE operation='search'")
    ]
    assert {r["side"] for r in rows} == {"asking", "serving"}
    assert len({r["crossing_id"] for r in rows}) == 1
    by = {r["side"]: r for r in rows}
    assert by["serving"]["who"].startswith("pairwise:")
    assert "kim@contoso.com" in by["asking"]["who"]
    assert all(r["question"] is None and r["question_hash"] for r in rows)
    assert by["serving"]["workspace_id"] != by["asking"]["workspace_id"] == "contoso"


def test_a_colleague_asks_under_their_own_name(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    made = two.invite(person="bob@example.com")
    assert made["status"] == "active" and "invitation" not in made
    names = [k["id"] for k in two.call(two.bob, "GET", "/knowledge-bases")["knowledge_bases"]]
    link = next(n for n in names if n.startswith("atlas-"))
    found = two.call(two.bob, "POST", "/search", json={"query": "quokka", "knowledge_base": link})
    assert found["results"]
    who = two.state.rows("SELECT who FROM served_crossings WHERE side='serving'")
    assert {r["who"] for r in who} == {"bob@example.com"}
    two.call(two.kim, "POST", "/search", 404, json={"query": "quokka", "knowledge_base": link})


def test_a_workspace_search_asks_only_when_switched_on(two: Two) -> None:
    two.serve()
    body = {"query": "quokka zeppelin", "knowledge_bases": ["*"]}
    assert "origins" not in two.call(two.kim, "POST", "/search", json=body)
    two.call(
        two.kim, "PATCH", "/knowledge-bases/partner/served", json={"in_workspace_search": True}
    )
    found = two.call(two.kim, "POST", "/search", json=body)
    assert {o["knowledge_base"] for o in found["origins"]} == {KB, "partner"}
    assert {h["knowledge_base"] for h in found["results"]} == {KB, "partner"}
    answer = two.call(
        two.kim,
        "POST",
        "/assistant/chat",
        json={"question": "quokka zeppelin", "knowledge_bases": [KB, "partner"]},
    )
    assert {o["knowledge_base"] for o in answer["origins"]} == {KB, "partner"}


def test_an_unreachable_part_never_fails_the_whole_answer(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    two.serve()
    calls = []

    def broken(context: Any, call: Any) -> Any:
        calls.append(call)
        raise RuntimeError("down")

    monkeypatch.setattr(served.served_gate, "cross", broken)
    body = {"query": "zeppelin", "knowledge_bases": [KB, "partner"]}
    for _ in range(5):
        found = two.call(two.kim, "POST", "/search", json=body)
        assert found["results"] and found["origins"][-1]["code"] == "SERVED_UNREACHABLE"
    assert len(calls) == served.FAILURES


def test_only_words_of_the_question_leave_with_secrets_removed(two: Two) -> None:
    two.serve()
    sent = []
    real = served.served_gate.cross
    served.served_gate.cross = lambda c, call: sent.append(call.question) or real(c, call)
    try:
        two.call(
            two.kim,
            "POST",
            "/assistant/chat",
            json={
                "question": "does AKIAQ7RT2BNWX4KD9PLM open the quokka tariff",
                "knowledge_bases": [KB, "partner"],
            },
        )
    finally:
        served.served_gate.cross = real
    assert sent == ["does open the quokka tariff"]


def test_a_served_answer_cannot_be_saved_or_asked_about_the_past(two: Two) -> None:
    two.serve()
    ask = {"question": "quokka tariff", "save": True}
    refused = two.call(
        two.kim, "POST", "/assistant/chat", 403, json=ask, headers={HEADER: "partner"}
    )
    assert refused["code"] == "SERVED_NOT_KEEPABLE"
    past = two.ask(status=422, as_of="2026-01-01")
    assert past["code"] == "INVALID_REQUEST"


def test_a_company_finds_its_own_knowledge_base_by_name(two: Two) -> None:
    listed = [k["id"] for k in two.call(two.kim, "GET", "/knowledge-bases")["knowledge_bases"]]
    assert KB in listed
    found = two.call(
        two.kim, "POST", "/search", json={"query": "zeppelin", "knowledge_bases": [KB]}
    )
    assert found["results"]


def test_the_serving_path_imports_no_vault_connector_or_live_source() -> None:
    import ast

    from pheasant.services import served_limits as limits
    from pheasant.services import served_projection as projection

    banned = ("pheasant.connections", "pheasant.connectors", "pheasant.federation")
    named = ("live_sources", "agentic_web", "web_research", "connections")
    for module in (served_gate, limits, projection):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not str(node.module).startswith(banned), node.module
                assert not {a.name for a in node.names} & set(named), module.__name__
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith(banned) for a in node.names)
