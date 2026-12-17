"""Scoped entity corrections keep native mentions and enforce current ACLs."""

import pytest

from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.persistence.state_store import StateStore
from pheasant.security.authorization import PermissionDenied
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext
from pheasant.services.fluid_entities import Entities
from tests.conftest import seed_source


def test_reviewed_entity_overlay_respects_visibility_and_undo(loaded_config):
    loaded_config.security.acl_enforced = True
    state = StateStore()
    kb = loaded_config.knowledge_base_id
    seed_source(state, "demo", kb)
    seed_source(state, "foreign-kb~demo", "foreign-kb")
    acl_a = '{"allow":["user:alice@example.com"],"public":false}'
    acl_b = '{"allow":["user:bob@example.com"],"public":false}'
    for name, acl in (("d1", acl_a), ("d2", acl_a), ("hidden", acl_b)):
        state.execute(
            "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256,acl) "
            "VALUES(?,?,?,?,?,?,?)",
            (name, "demo", "document", name, name, name, acl),
        )
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256,acl) "
        "VALUES(?,?,?,?,?,?,?)",
        ("foreign", "foreign-kb~demo", "document", "f", "f", "f", acl_a),
    )
    graph = SimpleMultiDiGraph()
    for name, label in (("m1", "Alpha"), ("m2", "Beta")):
        graph.add_node(name, type="entity", label=label)
    graph.add_edge("d1", "m1", type="mentions")
    graph.add_edge("hidden", "m1", type="mentions")
    graph.add_edge("foreign", "m1", type="mentions")
    graph.add_edge("d2", "m2", type="mentions")
    graph.add_edge("m1", "c1", type="refers_to")
    graph.add_edge("m2", "c2", type="refers_to")
    context = ServiceContext(config=loaded_config, state=state, searcher=None, graph=graph)
    token = bind_identity(Identity("alice@example.com", "entra_token", roles=("Contributor",)))
    try:
        service = Entities(context, kb)
        before = service.detail("c1")
        assert before["entity"]["mentions"][0]["id"] == "m1"
        assert [c["id"] for c in before["entity"]["mentions"][0]["citations"]] == ["d1"]
        reader = bind_identity(Identity("alice@example.com", "entra_token", roles=("Reader",)))
        try:
            with pytest.raises(PermissionDenied):
                service.plan(
                    kind="merge",
                    entity_id="c1",
                    target_entity_id="c2",
                    reason="test",
                    expected_revision=0,
                    idempotency_key="denied",
                )
        finally:
            reset_identity(reader)
        args = dict(
            kind="merge",
            entity_id="c1",
            target_entity_id="c2",
            reason="same entity",
            expected_revision=0,
            idempotency_key="merge",
        )
        with pytest.raises(ValueError, match="unavailable"):
            service.plan(**args)
        state.execute("UPDATE artifacts SET acl=? WHERE id=?", (acl_a, "hidden"))
        plan = service.plan(**args)
        result = service.apply(plan["operation_id"], plan["preview_token"])
        assert result["revision"] == 1
        assert not state.rows(
            "SELECT 1 FROM pilot_entity_assignments WHERE kb_id=?", ("foreign-kb",)
        )
        merged = service.detail("c2")
        assert {m["id"] for m in merged["entity"]["mentions"]} == {"m1", "m2"}
        split = service.plan(
            kind="split",
            entity_id="c2",
            mention_ids=["m1"],
            reason="separate",
            expected_revision=1,
            idempotency_key="split",
        )
        state.execute("UPDATE artifacts SET acl=? WHERE id=?", (acl_b, "hidden"))
        with pytest.raises(ValueError):
            service.apply(split["operation_id"], split["preview_token"])
        state.execute("UPDATE artifacts SET acl=? WHERE id=?", (acl_a, "hidden"))
        result = service.apply(split["operation_id"], split["preview_token"])
        assert result["revision"] == 2
        assert (
            service.undo(split["operation_id"], expected_revision=2, reason="restore")["revision"]
            == 3
        )
        assert {m["id"] for m in service.detail("c2")["entity"]["mentions"]} == {"m1", "m2"}
        assert {e["action"] for e in service.detail("c2")["history"]} == {"apply", "undo"}
        assert graph.nodes["m1"]["label"] == "Alpha"
    finally:
        reset_identity(token)
        state.close()
