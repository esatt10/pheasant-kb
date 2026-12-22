# ruff: noqa: F811
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from tests.test_private_visibility import region  # noqa: E402, F401

GITHUB_TOKEN = "gh" + "p_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5"
DANA = "dana@example.com"


def _post(client, headers: dict, events: list[dict], **extra: Any) -> dict:
    answer = client.post("/trail/agent-events", json={"events": events, **extra}, headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _search(key: str, query: str, **extra: Any) -> dict:
    return {
        "kind": "search",
        "idempotency_key": key,
        "tool": "WebSearch",
        "query": query,
        "results": [
            {"url": "https://docs.example/gateway", "title": "Gateway"},
            {"url": "https://docs.example/rotation", "title": "Rotation"},
        ],
        "agent": "claude-code",
        "session": "s1",
        "repo": "/work/api",
        **extra,
    }


@contextlib.contextmanager
def _as(principal: str) -> Iterator[None]:
    from pheasant.persistence import workspace_scope
    from pheasant.security.identity import Identity, bind_identity, reset_identity

    token = bind_identity(
        Identity(principal=principal, method="entra_token", roles=("Contributor",))
    )
    try:
        with workspace_scope.as_principal(principal):
            yield
    finally:
        reset_identity(token)


def test_events_are_logged_once_masked_filtered_and_deleted(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    batch = [
        _search("k1", f"rotate {GITHUB_TOKEN} gateway credentials"),
        _search("k2", "gateway credentials rotation", session="s2", agent="codex"),
        {
            "kind": "fetch",
            "idempotency_key": "k3",
            "tool": "WebFetch",
            "url": "https://docs.example/gateway",
            "session": "s1",
            "agent": "claude-code",
        },
    ]
    first = _post(client, dana, batch)
    assert first["logged"] == 3 and first["masked"] == ["github_token"]
    replay = _post(client, dana, batch)
    assert replay["logged"] == 0 and all(s["duplicate"] for s in replay["stored"])
    listed = client.get("/agent-searches", headers=dana).json()
    assert listed["count"] == 3
    stored = {s["event_id"]: s for s in listed["searches"]}
    masked = next(s for s in stored.values() if s["query"] and "rotate" in s["query"])
    assert GITHUB_TOKEN not in json.dumps(listed) and "[masked:github_token]" in masked["query"]
    from pheasant.persistence import workspace_scope

    with workspace_scope.system():
        raw = region["state"].rows("SELECT query_text FROM trail_events WHERE kind='agent_search'")
    assert len(raw) == 2 and all(GITHUB_TOKEN not in str(r["query_text"]) for r in raw)

    def count(**params: Any) -> int:
        answer = client.get("/agent-searches", params=params, headers=dana)
        assert answer.status_code == 200, answer.text
        return answer.json()["count"]

    assert count(session="s1") == 2
    assert count(agent="codex") == 1
    assert count(repo="/work/api") == 2
    assert count(tool="WebFetch") == 1
    assert count(kind="search") == 2
    assert count(query="rotation") == 1
    assert count(date=time.strftime("%Y-%m-%d", time.gmtime())) == 3
    assert count(date="2001-01-01") == 0
    kb = listed["searches"][0]["knowledge_base"]
    assert count(knowledge_base=kb) == 3
    assert client.get("/trail", headers=dana).json()["count"] == 0

    assert client.delete("/agent-searches", headers=dana).status_code == 422
    gone = client.delete("/agent-searches", params={"agent": "codex"}, headers=dana).json()
    assert gone["deleted"] == 1 and count() == 2
    assert (
        client.delete("/agent-searches", params={"all": True}, headers=dana).json()["deleted"] == 2
    )
    assert count() == 0


def test_hook_payloads_prompts_and_repo_settings(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    hook = {
        "session_id": "sess-9",
        "cwd": "/work/web",
        "hook_event_name": "PostToolUse",
        "tool_name": "WebSearch",
        "tool_use_id": "toolu_1",
        "tool_input": {"query": "pg_textsearch bm25 ranking"},
        "tool_response": "Links: https://github.example/pg_textsearch and https://blog.example/bm25.",
    }
    made = _post(client, dana, [{"hook": hook, "agent": "claude-code"}])
    view = made["stored"][0]
    assert view["kind"] == "search" and view["query"] == "pg_textsearch bm25 ranking"
    assert [r["url"] for r in view["results"]] == [
        "https://github.example/pg_textsearch",
        "https://blog.example/bm25",
    ]
    assert view["session"] == "sess-9" and view["repo"] == "/work/web"
    again = _post(client, dana, [{"kind": "auto", "idempotency_key": "toolu_1", "query": "x"}])
    assert again["stored"][0]["duplicate"] is True

    prompt = {"session_id": "sess-9", "hook_event_name": "UserPromptSubmit", "prompt": "find it"}
    quiet = _post(client, dana, [{"hook": prompt}])["stored"][0]
    assert quiet["kind"] == "session" and quiet["prompt"] is None
    other = {**prompt, "prompt": "find the other"}
    kept = _post(client, dana, [{"hook": other, "log_prompts": True}])["stored"][0]
    assert kept["prompt"] == "find the other"

    skipped = _post(client, dana, [{"hook": hook, "skip": True}])
    assert skipped["stored"][0]["skipped"] is True
    assert (
        client.get(
            "/agent-searches", params={"session": "sess-9", "kind": "search"}, headers=dana
        ).json()["count"]
        == 0
    )


def test_prior_searches_find_exact_and_similar_with_kept(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    _post(
        client,
        dana,
        [
            _search("a", "Gateway credentials rotation", kept=["https://docs.example/gateway"]),
            _search("b", "how often are gateway credentials rotated"),
            _search("c", "banana bread recipe", results=[]),
            _search("old", "gateway credentials rotation", at=time.time() - 30 * 86400),
        ],
    )
    with _as(DANA):
        from pheasant_capture import agent_log

        found = agent_log.prior_searches(region["tools"].services, "gateway credentials rotation")
    matches = found["searches"]
    assert matches[0]["match"] == "exact" and matches[0]["query"] == "Gateway credentials rotation"
    assert "banana bread recipe" not in {m["query"] for m in matches}
    assert all(
        m["at"] >= time.strftime("%Y-%m-%d", time.gmtime(time.time() - 8 * 86400)) for m in matches
    )
    assert "https://docs.example/gateway" in found["kept"]
    assert {r["url"] for r in found["results"]} >= {"https://docs.example/rotation"}
    with _as(DANA):
        month = agent_log.prior_searches(region["tools"].services, "gateway credentials", days=60)
    assert "Gateway credentials rotation" in {m["query"] for m in month["searches"]}
    assert month["count"] == found["count"] + 1


def test_another_person_and_an_admin_read_nothing(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    _post(client, dana, [_search("p1", "private research question")])
    for who in ("eve", "op"):
        assert client.get("/agent-searches", headers=region[who]).json()["count"] == 0
        assert (
            client.delete("/agent-searches", params={"all": True}, headers=region[who]).json()[
                "deleted"
            ]
            == 0
        )
    assert client.get("/agent-searches", headers=region["token"]).status_code == 401
    with _as("eve@example.com"):
        from pheasant_capture import agent_log

        assert agent_log.prior_searches(region["tools"].services, "private research")["count"] == 0
    assert client.get("/agent-searches", headers=dana).json()["count"] == 1


def test_mcp_tools_log_and_read_the_callers_own(region: dict[str, Any]) -> None:
    from pheasant_capture.permissions import AGENT_TOOLS, MCP

    from pheasant.mcp_server import server
    from pheasant.persistence import workspace_scope

    for name in ("log_agent_search", "prior_searches", "agent_searches"):
        assert name in AGENT_TOOLS and MCP[name] == "knowledge.use"
    with workspace_scope.pool(), workspace_scope.system():
        mcp = server.create_mcp_server(region["tools"].config)
    with _as(DANA):
        logged = str(
            asyncio.run(
                mcp.call_tool(
                    "log_agent_search",
                    {
                        "tool": "web_search",
                        "query": "kafka retention defaults",
                        "results": ["https://kafka.example/retention"],
                        "agent": "cowork",
                        "session": "c1",
                        "idempotency_key": "m1",
                    },
                )
            )
        )
        assert "kafka retention defaults" in logged
        prior = str(asyncio.run(mcp.call_tool("prior_searches", {"query": "kafka retention"})))
        assert "https://kafka.example/retention" in prior
        listed = str(asyncio.run(mcp.call_tool("agent_searches", {"agent": "cowork"})))
        assert "kafka retention defaults" in listed
    with _as("eve@example.com"):
        empty = str(asyncio.run(mcp.call_tool("agent_searches", {})))
        assert "kafka" not in empty
    http = region["client"].get("/agent-searches", headers=region["dana"]).json()
    assert http["searches"][0]["agent"] == "cowork"


def test_gtm_research_reports_its_searches_under_its_run(region: dict[str, Any]) -> None:
    pytest.importorskip("pheasant_gtm")
    from pheasant_capture import agent_log
    from pheasant_gtm import workflow

    class Searcher:
        def search(self, query: str, since: Any = None, until: Any = None) -> list[str]:
            return ["https://acme.example/news", "https://press.example/acme"]

    from pheasant_gtm.catalog import Request

    run = workflow.initialize(Request(website="https://acme.example/", search=False))
    run["website"] = "https://acme.example/"
    run["run_id"] = "run-7"
    query = {"query": "Acme Corp news", "kind": "news", "attempts": 0}
    workflow._search(run, query, Searcher())
    workflow._after_read(run, "https://acme.example/about", None)
    events = agent_log.gtm_events(run)
    assert {e["kind"] for e in events} == {"search", "fetch"}
    assert all(e["run"] == "run-7" and e["agent"] == "gtm" for e in events)
    with _as(DANA):
        agent_log.record(region["tools"].services, events)
        again = agent_log.record(region["tools"].services, events)
        assert again["logged"] == 0
        listed = agent_log.list_searches(region["tools"].services, run="run-7")
    searches = [s for s in listed["searches"] if s["kind"] == "search"]
    assert searches[0]["query"] == "Acme Corp news" and searches[0]["tool"].startswith("gtm.")
    assert {r["url"] for r in searches[0]["results"]} == {
        "https://acme.example/news",
        "https://press.example/acme",
    }
    assert listed["count"] == 2


def test_prior_searches_p95_at_100000_rows(region: dict[str, Any]) -> None:
    from pheasant_capture import agent_log

    from pheasant.persistence import workspace_scope

    words = [
        "gateway",
        "credentials",
        "rotation",
        "kafka",
        "retention",
        "postgres",
        "index",
        "vector",
        "bm25",
        "ranking",
        "terraform",
        "azure",
        "container",
        "deploy",
        "oauth",
        "token",
        "refresh",
        "cache",
        "latency",
        "budget",
    ]
    vocabulary = "ARRAY[" + ",".join(f"'{w}'" for w in words) + "]"
    now = time.time()
    rows = int(os.environ.get("PHEASANT_AGENT_LOG_ROWS", "100000"))
    for low in range(1, rows + 1, 10000):
        high = min(rows, low + 9999)
        with workspace_scope.system():
            region["state"].execute(
                "INSERT INTO trail_events(event_id, kb_id, principal, private_owner, origin,"
                " client_key, url, url_norm, host, session_id, at, last_read_at, decision, kind,"
                " tool, agent, query_text, query_norm, results_json)"
                " SELECT 'bench' || g, 'bench', ?, ?, 'agent_log', 'bench' || g, '', '', '',"
                " 's' || (g % 500), ? - (g % (30 * 86400)), ? - (g % (30 * 86400)), 'logged',"
                " 'agent_search', 'WebSearch', 'claude-code', w, w,"
                ' \'{"results":[{"url":"https://r.example/\' || g || \'"}],"kept":[]}\''
                f" FROM (SELECT g, ({vocabulary})[1 + g % 20] || ' ' || ({vocabulary})[1 + (g / 20)"
                " % 20] || ' topic' || (g % 997) AS w FROM generate_series(?::int, ?::int) g) s",
                (DANA, DANA, now, now, low, high),
            )
    queries = [f"{words[n % 20]} {words[(n * 7) % 20]} topic{n * 13 % 997}" for n in range(60)]
    timings = []
    with _as(DANA):
        services = region["tools"].services
        agent_log.prior_searches(services, "warm the index")
        for query in queries:
            started = time.perf_counter()
            found = agent_log.prior_searches(services, query)
            timings.append((time.perf_counter() - started) * 1000.0)
            assert found["count"] >= 1
    timings.sort()
    print("prior_searches ms", [round(t, 1) for t in timings])
    p95 = timings[int(len(timings) * 0.95) - 1]
    assert p95 <= 200.0, timings
