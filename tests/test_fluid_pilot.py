import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.services.fluid import Fluid, split_expression


def test_split_tracks_current_documents_and_access():
    state = StateStore()
    docs = [
        {
            "id": str(n),
            "source": "repo",
            "path": (f"handbook/{n}.md" if n < 3 else f"other/{n}.md"),
            "sha256": str(n),
        }
        for n in range(14)
    ]
    docs.append({"id": "0", "source": "repo", "path": "handbook/shared.md", "sha256": "0"})
    allowed = {"kb"}
    fluid = Fluid(state, lambda actor, kb: kb in allowed, lambda actor, kb: docs)
    leaf = {"type": "leaf", "kb": "kb"}
    # A repeated route to the same origin is deduplicated by identity.
    original = {"type": "union", "items": [leaf, leaf]}
    first = fluid.plan("alice", {"main": original}, {"main": 0}, "create")
    preview = fluid.preview("alice", first)
    assert len(preview["documents"]["main"]) == 14
    fluid.apply("alice", first, preview["token"])
    remainder, selection = split_expression(original, "repo", "handbook", move=True)
    op = fluid.plan(
        "alice", {"main": remainder, "folder": selection}, {"main": 1, "folder": 0}, "split"
    )
    preview = fluid.preview("alice", op)
    assert [len(preview["documents"][k]) for k in ("main", "folder")] == [11, 3]
    shared = next(doc for doc in preview["documents"]["folder"] if doc["id"] == "0")
    assert len(shared["permitted_paths"]) == 2
    fluid.apply("alice", op, preview["token"])
    docs.append({"id": "14", "source": "repo", "path": "handbook/14.md", "sha256": "14"})
    assert len(fluid.explain("alice", "main")["documents"]["main"]) == 11
    assert len(fluid.explain("alice", "folder")["documents"]["folder"]) == 4
    fluid.undo("alice", op, "undo")
    assert len(fluid.explain("alice", "main")["documents"]["main"]) == 15
    allowed.clear()
    with pytest.raises(ValueError):
        fluid.explain("alice", "main")
    state.close()


def test_http_composition_round_trip(loaded_config):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from pheasant.api.app import create_app
    from pheasant.api.fluid_routes import register_fluid_routes
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services import ServiceContext, kb_scope, knowledge_bases

    host = create_app(config=loaded_config)
    context = ServiceContext(config=host.state.config, state=host.state.state, searcher=None)
    identity = Identity(principal="alice@example.com", method="entra_token", roles=("Contributor",))
    token = bind_identity(identity)
    try:
        knowledge_bases.create(context, knowledge_bases.CreateRequest(name="kb-fluid-test"))
    finally:
        reset_identity(token)
    app = FastAPI()

    @app.middleware("http")
    async def identity_middleware(request: Request, call_next):
        identity_token = bind_identity(identity)
        kb_token = kb_scope.bind(request.headers.get("x-pheasant-knowledge-base"))
        try:
            return await call_next(request)
        finally:
            kb_scope.unbind(kb_token)
            reset_identity(identity_token)

    register_fluid_routes(app, services=context)
    with TestClient(app) as client:
        plan = client.post(
            "/scope-plans/union",
            json={"id": "main", "origins": ["kb-fluid-test"], "idempotency_key": "union"},
        ).json()
        assert plan["documents"]["main"] == []
        applied = client.post(
            f"/scope-plans/{plan['plan_id']}/apply",
            json={**plan["apply_body"], "preview_token": plan["token"]},
        )
        assert applied.status_code == 200
        split = client.post(
            "/scope-plans/split",
            json={
                "id": "main",
                "target_id": "folder",
                "source": "repo",
                "folder": "handbook",
                "move": True,
                "expected": 1,
                "idempotency_key": "split",
            },
        ).json()
        applied = client.post(
            f"/scope-plans/{split['plan_id']}/apply",
            json={**split["apply_body"], "preview_token": split["token"]},
        )
        assert applied.status_code == 200
        assert (
            client.post(
                f"/scope-operations/{split['plan_id']}/undo", json={"idempotency_key": "undo"}
            ).status_code
            == 200
        )
        # A request bound to a different KB cannot claim the unbound workspace's plan.
        response = client.get(
            "/scopes/main/explain",
            headers={"x-pheasant-knowledge-base": loaded_config.knowledge_base_id},
        )
        assert response.status_code == 400
        context.state.execute(
            "UPDATE knowledge_base_lifecycle SET visibility=?, owner=? WHERE kb_id=?",
            ("owner", "bob@example.com", "kb-fluid-test"),
        )
        kb_scope.invalidate()
        assert client.get("/scopes/main/explain").status_code == 400


