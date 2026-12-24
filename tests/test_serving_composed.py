from __future__ import annotations

import json
import time
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.services import served, served_limits  # noqa: E402
from tests.test_serving import Two, two  # noqa: E402,F401
from tests.test_workspace_tenants import HEADER, KB, region  # noqa: E402,F401

CAPS = {"x-pheasant-capabilities": "composition_v1"}


def compose(two: Two, who: dict, name: str, origins: list[str]) -> str:  # noqa: F811
    body = {"id": name, "origins": origins, "expected": 0, "idempotency_key": f"key-{name}"}
    seen = two.call(who, "POST", "/scope-plans/union", json=body, headers=CAPS)
    two.call(
        who,
        "POST",
        f"/scope-plans/{seen['plan_id']}/apply",
        json={**seen["apply_body"], "preview_token": seen["token"]},
        headers=CAPS,
    )
    return name


def serve(two: Two, kb: str, name: str, **body: Any) -> dict[str, Any]:  # noqa: F811
    made = two.call(two.op, "POST", f"/knowledge-bases/{kb}/grants", json=body, headers=CAPS)
    accept = {"invitation": made["invitation"], "name": name}
    two.call(two.kim, "POST", "/knowledge-bases/grants/accept", json=accept)
    path = f"/knowledge-bases/{kb}/grants/{made['grant']}/confirm"
    return two.call(two.op, "POST", path, headers=CAPS)


def test_a_composition_is_served_whole_with_each_part_checked(two: Two) -> None:  # noqa: F811
    two.call(two.bob, "POST", "/knowledge-bases", json={"name": "borealis"})
    two.source("borealis", "notes", {"b.md": "# B\n\nThe quokka borealis annex.\n"})
    compose(two, two.op, "blend", ["atlas", "borealis"])
    chosen = ["atlas~handbook", "borealis~notes"]
    seen = two.call(
        two.op,
        "POST",
        "/knowledge-bases/blend/grants",
        json={"preview": True},
        headers=CAPS,
    )
    waiting = [s for s in seen["sources"] if s["source"] == "borealis~notes"][0]
    assert waiting["waiting"] and waiting["owner"] == "bob@example.com"
    held = serve(two, "blend", "partner", sources=chosen)
    first = two.ask()
    text = json.dumps(first)
    assert "nine euros" in text and "borealis" not in text and "payroll" not in text
    assert "borealis" not in json.dumps(first["origins"])
    asked = two.call(two.bob, "GET", "/knowledge-bases/grants/requests")["to_decide"]
    assert [a["source"] for a in asked] == ["borealis~notes"]
    decide = {"grant": held["grant"], "source": "borealis~notes", "agree": True}
    two.call(two.bob, "POST", "/knowledge-bases/grants/requests", json=decide)
    served_limits_wait(two)
    joined = json.dumps(two.ask()["results"])
    assert "annex" in joined and "atlas~" not in joined and "borealis~" not in joined
    two.call(two.bob, "POST", "/knowledge-bases/grants/requests", json={**decide, "agree": False})
    served_limits_wait(two)
    assert "annex" not in json.dumps(two.ask())
    impact = two.call(two.op, "GET", "/knowledge-bases/atlas/removal-impact")
    assert impact["has_dependents"] and impact["served_to"] == 1


def served_limits_wait(two: Two) -> None:  # noqa: F811
    from pheasant.services import kb_scope, served_gate

    for name in ("_REACH", "_CACHE", "_reach_cache"):
        held = getattr(served_gate, name, None)
        if hasattr(held, "clear"):
            held.clear()
    kb_scope.invalidate()


