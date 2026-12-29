from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.persistence import fluid as locks
from pheasant.persistence import graph_subset, workspace_scope
from pheasant.persistence.graph_rows import GraphRowStore
from pheasant.services import fluid_entities
from tests.test_composed_kb_reads import Region, region  # noqa: F401


def _launch(region: Region, who: str = "shared") -> tuple[Any, dict[str, str]]:  # noqa: F811
    assert region.compose(who, "launch").status_code == 200
    return region.as_(who), region.headers(who, "launch")


def test_the_pages_around_an_answer_read_in_a_built_knowledge_base(
    region: Region,  # noqa: F811
) -> None:
    client, headers = _launch(region)
    for path in (
        "/watches",
        "/documents/archived",
        "/assistant/status",
        "/live-sources",
        "/activity",
        "/artifacts",
        "/ingest/monitor",
    ):
        answer = client.get(path, headers=headers)
        assert answer.status_code == 200, (path, answer.text)
    overview = client.get("/overview", headers=headers).json()
    assert overview["knowledge_base"] == "launch" and overview["kind"] == "composed"
    assert overview["has_content"] and overview["indexed_artifacts"] == 4
    assert {s["name"] for s in overview["sources"]} == {"engineering~docs", "delivery~plans"}


def test_a_report_saved_from_a_built_knowledge_base_is_kept_and_listed(
    region: Region,  # noqa: F811
) -> None:
    client, headers = _launch(region)
    saved = client.post(
        "/artifacts", headers=headers, json={"markdown": "# Plan\n\nCut over Friday."}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["knowledge_base"] == "launch"
    assert saved.json()["source"] == "launch~artifacts"
    listed = client.get("/artifacts", headers=headers).json()["artifacts"]
    assert [row["id"] for row in listed] == [saved.json()["id"]]
    held = client.get("/documents", headers=headers).json()["documents"]
    assert {row["path"] for row in held if row["path"].startswith("notes/")} == {
        "notes/delivery-1.md",
        "notes/delivery-2.md",
        "notes/engineering-1.md",
        "notes/engineering-2.md",
    }
    joined = {row["source"] for row in held if not row["path"].startswith("notes/")}
    assert joined <= {"launch~artifacts"}


def test_a_diagram_is_drawn_from_inside_the_selection_only(
    region: Region,  # noqa: F811
) -> None:
    client, headers = _launch(region)
    drawn = client.post(
        "/assistant/visual",
        headers=headers,
        json={"request": "draw the plan", "node_ids": ["chunk-delivery-1", "engineering-2"]},
    )
    assert drawn.status_code == 200, drawn.text
    assert {c["relative_path"] for c in drawn.json()["citations"]} == {
        "notes/delivery-1.md",
        "notes/engineering-2.md",
    }
    outside = client.post(
        "/assistant/visual",
        headers=headers,
        json={"request": "draw it", "node_ids": ["archive-1"]},
    )
    assert outside.status_code == 404, outside.text
    found = client.post(
        "/assistant/visual", headers=headers, json={"request": "deliveryplan1 diagram"}
    )
    assert found.status_code == 200, found.text
    assert {c["relative_path"] for c in found.json()["citations"]} <= {
        "notes/delivery-1.md",
        "notes/delivery-2.md",
        "notes/engineering-1.md",
        "notes/engineering-2.md",
    }


def test_the_origins_sources_stay_read_only_and_watching_says_what_to_do(
    region: Region,  # noqa: F811
) -> None:
    client, headers = _launch(region)
    refused = client.delete("/sources/engineering~docs", headers=headers)
    assert refused.json()["code"] == "READ_ONLY_COMPOSITION"
    watched = client.post("/watches", headers=headers, json={"question": "what changed?"})
    assert watched.status_code == 422 and "Open the one" in watched.text


def test_the_graph_page_asks_the_store_only_for_the_selection(
    region: Region,  # noqa: F811
) -> None:
    kb = region.app.state.config.knowledge_base_id
    nodes = [
        (doc, {"id": doc, "type": "file", "label": doc, "source_id": source, "artifact_id": doc})
        for doc, source in (
            ("delivery-1", "delivery~plans"),
            ("delivery-2", "delivery~plans"),
            ("archive-1", "archive~old"),
        )
    ]
    nodes.append(
        ("h1", {"id": "h1", "type": "heading", "source_id": "delivery~plans", "artifact_id": "x"})
    )
    links = [
        ("delivery-1", "delivery-2", 0, {"type": "references", "source_id": "delivery~plans"}),
        ("delivery-1", "archive-1", 0, {"type": "references", "source_id": "delivery~plans"}),
    ]
    GraphRowStore(region.state).apply_delta(kb, node_upserts=nodes, edge_upserts=links)
    found = graph_subset.node_link(
        region.state,
        kb,
        node_limit=10,
        link_limit=10,
        artifact_ids=["delivery-1", "delivery-2"],
        source_ids=["delivery~plans"],
    )
    assert [n["id"] for n in found["nodes"]] == ["delivery-1", "delivery-2"]
    assert [(e["source"], e["target"], e["type"]) for e in found["links"]] == [
        ("delivery-1", "delivery-2", "references")
    ]
    assert found["matched_nodes"] == 2 and not found["truncated"]
    folders = [
        (name, {"id": name, "type": kind, "label": name, "source_id": source})
        for name, kind, source in (
            ("source:plans", "source", "delivery~plans"),
            ("dir:notes", "directory", "delivery~plans"),
            ("dir:other", "directory", "archive~old"),
        )
    ]
    holds = [
        ("source:plans", "dir:notes", 0, {"type": "contains"}),
        ("dir:notes", "delivery-2", 0, {"type": "contains"}),
        ("source:plans", "delivery-2", 0, {"type": "indexes"}),
        ("dir:other", "archive-1", 0, {"type": "contains"}),
    ]
    alone = [("aaa-1", {"id": "aaa-1", "type": "file", "source_id": "delivery~plans"})]
    GraphRowStore(region.state).apply_delta(kb, node_upserts=folders + alone, edge_upserts=holds)
    asked = {
        "link_limit": 10,
        "artifact_ids": ["aaa-1", "delivery-1", "delivery-2"],
        "source_ids": ["delivery~plans"],
    }
    drawn = graph_subset.node_link(region.state, kb, node_limit=3, **asked)
    assert {n["id"] for n in drawn["nodes"]} == {"aaa-1", "delivery-1", "delivery-2", "dir:notes"}
    tight = graph_subset.node_link(region.state, kb, node_limit=2, **asked)
    assert {"delivery-1", "delivery-2"} <= {n["id"] for n in tight["nodes"]}
    full = graph_subset.node_link(region.state, kb, node_limit=40, **asked)
    assert {(e["source"], e["target"], e["type"]) for e in full["links"]} == {
        ("delivery-1", "delivery-2", "references"),
        ("dir:notes", "delivery-2", "contains"),
        ("source:plans", "dir:notes", "contains"),
    }
    bare = graph_subset.node_link(
        region.state, kb, node_limit=40, exclude_node_types={"directory"}, **asked
    )
    assert "dir:notes" not in {n["id"] for n in bare["nodes"]}
    cut = graph_subset.node_link(region.state, kb, node_limit=1, link_limit=10)
    assert cut["truncated"] and cut["matched_nodes"] == 8 and len(cut["nodes"]) == 1


@pytest.mark.parametrize("holder", ["another person", "an entity edit"])
def test_builder_opens_while_someone_else_holds_their_own_lock(
    region: Region,  # noqa: F811
    holder: str,
) -> None:
    client, _headers = _launch(region)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with region.state.backend.conn as conn:
            locks.lock(conn, holder)
            held.set()
            release.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(10)
        started = time.monotonic()
        plain = region.headers("shared")
        assert client.get("/builder/models", headers=plain).status_code == 200
        body = {"kind": "catalog", "kb": "catalog"}
        assert client.post("/builder/canvas", headers=plain, json=body).status_code == 200
        saved = client.post(
            "/builder/canvas", headers=plain, json={**body, "layout": {}, "expected": 0}
        )
        assert saved.status_code == 200, saved.text
        assert client.get("/scopes/launch/explain", headers=plain).status_code == 200
        assert time.monotonic() - started < 8
    finally:
        release.set()
        thread.join()


def test_reads_never_wait_even_for_a_knowledge_base_being_removed(
    region: Region,  # noqa: F811
) -> None:
    client, headers = _launch(region)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with region.state.backend.conn as conn:
            locks.lock(conn)
            held.set()
            release.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(10)
        started = time.monotonic()
        body = {"kind": "catalog", "kb": "catalog"}
        for answer in (
            client.get("/builder/models", headers=region.headers("shared")),
            client.post("/builder/canvas", headers=region.headers("shared"), json=body),
            client.get("/documents", headers=headers),
            client.post("/search", headers=headers, json={"query": "deliveryplan1"}),
        ):
            assert answer.status_code == 200, answer.text
        assert time.monotonic() - started < 10
    finally:
        release.set()
        thread.join()


def test_an_entity_reads_its_own_documents_not_the_whole_region(
    loaded_config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.graph.simple import SimpleMultiDiGraph
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services import ServiceContext
    from tests.conftest import seed_source

    app = create_app(loaded_config)
    state = app.state.state
    seed_source(state, "demo", loaded_config.knowledge_base_id)
    graph = SimpleMultiDiGraph()
    for n in range(60):
        state.execute(
            "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) "
            "VALUES(?,?,?,?,?,?)",
            (f"d{n}", "demo", "document", f"d{n}", f"d{n}", f"d{n}"),
        )
        graph.add_node(f"m{n}", type="entity", label=f"Name {n}")
        graph.add_edge(f"d{n}", f"m{n}", type="mentions")
        graph.add_edge(f"m{n}", f"c{n}", type="refers_to")
    graph.add_edge("d1", "m2", type="mentions")
    asked: set[str] = set()
    inner = graph.out_edges_batch

    def counted(ids: Any, *args: Any, **kwargs: Any) -> Any:
        asked.update(ids)
        return inner(ids, *args, **kwargs)

    monkeypatch.setattr(graph, "out_edges_batch", counted)
    context = ServiceContext(config=loaded_config, state=state, searcher=None, graph=graph)
    token = bind_identity(Identity("alice@example.com", "entra_token", roles=("Contributor",)))
    try:
        service = fluid_entities.Entities(context, loaded_config.knowledge_base_id)
        found = service.detail("c2")["entity"]
        assert service.detail("m2")["entity"]["id"] == "c2"
    finally:
        reset_identity(token)
        app.state.engine.close()
    assert [c["id"] for m in found["mentions"] for c in m["citations"]] == ["d1", "d2"]
    assert [r["id"] for r in found["related"]] == ["c1"]
    assert asked <= {"d1", "d2", "m1", "m2"}


def test_the_checks_behind_an_answer_run_in_a_built_knowledge_base(
    region: Region,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pheasant.services import conflicts

    client, headers = _launch(region)
    judged: list[str] = []

    def judge(payload: Any, *, kb_id: str, **_rest: Any) -> dict[str, Any]:
        judged.append(kb_id)
        return {"pairs": [], "checked": 0, "reused": 0}

    monkeypatch.setattr(conflicts, "enabled", lambda _config, _request: True)
    monkeypatch.setattr(conflicts.judge, "check", judge)
    monkeypatch.setattr(conflicts, "_model", lambda *_: None)
    answer = client.post("/assistant/chat", headers=headers, json={"question": "deliveryplan1"})
    assert answer.status_code == 200, answer.text
    assert judged == ["delivery"]


@pytest.mark.parametrize("stored", [False, True])
def test_an_answer_in_a_built_knowledge_base_is_a_step_only_its_owner_reads(
    region: Region,  # noqa: F811
    stored: bool,
) -> None:
    client, headers = _launch(region)
    if stored:
        kept = {"markdown": "# Kept\n\nTogether."}
        made = client.post("/artifacts", headers=headers, json=kept)
        assert made.status_code == 200, made.text
    said = {"text": "Show my tasks", "scope": "knowledge_base", "answer": False}
    talk = client.post("/agent/talk", headers=headers, json=said)
    assert talk.status_code == 200, talk.text
    asked = {"question": "deliveryplan1", "conversation_id": talk.json()["session"]}
    for path in ("/assistant/chat", "/assistant/chat/stream"):
        answer = client.post(path, headers=headers, json=asked)
        assert answer.status_code == 200 and "READ_ONLY" not in answer.text, answer.text
    state = client.app.state.services.state
    with workspace_scope.pool():
        steps = state.rows("SELECT * FROM agent_steps WHERE action='answer'")
    assert [step["state"] for step in steps] == ["done", "done"]
    assert all(step["private_owner"] for step in steps), "its words are its owner's"