def test_composition_limits_noop_and_stale_preview():
    from pheasant.services import fluid_ask, fluid_search

    state = StateStore()
    docs = [{"id": "a", "source": "repo", "path": "a.md", "sha256": "old"}]
    service = Fluid(state, lambda actor, kb: True, lambda actor, kb: docs)
    leaf = {"type": "leaf", "kb": "one"}
    try:
        with pytest.raises(ValueError, match="too many origins"):
            service.plan_union("alice", "large", [f"kb-{i}" for i in range(51)], 0, "large")
        many_sources = Fluid(
            state,
            lambda actor, kb: True,
            lambda actor, kb: [
                {"id": str(i), "source": f"source-{i}", "path": "a.md", "sha256": "v"}
                for i in range(257)
            ],
        )
        with pytest.raises(ValueError, match="too many sources"):
            many_sources.plan("alice", {"large": leaf}, {"large": 0}, "sources")
        plan = service.plan("alice", {"main": leaf}, {"main": 0}, "create")
        preview = service.preview("alice", plan)
        service.apply("alice", plan, preview["token"])
        with pytest.raises(ValueError, match="no changes"):
            service.plan("alice", {"main": leaf}, {"main": 1}, "noop")
        change = {"type": "union", "items": [leaf, leaf]}
        stale = service.plan("alice", {"main": change}, {"main": 1}, "stale")
        preview = service.preview("alice", stale)
        docs[0]["sha256"] = "new"
        with pytest.raises(ValueError, match="stale preview"):
            service.apply("alice", stale, preview["token"])
        assert service.explain("alice", "main")["revision"] == 1
        with pytest.raises(ValueError, match="limit"):
            fluid_search.search(service, "alice", "main", "query", 0)
        with pytest.raises(ValueError, match="limit"):
            fluid_search.search(service, "alice", "main", "query", 101)
        with pytest.raises(ValueError, match="limit"):
            fluid_ask.ask(service, "alice", "main", "query", 11)
    finally:
        state.close()


def test_exact_file_selection_rechecks_access_and_preserves_joined_paths():
    docs = [
        {"id": "a", "source": "repo", "path": "docs/a.md", "sha256": "v"},
        {"id": "a", "source": "mirror", "path": "a.md", "sha256": "v"},
        {"id": "b", "source": "repo", "path": "docs/a.md/child", "sha256": "w"},
    ]
    allowed = {"kb"}
    service = object.__new__(Fluid)
    service.authorize_kb = lambda actor, kb: kb in allowed
    service.documents = lambda actor, kb: docs
    leaf = {"type": "leaf", "kb": "kb"}
    selection = {
        "type": "files",
        "input": leaf,
        "files": [
            {"id": "a", "source": "repo", "path": "docs/a.md"},
        ],
    }

    def resolve(expr):
        return service._resolve("alice", {}, {"result": expr}, None)["documents"]["result"]

    selected = resolve(selection)
    assert len(selected) == 1 and selected[0]["permitted_paths"] == [
        {"source": "repo", "path": "docs/a.md", "sha256": "v"}
    ]
    other = {
        "type": "files",
        "input": leaf,
        "files": [
            {"id": "a", "source": "mirror", "path": "a.md"},
        ],
    }
    assert len(resolve({"type": "union", "items": [selection, other]})[0]["permitted_paths"]) == 2
    docs.pop(0)  # Lost access, even if another path to this ID remains.
    assert resolve(selection) == []
    allowed.clear()
    with pytest.raises(ValueError, match="origin unavailable"):
        resolve(selection)


