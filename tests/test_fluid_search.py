import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.services.fluid_search import search
from tests.conftest import seed_source


def test_lexical_search_uses_exact_mask_and_rechecks_access():
    state = StateStore()
    seed_source(state)
    try:
        for name, text in (("allowed", "quartzsignal"), ("hidden", "quartzsignal quartzsignal")):
            state.execute(
                "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256)"
                " VALUES(?,?,?,?,?,?)",
                (name, "demo", "document", name, name, name),
            )
            state.execute(
                "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
                (name, "demo", name, text),
            )

        class Scope:
            def __init__(self):
                self.state = state
                self.revoked = False
                self.calls = 0

            def explain(self, actor, composition_id, bounds=None):
                self.calls += 1
                docs = (
                    []
                    if self.revoked and self.calls % 2 == 0
                    else [
                        {
                            "origin": "demo",
                            "id": "allowed",
                            "source": "demo",
                            "path": "allowed",
                            "sha256": "allowed",
                            "permitted_paths": [
                                {"source": "demo", "path": "allowed", "sha256": "allowed"}
                            ],
                        }
                    ]
                )
                return {"revision": 1, "revisions": {}, "documents": {composition_id: docs}}

        scope = Scope()
        result = search(scope, "alice", "selection", "quartzsignal", limit=1)
        assert [row["artifact_id"] for row in result["results"]] == ["allowed"]
        assert result["results"][0]["origin"] == "demo"
        assert result["coverage"]["reduced"]
        scope.calls = 0
        scope.revoked = True
        with pytest.raises(ValueError, match="access or document revision changed"):
            search(scope, "alice", "selection", "quartzsignal")
        assert search(scope, "alice", "selection", "quartzsignal", origins=set())["results"] == []
    finally:
        state.close()


def test_workspace_mcp_composition_bounds_and_revocation(monkeypatch):
    from types import SimpleNamespace

    from pheasant.mcp_server import fluid_search_tools, fluid_tools, kb_endpoints
    from pheasant.services import fluid, kb_scope

    state = StateStore()
    seed_source(state)
    allowed = {"demo"}
    docs = [{"id": "a", "source": "demo", "path": "allowed.md", "sha256": "digest"}]
    service = fluid.Fluid(
        state,
        lambda actor, kb: kb in allowed and kb in (kb_scope.across() or ()),
        lambda actor, kb: docs,
    )
    monkeypatch.setattr(fluid, "from_context", lambda context: (service, "alice"))
    monkeypatch.setattr(fluid_tools.builder_models, "check_names", lambda *_: None)

    class MCP:
        def __init__(self):
            self.tools = {}

        def tool(self, **_kwargs):
            def register(fn):
                self.tools[fn.__name__] = fn
                return fn

            return register

    mcp = MCP()
    tools = SimpleNamespace(services=None)
    fluid_tools.register_fluid_tools(mcp, tools, lambda f: f)
    fluid_search_tools.register_fluid_search_tools(mcp, tools, lambda f: f)
    call = mcp.tools
    try:
        with kb_endpoints.serving_workspace(("demo",)):
            plan = call["plan_composition"](
                True,
                {"joined": {"type": "union", "items": [{"type": "leaf", "kb": "demo"}]}},
                {"joined": 0},
                "plan",
            )
            call["apply_composition"](True, plan["plan_id"], plan["token"])
            assert call["list_compositions"](True)["compositions"][0]["id"] == "joined"
            paths = call["explain_composition"](True, "joined")["documents"]["joined"]
            assert paths[0]["path"] == "allowed.md"
            assert call["search_composition"](True, "joined", "nothing")["results"] == []
        with kb_endpoints.serving_workspace(()), pytest.raises(ValueError):
            call["explain_composition"](True, "joined")
        with kb_endpoints.serving_workspace(("other",)), pytest.raises(ValueError):
            call["explain_composition"](True, "joined")
        with kb_endpoints.serving_workspace(("demo",)):
            allowed.clear()
            with pytest.raises(ValueError):
                call["explain_composition"](True, "joined")
            allowed.add("demo")
            assert call["undo_composition"](True, plan["plan_id"], "undo")
    finally:
        state.close()


def test_vector_scans_only_authorized_chunks_and_refuses_remote_embedder(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pheasant.search.ranking import DEFAULT_RANKING
    from pheasant.search.vector_store import NumpyVectorStore, StubEmbedder, VectorSearcher

    monkeypatch.setenv("PHEASANT_FLUID_VECTOR", "1")
    state = StateStore()
    seed_source(state)
    try:
        for name in ("allowed", "hidden"):
            state.execute(
                "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256)"
                " VALUES(?,?,?,?,?,?)",
                (name, "demo", "document", name, name, name),
            )
            state.execute(
                "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
                (name, "demo", name, "unrelated words"),
            )
        embedder = StubEmbedder()
        store = NumpyVectorStore(tmp_path)
        store.upsert(["allowed", "hidden"], embedder.embed(["signal", "signal"]), [{}, {}])
        seen = []
        original = store.vectors_for

        def audited(ids):
            seen.append(list(ids))
            return original(ids)

        monkeypatch.setattr(store, "vectors_for", audited)
        vector = VectorSearcher(embedder, store, state)
        searcher = SimpleNamespace(vector=vector, ranking_parameters=lambda: DEFAULT_RANKING)

        class Scope:
            def __init__(self):
                self.state = state
                self.context = SimpleNamespace(searcher=searcher)

            def explain(self, actor, composition_id, bounds=None):
                docs = [
                    {
                        "origin": "demo",
                        "id": "allowed",
                        "source": "demo",
                        "path": "allowed",
                        "sha256": "allowed",
                        "permitted_paths": [
                            {"source": "demo", "path": "allowed", "sha256": "allowed"}
                        ],
                    }
                ]
                if bounds is not None:
                    docs = [d for d in docs if (d["origin"], d["id"]) in bounds]
                return {"revision": 1, "revisions": {}, "documents": {composition_id: docs}}

        scope = Scope()
        result = search(scope, "alice", "chosen", "signal", record_receipt=False)
        assert [row["chunk_id"] for row in result["results"]] == ["allowed"]
        assert result["results"][0]["retrieved_by"] == "vector"
        from pheasant.services.fluid_evidence import _occurrence

        assert _occurrence(result["results"][0])["retrieved_by"] == "vector"
        assert seen == [["allowed"]]
        calls = embedder.calls
        assert (
            search(scope, "alice", "chosen", "signal", origins=set(), record_receipt=False)[
                "results"
            ]
            == []
        )
        assert embedder.calls == calls
        vector.embedder = SimpleNamespace(
            embed=lambda _: pytest.fail("network embedding attempted")
        )
        result = search(scope, "alice", "chosen", "signal", record_receipt=False)
        assert result["coverage"]["vector"] == "offline_embedder_required"
        assert result["results"] == []
    finally:
        state.close()
