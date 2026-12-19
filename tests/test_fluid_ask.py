"""One nonempty HTTP Ask round trip with current document permissions."""

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.api.fluid_ask_routes import register_fluid_ask_routes
from pheasant.api.fluid_evidence_history_routes import register_fluid_evidence_history_routes
from pheasant.api.fluid_evidence_routes import register_fluid_evidence_routes
from pheasant.api.fluid_routes import register_fluid_routes
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, kb_scope
from tests.conftest import seed_source


def test_http_ask_uses_only_currently_authorized_indexed_passages(loaded_config, monkeypatch):
    monkeypatch.delenv("PHEASANT_FLUID_HISTORY_SOURCES", raising=False)
    loaded_config.security.content_guard.enabled = True
    loaded_config.security.acl_enforced = True
    host = create_app(config=loaded_config)
    context = ServiceContext(config=host.state.config, state=host.state.state, searcher=None)
    state = context.state
    kb = loaded_config.knowledge_base_id
    seed_source(state, "demo", kb)
    for name, acl in (
        ("allowed", '{"allow":["user:alice@example.com"],"public":false}'),
        ("hidden", '{"allow":["user:bob@example.com"],"public":false}'),
    ):
        state.execute(
            "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256,acl) "
            "VALUES(?,?,?,?,?,?,?)",
            (name, "demo", "document", name, name, name, acl),
        )
        state.execute(
            "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
            (name, "demo", name, f"quartzsignal {name} passage"),
        )
    identity = Identity(principal="alice@example.com", method="entra_token", roles=("Reader",))
    app = FastAPI()

    @app.middleware("http")
    async def bind(request: Request, call_next):
        token = bind_identity(identity)
        try:
            return await call_next(request)
        finally:
            reset_identity(token)

    register_fluid_routes(app, services=context)
    register_fluid_ask_routes(app, services=context)
    register_fluid_evidence_routes(app, services=context)
    register_fluid_evidence_history_routes(app, services=context)
    kb_scope.invalidate()
    with TestClient(app) as client:
        plan = client.post(
            "/scope-plans/union", json={"id": "main", "origins": [kb], "idempotency_key": "ask"}
        ).json()
        assert (
            client.post(
                f"/scope-plans/{plan['plan_id']}/apply",
                json={**plan["apply_body"], "preview_token": plan["token"]},
            ).status_code
            == 200
        )
        request = {
            "composition_v1": True,
            "composition_id": "main",
            "question": "quartzsignal",
            "idempotency_key": "ask-once",
        }
        denied = client.post("/compositions/ask", json={**request, "idempotency_key": "no-policy"})
        assert denied.status_code == 200
        assert client.get(f"/composition-history/{denied.json()['run_id']}").status_code == 400
        monkeypatch.setenv("PHEASANT_FLUID_HISTORY_SOURCES", "demo")
        answer = client.post("/compositions/ask", json=request)
        assert answer.status_code == 200, answer.text
        result = answer.json()
        assert result["question"] == "quartzsignal"
        assert [c["artifact_id"] for c in result["citations"]] == ["allowed"]
        assert result["citations"][0]["origin"] == kb
        assert result["citations"][0]["permitted_paths"][0]["path"] == "allowed"
        assert "hidden" not in result["answer"]
        run_id = result["run_id"]
        again = client.post("/compositions/ask", json=request)
        assert again.json()["run_id"] == run_id
        receipt = client.get(f"/composition-evidence/{run_id}")
        assert receipt.status_code == 200
        assert receipt.json()["question"] == "quartzsignal"
        assert receipt.json()["occurrences"][0]["stages"] == ["returned", "supplied", "cited"]
        reverse = client.get(
            "/composition-evidence-by-document", params={"origin": kb, "document_id": "allowed"}
        )
        assert run_id in [r["run_id"] for r in reverse.json()["receipts"]]
        old_history = client.get(f"/composition-history/{run_id}")
        assert old_history.status_code == 200
        assert old_history.json()["occurrences"][0]["text"] == "quartzsignal allowed passage"
        state.execute("UPDATE artifacts SET sha256=? WHERE id=?", ("v2", "allowed"))
        state.execute(
            "UPDATE chunks_fts SET text=? WHERE chunk_id=?",
            ("quartzsignal updated passage", "allowed"),
        )
        assert client.get(f"/composition-evidence/{run_id}").status_code == 400
        replay = client.get(f"/composition-history/{run_id}/replay")
        assert "quartzsignal allowed passage" in replay.json()["answer"]
        request["idempotency_key"] = "second-version"
        second = client.post("/compositions/ask", json=request).json()["run_id"]
        comparison = client.post(
            "/composition-history/compare", json={"left_run_id": run_id, "right_run_id": second}
        )
        assert comparison.status_code == 200
        assert len(comparison.json()["changed"]) == 1
        monkeypatch.setenv("PHEASANT_FLUID_HISTORY_SOURCES", "other")
        assert client.get(f"/composition-history/{run_id}").status_code == 400
        monkeypatch.setenv("PHEASANT_FLUID_HISTORY_SOURCES", "demo")
        identity = Identity(principal="bob@example.com", method="entra_token", roles=("Reader",))
        assert client.get(f"/composition-evidence/{run_id}").status_code == 400
        assert client.get(f"/composition-history/{run_id}").status_code == 400
        assert (
            client.get(
                "/composition-evidence-by-document", params={"origin": kb, "document_id": "allowed"}
            ).json()["receipts"]
            == []
        )
        identity = Identity(principal="alice@example.com", method="entra_token", roles=("Reader",))
        state.execute(
            "UPDATE artifacts SET acl=? WHERE id=?",
            ('{"allow":["user:bob@example.com"],"public":false}', "allowed"),
        )
        assert client.get(f"/composition-evidence/{run_id}").status_code == 400
        assert client.get(f"/composition-history/{run_id}").status_code == 400
        assert (
            client.get(
                "/composition-evidence-by-document", params={"origin": kb, "document_id": "allowed"}
            ).json()["receipts"]
            == []
        )
        state.execute(
            "UPDATE fluid_evidence_versions SET expires_at=? WHERE run_id=?",
            ("2000-01-01T00:00:00+00:00", run_id),
        )
        assert client.get(f"/composition-history/{run_id}").status_code == 400
        assert not state.rows("SELECT 1 FROM fluid_evidence_versions WHERE run_id=?", (run_id,))
        request["idempotency_key"] = "after-revoke"
        revoked = client.post("/compositions/ask", json=request)
        assert revoked.status_code == 200
        assert revoked.json()["citations"] == []


