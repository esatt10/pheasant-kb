import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from pheasant.security.identity import LOCAL_SESSION, Identity, bind_identity, reset_identity
from pheasant.services import knowledge_bases as kb
from pheasant.services.kb_errors import DependentsAcknowledgementRequired


def test_removal_impact_private_and_transitive():
    alice = json.dumps(["tenant", "alice", "workspace", None])
    bob = json.dumps(["tenant", "bob", "workspace", None])
    rows = [
        (alice, "direct", 1, json.dumps({"type": "leaf", "kb": "target"})),
        (alice, "indirect", 2, json.dumps({"type": "ref", "id": "direct"})),
        (bob, "secret", 1, json.dumps({"type": "leaf", "kb": "target"})),
        (bob, "unrelated", 1, json.dumps({"type": "leaf", "kb": "elsewhere"})),
    ]

    class Conn:
        def execute(self, sql):
            return SimpleNamespace(fetchall=lambda: rows)

    ctx = SimpleNamespace(state=SimpleNamespace(backend=SimpleNamespace(conn=nullcontext(Conn()))))
    token = bind_identity(Identity("Alice", LOCAL_SESSION, tenant_id="tenant"))
    try:
        with (
            patch.object(kb, "_require_pooled", return_value={}),
            patch.object(kb, "_require_manager"),
            patch("pheasant.persistence.fluid.initialize"),
            patch("pheasant.persistence.fluid.lock"),
        ):
            impact = kb.removal_impact(ctx, "target")
            assert impact == {
                "knowledge_base": "target",
                "has_dependents": True,
                "dependents": [{"id": "direct", "revision": 1}, {"id": "indirect", "revision": 2}],
                "other_dependents": True,
            }
            try:
                kb._acknowledge_dependents(ctx, "target", False)
            except DependentsAcknowledgementRequired:
                pass
            else:
                raise AssertionError("missing acknowledgement was accepted")
            kb._acknowledge_dependents(ctx, "target", True)
    finally:
        reset_identity(token)