def test_two_compositions_draw_on_one_limit(  # noqa: F811
    two: Two,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(served_limits, "FLOOR", 1)
    two.call(two.op, "POST", "/knowledge-bases", json={"name": "cobalt"})
    two.source("cobalt", "misc", {"c.md": "# C\n\nUnrelated cobalt text.\n"})
    compose(two, two.op, "one", ["atlas", "cobalt"])
    compose(two, two.op, "two", ["atlas", "cobalt"])
    serve(two, "one", "partner", sources=["atlas~handbook"])
    serve(two, "two", "second", sources=["atlas~handbook"])
    assert len(two.ask()["results"]) == 1
    again = two.client.post(
        "/search", headers=two.kim, json={"query": "quokka", "knowledge_base": "second"}
    )
    held = again.json().get("results", [])
    assert again.status_code == 429 or len(held) <= 1
    rows = two.state.rows("SELECT DISTINCT passage FROM served_releases")
    assert len(rows) == 1


def test_a_served_knowledge_base_is_a_part_and_goes_no_further(two: Two) -> None:  # noqa: F811
    two.serve()
    compose(two, two.kim, "mix", [KB, "partner"])
    body = {"query": "quokka zeppelin", "knowledge_base": "mix"}
    found = two.call(two.kim, "POST", "/search", json=body, headers=CAPS)
    assert {o["knowledge_base"] for o in found["origins"]} == {"mix", "partner"}
    text = json.dumps(found["results"])
    assert "zeppelin" in text and "quokka" in text
    bound = {**CAPS, HEADER: "mix"}
    answer = two.call(
        two.kim, "POST", "/assistant/chat", json={"question": "quokka zeppelin"}, headers=bound
    )
    assert any(c.get("origin") == "served" for c in answer["citations"])
    preview = two.call(
        two.kim, "POST", "/knowledge-bases/mix/packs", json={"preview": True}, headers=CAPS
    )
    assert "SERVED_NOT_KEEPABLE" in {e["code"] for e in preview["left_out"]}
    onward = two.call(
        two.kim, "POST", "/knowledge-bases/mix/grants", json={"preview": True}, headers=CAPS
    )
    assert all(not s["source"].startswith(("partner", "atlas")) for s in onward["sources"])
    docs = two.client.get("/documents", headers={**two.kim, **bound})
    assert "quokka" not in docs.text and "rates.md" not in docs.text


def test_a_thousand_questions_reach_no_live_source_connector_or_secret(  # noqa: F811
    two: Two,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pheasant.connections import resolve, vault
    from pheasant.federation import client as federation
    from pheasant.services import live_sources

    two.serve()
    touched: list[str] = []

    def trap(name: str) -> Any:
        return lambda *a, **k: touched.append(name) or (_ for _ in ()).throw(RuntimeError(name))

    for module in (resolve, vault, federation):
        for name in dir(module):
            held = getattr(module, name)
            local = getattr(held, "__module__", None) == module.__name__
            if callable(held) and local and not isinstance(held, type) and name[0] != "_":
                monkeypatch.setattr(module, name, trap(f"{module.__name__}.{name}"))
    monkeypatch.setattr(live_sources, "plan", trap("live.plan"))
    monkeypatch.setattr(served_limits, "count_question", lambda *a, **k: None)
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services.retrieval import SearchRequest

    context = two.tools.services
    row = two.state.rows("SELECT workspace_id FROM served_links")[0]
    from pheasant.persistence import workspace_scope

    token = bind_identity(
        Identity(
            principal="kim@contoso.com",
            method="entra_token",
            roles=("Reader",),
            tenant_id="99999999-8888-7777-6666-555555555555",
        )
    )
    words = (
        "@wiki quokka",
        "quokka live: only",
        "@web quokka",
        "quokka tariff",
        "@pheasant sources",
    )
    answered = 0
    took: list[float] = []
    try:
        with workspace_scope.bind(str(row["workspace_id"]), None):
            for number in range(1000):
                live = ("only", "include", None)[number % 3]
                ask = SearchRequest(
                    query=f"{words[number % 5]} {number}", knowledge_base="partner", live=live
                )
                started = time.perf_counter()
                found = served.search(context, ask, None)
                took.append((time.perf_counter() - started) * 1000)
                answered += bool(found["results"])
    finally:
        reset_identity(token)
    took.sort()
    print(f"TIMING p50={took[500]:.1f}ms p95={took[950]:.1f}ms")
    assert touched == [] and answered >= 800