def test_http_ask_and_search_support_draft_expressions_and_companion_matches(
    loaded_config, monkeypatch
):
    from pheasant.api.fluid_search_routes import register_fluid_search_routes
    from pheasant.persistence import question_companions

    monkeypatch.delenv("PHEASANT_FLUID_HISTORY_SOURCES", raising=False)
    loaded_config.security.content_guard.enabled = True
    loaded_config.security.acl_enforced = True
    host = create_app(config=loaded_config)
    context = ServiceContext(config=host.state.config, state=host.state.state, searcher=None)
    state = context.state
    kb = loaded_config.knowledge_base_id
    seed_source(state, "demo", kb)
    for name, text, acl in (
        (
            "allowed",
            "Queue timeout defaults to 10 minutes.",
            '{"allow":["user:alice@example.com"],"public":false}',
        ),
        (
            "hidden",
            "Queue timeout defaults to 99 minutes.",
            '{"allow":["user:bob@example.com"],"public":false}',
        ),
    ):
        state.execute(
            "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256,acl) "
            "VALUES(?,?,?,?,?,?,?)",
            (name, "demo", "document", f"{name}.md", f"{name}.md", f"sha-{name}", acl),
        )
        state.execute(
            "INSERT INTO chunks(id,artifact_id,source_id,chunk_index,text,text_hash) "
            "VALUES(?,?,?,?,?,?)",
            (f"c-{name}", name, "demo", 0, text, f"th-{name}"),
        )
        state.execute(
            "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
            (f"c-{name}", "demo", name, text),
        )
    question_companions.reconcile(state)

    identity = Identity(principal="alice@example.com", method="entra_token", roles=("Reader",))
    app = FastAPI()

    @app.middleware("http")
    async def bind(request: Request, call_next):
        token = bind_identity(identity)
        try:
            return await call_next(request)
        finally:
            reset_identity(token)

    register_fluid_routes(app, services=context)
    register_fluid_search_routes(app, services=context)
    register_fluid_ask_routes(app, services=context)
    kb_scope.invalidate()
    expr = {"type": "union", "items": [{"type": "leaf", "kb": kb}]}
    with TestClient(app) as client:
        bad = client.post(
            "/compositions/ask",
            json={"composition_v1": True, "question": "timeout"},
        )
        assert bad.status_code == 400
        both = client.post(
            "/compositions/ask",
            json={
                "composition_v1": True,
                "composition_id": "saved",
                "expression": expr,
                "question": "timeout",
            },
        )
        assert both.status_code == 400
        found = client.post(
            "/compositions/search",
            json={"composition_v1": True, "expression": expr, "query": "timeout"},
        )
        assert found.status_code == 200, found.text
        assert found.json()["composition_id"] is None
        assert [row["artifact_id"] for row in found.json()["results"]] == ["allowed"]
        asked = client.post(
            "/compositions/ask",
            json={
                "composition_v1": True,
                "expression": expr,
                "question": "What is the default value of Queue timeout?",
            },
        )
        assert asked.status_code == 200, asked.text
        payload = asked.json()
        assert payload["run_id"] is None
        assert payload["composition_id"] is None
        assert len(payload["companion_matches"]) == 1
        assert payload["companion_matches"][0]["artifact_id"] == "allowed"
        assert payload["companion_matches"][0]["minimal_answer"] == "10 minutes"
        assert "10 minutes" in payload["answer"]
        assert "99 minutes" not in payload["answer"]
        narrowed = client.post(
            "/compositions/ask",
            json={
                "composition_v1": True,
                "expression": expr,
                "target": {"type": "empty"},
                "question": "timeout",
            },
        )
        assert narrowed.status_code == 200
        assert narrowed.json()["citations"] == []
        assert narrowed.json()["companion_matches"] == []