@pytest.mark.parametrize(
    "selection",
    [
        {"type": "files", "input": {"type": "ref", "id": "x"}, "files": []},
        {"type": "files", "input": {"type": "leaf", "kb": "kb"}, "files": []},
        {
            "type": "files",
            "input": {"type": "leaf", "kb": "kb"},
            "files": [{"id": "a", "source": "s", "path": "../x"}],
        },
        {
            "type": "files",
            "input": {"type": "leaf", "kb": "kb"},
            "files": [{"id": "a", "source": "s", "path": "x", "chunk": "c"}],
        },
    ],
)
def test_exact_file_selection_rejects_invalid_payloads(selection):
    service = object.__new__(Fluid)
    service.authorize_kb = lambda actor, kb: True
    service.documents = lambda actor, kb: []
    with pytest.raises(ValueError):
        service._resolve("alice", {}, {"result": selection}, None)


def test_union_group_provenance_is_exact_and_survives_references():
    docs = [
        {"id": "a", "source": "repo", "path": "a.md", "sha256": "a"},
        {"id": "b", "source": "repo", "path": "b.md", "sha256": "b"},
    ]
    service = object.__new__(Fluid)
    service.authorize_kb = lambda actor, kb: True
    service.documents = lambda actor, kb: docs
    group = {
        "uid": "g1",
        "name": "Chosen",
        "kind": "manual",
        "query": "",
        "scope": "kb",
        "members": [{"origin": "kb", "id": "a", "source": "repo", "path": "a.md"}],
    }
    inner = {"type": "union", "items": [{"type": "leaf", "kb": "kb"}], "groups": [group]}
    expr = {
        "type": "union",
        "items": [{"type": "ref", "id": "inner"}, {"type": "leaf", "kb": "kb"}],
    }

    def resolve():
        return service._resolve("alice", {"inner": (1, inner)}, {"outer": expr}, None)["documents"][
            "outer"
        ]

    result = resolve()
    assert result[0]["groups"] == [{k: v for k, v in group.items() if k != "members"}]
    assert not result[1].get("groups")
    docs.pop(0)
    assert not resolve()[0].get("groups")
    group["members"][0]["path"] = "../private"
    with pytest.raises(ValueError):
        resolve()


def test_shared_builder_is_separate_from_personal_and_private_boards(loaded_config):
    from pheasant.api.app import create_app
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services import ServiceContext, fluid, kb_scope

    host = create_app(config=loaded_config)
    context = ServiceContext(config=host.state.config, state=host.state.state, searcher=None)
    token = bind_identity(Identity("shared-token", "api_token", roles=("Admin",)))
    try:
        service, owner = fluid.builder_context(context)
        operation = service.plan(owner, {"shared": {"type": "empty"}}, {"shared": 0}, "shared")
        service.apply(owner, operation, service.preview(owner, operation)["token"])
        assert service.explain(owner, "shared")["revision"] == 1
        with pytest.raises(ValueError, match="verified person"):
            fluid.from_context(context)
        with kb_scope.searching_across((loaded_config.knowledge_base_id,)):
            _, restricted = fluid.builder_context(context)
            assert restricted != owner
    finally:
        reset_identity(token)

    for method in ("entra_token", "service_token", "api_token"):
        token = bind_identity(
            Identity("shared-token" if method != "api_token" else "other", method, roles=("Admin",))
        )
        try:
            if method == "entra_token":
                service, person = fluid.builder_context(context)
                assert person != owner
                with pytest.raises(ValueError, match="unavailable"):
                    service.explain(person, "shared")
            else:
                with pytest.raises(ValueError, match="verified person"):
                    fluid.builder_context(context)
        finally:
            reset_identity(token)
