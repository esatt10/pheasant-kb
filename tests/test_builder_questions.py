import pytest

from pheasant.companion_rules import generate
from pheasant.services import builder_questions


class State:
    def __init__(self):
        self.text = "Queue timeout defaults to 10 minutes."

    def rows(self, sql, params):
        if "FROM artifacts WHERE" in sql:
            return [{"id": "a", "source_id": "s", "relative_path": "f.md", "sha256": "sha"}]
        if "FROM chunks WHERE" in sql:
            return [{"id": "c", "artifact_id": "a", "source_id": "s", "text": self.text}]
        raise AssertionError(sql)


class Fluid:
    def __init__(self):
        self.state = State()
        self.allowed = True

    def explain(self, actor, composition_id):
        docs = (
            [{"origin": "kb", "id": "a", "source": "s", "path": "f.md", "sha256": "sha"}]
            if self.allowed
            else []
        )
        return {"revision": 1, "revisions": {}, "documents": {composition_id: docs}}


def test_questions_authorize_evidence_and_cursor(monkeypatch):
    fluid = Fluid()
    _, questions = generate("a", "revision", "f.md", [{"chunk_id": "c", "text": fluid.state.text}])
    companion = {"a": {"status": "ready", "revision": "revision", "questions": questions}}
    monkeypatch.setattr(
        builder_questions.storage, "list_current", lambda state, ids: companion if ids else {}
    )
    result = builder_questions.list_builder_questions(fluid, "actor", composition_id="scope")
    assert result["total"] == 1
    assert result["questions"][0]["minimal_answer"] == "10 minutes"
    assert (
        builder_questions.list_builder_questions(
            fluid, "actor", composition_id="scope", origins={"other"}
        )["total"]
        == 0
    )
    fluid.state.text = "The chunk changed."
    assert (
        builder_questions.list_builder_questions(fluid, "actor", composition_id="scope")["total"]
        == 0
    )
    fluid.allowed = False
    with pytest.raises(ValueError, match="unavailable"):
        builder_questions.get_question_companion(fluid, "actor", "a", composition_id="scope")


def test_cursor_rejects_changed_snapshot():
    first = builder_questions._page([{"id": "a"}, {"id": "b"}], 1, None, "questions")
    assert first["next_cursor"]
    assert builder_questions._page(
        [{"id": "a"}, {"id": "b"}], 1, first["next_cursor"], "questions"
    )["questions"] == [{"id": "b"}]
    with pytest.raises(ValueError, match="cursor"):
        builder_questions._page([{"id": "a"}], 1, first["next_cursor"], "questions")


def test_http_mcp_real_scope_parity(monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from pheasant.api.fluid_search_routes import register_fluid_search_routes
    from pheasant.mcp_server import fluid_search_tools, kb_endpoints
    from pheasant.persistence import question_companions
    from pheasant.persistence.state_store import StateStore
    from pheasant.services import fluid
    from tests.conftest import seed_source

    state = StateStore()
    seed_source(state)
    allowed = {"demo"}
    docs = [{"id": "a", "source": "demo", "path": "a.md", "sha256": "digest"}]
    service = fluid.Fluid(state, lambda actor, kb: kb in allowed, lambda actor, kb: docs)
    monkeypatch.setattr(fluid, "builder_context", lambda context: (service, "alice"))
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) VALUES(?,?,?,?,?,?)",
        ("a", "demo", "document", "a.md", "a.md", "digest"),
    )
    state.execute(
        "INSERT INTO chunks(id,artifact_id,source_id,chunk_index,text,text_hash) "
        "VALUES(?,?,?,?,?,?)",
        ("c", "a", "demo", 0, "Queue timeout defaults to 10 minutes.", "hash"),
    )
    state.execute(
        "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
        ("c", "demo", "a", "Queue timeout defaults to 10 minutes."),
    )
    try:
        question_companions.reconcile(state)
        app = FastAPI()
        register_fluid_search_routes(app, services=None)
        client = TestClient(app)

        class MCP:
            def __init__(self):
                self.tools = {}

            def tool(self):
                def register(fn):
                    self.tools[fn.__name__] = fn
                    return fn

                return register

        mcp = MCP()
        fluid_search_tools.register_fluid_search_tools(
            mcp, SimpleNamespace(services=None), lambda f: f
        )
        expr = {"type": "leaf", "kb": "demo"}
        response = client.post("/builder/questions", json={"expression": expr})
        assert response.status_code == 200
        with kb_endpoints.serving_workspace(("demo",)):
            result = mcp.tools["list_builder_questions"](expression=expr)
        assert response.json() == result
        assert (
            result["questions"][0]["evidence"][0]["excerpt"]
            == "Queue timeout defaults to 10 minutes."
        )
        with kb_endpoints.serving_workspace(("other",)):
            assert mcp.tools["list_builder_questions"](expression=expr)["total"] == 0
        allowed.clear()
        assert client.post("/builder/questions", json={"expression": expr}).status_code == 400
    finally:
        state.close()
