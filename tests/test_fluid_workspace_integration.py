"""Integration tests for composed and task knowledge bases across HTTP and MCP.

Covers A01 (backward compatibility and opt-in negotiation), A02 (read-only
refusals and preserved native Copy), A03 (composed KB search, batch, ask,
inventory, graph), A04 (sub-source cut mask and exact lexical fill), A05 (empty
cut never falls through), A06 (restricted MCP endpoints), A08 (freshness check
on concurrent mutation), A11 (task KB lease lifecycle and expiry), and A15 /
§2.7 14-document fixture (dedup, split, move, live growth, undo, ACL revoke).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.mcp_server import kb_endpoints
from pheasant.mcp_server.tools import PheasantTools
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import (
    ServiceContext,
    fluid,
    fluid_canvas,
    fluid_cut,
    kb_scope,
    knowledge_bases,
)
from pheasant.services.errors import CompositionChanged, KnowledgeBaseNotServedHere
from tests.conftest import seed_source

CAPS = {"X-Pheasant-Capabilities": "composition_v1"}


def _insert_doc(
    state, doc_id: str, source_id: str, rel_path: str, text: str, acl: str = ""
) -> None:
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256,acl) "
        "VALUES(?,?,?,?,?,?,?)",
        (doc_id, source_id, "document", rel_path, rel_path, f"sha-{doc_id}", acl or None),
    )
    state.execute(
        "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
        (f"chunk-{doc_id}", source_id, doc_id, text),
    )


def _setup_workspace(loaded_config, monkeypatch, *, acl_enforced: bool = False):
    monkeypatch.setenv("PHEASANT_FLUID_PILOT", "1")
    loaded_config.knowledge_bases.enabled = True
    loaded_config.security.acl_enforced = acl_enforced
    app = create_app(config=loaded_config)
    state = app.state.state
    context = ServiceContext(
        config=app.state.config,
        state=state,
        searcher=getattr(app.state, "searcher", None),
        graph=getattr(app.state, "graph", None),
    )
    alice = Identity(principal="alice@example.com", method="entra_token", roles=("Admin",))
    tok = bind_identity(alice)
    try:
        for kb_id in ("engineering", "delivery"):
            knowledge_bases.create(
                context,
                knowledge_bases.CreateRequest(name=kb_id, visibility="everyone"),
            )
        seed_source(state, "engineering~docs", "engineering")
        seed_source(state, "delivery~plans", "delivery")
        for sname in ("engineering~docs", "delivery~plans"):
            state.execute(
                "UPDATE sources SET config_json=? WHERE name=?",
                (f'{{"name":"{sname}","type":"single_file","path":"README.md"}}', sname),
            )
        kb_scope.invalidate()
    finally:
        reset_identity(tok)
    return app, context, state, alice


def _seed_14_doc_fixture(state, acl_handbook: str = "") -> None:
    # Engineering: 3 device guides + 5 rollout docs + 1 shared handbook = 9 docs.
    for i in range(1, 4):
        _insert_doc(
            state,
            f"dev-{i}",
            "engineering~docs",
            f"rollout/devices/guide-{i}.md",
            f"scanner firmware deviceguide{i} minimum version 2.5",
        )
    for i in range(1, 6):
        _insert_doc(
            state,
            f"eng-{i}",
            "engineering~docs",
            f"rollout/eng-doc-{i}.md",
            f"friday receiving rolloutstep{i} readiness check",
        )
    _insert_doc(
        state,
        "handbook-1",
        "engineering~docs",
        "shared/handbook.md",
        "operationshandbook escalation sla 15 minutes",
        acl=acl_handbook,
    )
    # Delivery: 5 project docs.
    for i in range(1, 6):
        _insert_doc(
            state,
            f"del-{i}",
            "delivery~plans",
            f"projects/plan-{i}.md",
            f"friday launch deliveryplan{i} cutover window",
        )


def test_a01_a02_negotiation_and_read_only_guards(loaded_config, monkeypatch):
    app, context, state, alice = _setup_workspace(loaded_config, monkeypatch)
    _seed_14_doc_fixture(state)
    tok = bind_identity(alice)
    try:
        service, actor = fluid.builder_context(context)
        plan_id = service.plan_union(actor, "friday-launch", ["engineering", "delivery"], 0, "u1")
        preview = service.preview(actor, plan_id)
        service.apply(actor, plan_id, preview["token"])

        tasks = fluid_canvas.Tasks(service, actor)
        tasks.create("sprint-check", composition_id="friday-launch", ttl_seconds=600)

        # Native Copy continues to work unchanged (A02).
        copied = knowledge_bases.create(
            context,
            knowledge_bases.CreateRequest(
                name="eng-copy", template="copy", copy_from="engineering", visibility="everyone"
            ),
        )
        assert copied["id"] == "eng-copy"

        with TestClient(app) as client:
            # A01: Without composition_v1, only native KBs are listed.
            plain = client.get("/knowledge-bases")
            assert plain.status_code == 200
            ids = [kb["id"] for kb in plain.json()["knowledge_bases"]]
            assert "engineering" in ids and "delivery" in ids
            assert "friday-launch" not in ids
            assert "task--sprint-check" not in ids
            assert all("composition_mode" not in kb for kb in plain.json()["knowledge_bases"])

            # A01: With composition_v1, composed & task KBs appear.
            opt_in = client.get("/knowledge-bases", headers=CAPS)
            assert opt_in.status_code == 200
            by_id = {kb["id"]: kb for kb in opt_in.json()["knowledge_bases"]}
            assert by_id["friday-launch"]["kind"] == "composed"
            assert by_id["friday-launch"]["composition_mode"] == "reference"
            assert by_id["task--sprint-check"]["kind"] == "task"
            assert by_id["task--sprint-check"]["lifetime_mode"] == "leased"
            assert by_id["task--sprint-check"]["lease_expires_at"]

            # A01: Naming a composed KB without composition_v1 is refused 422.
            refused = client.get(
                "/documents", headers={"X-Pheasant-Knowledge-Base": "friday-launch"}
            )
            assert refused.status_code == 422
            assert refused.json()["code"] == "COMPOSITION_UNSUPPORTED"

            # A02: Mutating requests against a composed KB are refused 422.
            patch = client.patch(
                "/knowledge-bases/friday-launch",
                headers={**CAPS, "X-Pheasant-Knowledge-Base": "friday-launch"},
                json={"description": "nope"},
            )
            assert patch.status_code == 422
            assert patch.json()["code"] == "READ_ONLY_COMPOSITION"

            delete_src = client.delete(
                "/sources/engineering~docs",
                headers={**CAPS, "X-Pheasant-Knowledge-Base": "friday-launch"},
            )
            assert delete_src.status_code == 422
            assert delete_src.json()["code"] == "READ_ONLY_COMPOSITION"

            # A02: Assistant chat with save=true on a composed KB is refused 422.
            save_chat = client.post(
                "/assistant/chat",
                headers={**CAPS, "X-Pheasant-Knowledge-Base": "friday-launch"},
                json={"question": "operationshandbook", "save": True, "composition_v1": True},
            )
            assert save_chat.status_code == 422
            assert save_chat.json()["code"] == "READ_ONLY_COMPOSITION"
    finally:
        reset_identity(tok)


def test_a03_a04_a05_a08_a11_search_inventory_graph_and_task_lifecycle(loaded_config, monkeypatch):
    app, context, state, alice = _setup_workspace(loaded_config, monkeypatch)
    _seed_14_doc_fixture(state)
    tok = bind_identity(alice)
    try:
        service, actor = fluid.builder_context(context)
        # A04: subset of files inside engineering~docs (only dev-1, not dev-2 or eng-1).
        subset_expr = {
            "type": "files",
            "input": {"type": "leaf", "kb": "engineering"},
            "files": [
                {
                    "id": "dev-1",
                    "source": "engineering~docs",
                    "path": "rollout/devices/guide-1.md",
                }
            ],
        }
        p1 = service.plan(actor, {"only-dev-one": subset_expr}, {"only-dev-one": 0}, "sub1")
        service.apply(actor, p1, service.preview(actor, p1)["token"])

        # A05: empty composition.
        p2 = service.plan(actor, {"empty-comp": {"type": "empty"}}, {"empty-comp": 0}, "emp1")
        service.apply(actor, p2, service.preview(actor, p2)["token"])

        # A11: active task KB.
        tasks = fluid_canvas.Tasks(service, actor)
        task = tasks.create("sprint-check", composition_id="only-dev-one", ttl_seconds=600)

        with TestClient(app) as client:
            h_sub = {**CAPS, "X-Pheasant-Knowledge-Base": "only-dev-one"}
            # A03/A04: Documents & overview scoped strictly to dev-1.
            docs = client.get("/documents", headers=h_sub)
            assert docs.status_code == 200
            assert docs.json()["total"] == 1
            assert docs.json()["documents"][0]["path"] == "rollout/devices/guide-1.md"

            ov = client.get("/knowledge-base/overview", headers=h_sub)
            assert ov.status_code == 200
            assert ov.json()["totals"]["documents"] == 1

            # A04: Search returns dev-1 via exact lexical fill and never leaks sibling dev-2.
            hit_res = client.post("/search", headers=h_sub, json={"query": "deviceguide1"})
            assert hit_res.status_code == 200
            assert len(hit_res.json()["results"]) == 1
            assert hit_res.json()["results"][0]["artifact_id"] == "dev-1"

            no_leak = client.post("/search", headers=h_sub, json={"query": "deviceguide2"})
            assert no_leak.status_code == 200
            assert no_leak.json()["results"] == []

            # A05: Empty cut returns 0 rows / 0 hits / 0 graph nodes.
            h_empty = {**CAPS, "X-Pheasant-Knowledge-Base": "empty-comp"}
            assert client.get("/documents", headers=h_empty).json()["total"] == 0
            assert (
                client.get("/knowledge-base/overview", headers=h_empty).json()["totals"][
                    "documents"
                ]
                == 0
            )
            assert (
                client.post("/search", headers=h_empty, json={"query": "deviceguide1"}).json()[
                    "results"
                ]
                == []
            )
            assert client.get("/graph/diagnostics", headers=h_empty).json()["total_nodes"] == 0

            # A08: verify_unchanged raises CompositionChanged when revision changes.
            cut = fluid_cut.resolve(context, "only-dev-one", composition_v1=True)
            state.execute("UPDATE artifacts SET sha256=? WHERE id=?", ("sha-changed", "dev-1"))
            with pytest.raises(CompositionChanged):
                fluid_cut.verify_unchanged(context, cut)
            state.execute("UPDATE artifacts SET sha256=? WHERE id=?", ("sha-dev-1", "dev-1"))

            # A11: Task KB answers while active, returns 410 after end.
            h_task = {**CAPS, "X-Pheasant-Knowledge-Base": "task--sprint-check"}
            assert client.get("/documents", headers=h_task).status_code == 200
            tasks.end("sprint-check", task["generation"])
            ended = client.get("/documents", headers=h_task)
            assert ended.status_code == 410
            assert ended.json()["code"] == "TASK_EXPIRED"
            listed_after = client.get("/knowledge-bases", headers=CAPS).json()["knowledge_bases"]
            assert "task--sprint-check" not in [k["id"] for k in listed_after]
    finally:
        reset_identity(tok)


def test_a06_restricted_mcp_endpoint_enforces_origin_bounds(loaded_config, monkeypatch):
    _app, context, state, alice = _setup_workspace(loaded_config, monkeypatch)
    _seed_14_doc_fixture(state)
    tok = bind_identity(alice)
    try:
        service, actor = fluid.builder_context(context)
        p1 = service.plan_union(actor, "eng-only", ["engineering"], 0, "eo1")
        service.apply(actor, p1, service.preview(actor, p1)["token"])
        p2 = service.plan_union(actor, "both-kbs", ["engineering", "delivery"], 0, "bk1")
        service.apply(actor, p2, service.preview(actor, p2)["token"])

        tools = PheasantTools(context.config)
        with kb_endpoints.serving_workspace(("engineering",)):
            ok = tools.search_context("eng-only", "deviceguide1", composition_v1=True)
            assert ok["workspace"]["knowledge_bases"] == ["eng-only"]
            with pytest.raises(KnowledgeBaseNotServedHere):
                tools.search_context("both-kbs", "deliveryplan1", composition_v1=True)

        with kb_endpoints.pinned(("both-kbs",)):
            ok_pinned = tools.search_context("both-kbs", "deliveryplan1", composition_v1=True)
            assert ok_pinned["workspace"]["knowledge_bases"] == ["both-kbs"]
    finally:
        reset_identity(tok)


def test_a15_section_2_7_fourteen_document_fixture(loaded_config, monkeypatch):
    app, context, state, alice = _setup_workspace(loaded_config, monkeypatch, acl_enforced=True)
    _seed_14_doc_fixture(
        state,
        acl_handbook='{"allow":["user:alice@example.com"],"public":false}',
    )
    tok = bind_identity(alice)
    try:
        service, actor = fluid.builder_context(context)
        # Delivery view references delivery + the shared engineering handbook (6 docs).
        delivery_view = {
            "type": "union",
            "items": [
                {"type": "leaf", "kb": "delivery"},
                {
                    "type": "files",
                    "input": {"type": "leaf", "kb": "engineering"},
                    "files": [
                        {
                            "id": "handbook-1",
                            "source": "engineering~docs",
                            "path": "shared/handbook.md",
                        }
                    ],
                },
            ],
        }
        p_del = service.plan(actor, {"delivery-view": delivery_view}, {"delivery-view": 0}, "dv1")
        service.apply(actor, p_del, service.preview(actor, p_del)["token"])

        # 1. Union friday-launch = engineering (9) + ref:delivery-view (6) -> 14 distinct docs.
        union_expr = {
            "type": "union",
            "items": [
                {"type": "leaf", "kb": "engineering"},
                {"type": "ref", "id": "delivery-view"},
            ],
        }
        p_fl = service.plan(actor, {"friday-launch": union_expr}, {"friday-launch": 0}, "fl1")
        service.apply(actor, p_fl, service.preview(actor, p_fl)["token"])
        assert len(service.explain(actor, "friday-launch")["documents"]["friday-launch"]) == 14

        # 2. Overlap split ("Also show here") -> 14 and 3.
        p_ov = service.plan_split(
            actor,
            "friday-launch",
            "device-guides",
            "engineering~docs",
            "rollout/devices",
            False,
            1,
            0,
            "split-overlap",
        )
        service.apply(actor, p_ov, service.preview(actor, p_ov)["token"])
        assert len(service.explain(actor, "friday-launch")["documents"]["friday-launch"]) == 14
        assert len(service.explain(actor, "device-guides")["documents"]["device-guides"]) == 3

        # 3. Move split ("Move out of Friday launch") -> 11 and 3.
        p_mv = service.plan_split(
            actor,
            "friday-launch",
            "device-guides",
            "engineering~docs",
            "rollout/devices",
            True,
            2,
            1,
            "split-move",
        )
        service.apply(actor, p_mv, service.preview(actor, p_mv)["token"])
        assert len(service.explain(actor, "friday-launch")["documents"]["friday-launch"]) == 11
        assert len(service.explain(actor, "device-guides")["documents"]["device-guides"]) == 3

        # 4. Add a 4th matching device guide -> live rule yields 11 and 4.
        _insert_doc(
            state,
            "dev-4",
            "engineering~docs",
            "rollout/devices/guide-4.md",
            "scanner firmware deviceguide4 added after split",
        )
        assert len(service.explain(actor, "friday-launch")["documents"]["friday-launch"]) == 11
        assert len(service.explain(actor, "device-guides")["documents"]["device-guides"]) == 4

        # 5. Undo the move split -> restored over current data = 15 docs.
        service.undo(actor, p_mv, "undo-move")
        assert len(service.explain(actor, "friday-launch")["documents"]["friday-launch"]) == 15

        # 6. Revoke Alice's ACL on handbook -> drops to 14 everywhere.
        state.execute(
            "UPDATE artifacts SET acl=? WHERE id=?",
            ('{"allow":["user:bob@example.com"],"public":false}', "handbook-1"),
        )
        assert len(service.explain(actor, "friday-launch")["documents"]["friday-launch"]) == 14
        with TestClient(app) as client:
            h_fl = {**CAPS, "X-Pheasant-Knowledge-Base": "friday-launch"}
            docs = client.get("/documents", headers=h_fl).json()
            assert docs["total"] == 14
            assert "handbook-1" not in [d["id"] for d in docs["documents"]]
            search = client.post(
                "/search", headers=h_fl, json={"query": "operationshandbook"}
            ).json()
            assert search["results"] == []
    finally:
        reset_identity(tok)
