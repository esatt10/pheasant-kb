"""The composition mask is applied before ranking and checked again on delivery."""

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
                        }
                    ]
                )
                return {"revision": 1, "revisions": {}, "documents": {composition_id: docs}}

        scope = Scope()
        result = search(scope, "alice", "selection", "quartzsignal", limit=1)
        assert [row["artifact_id"] for row in result["results"]] == ["allowed"]
        assert result["results"][0]["origin"] == "demo"
        assert result["coverage"]["reduced"]
        scope.revoked = True
        with pytest.raises(ValueError, match="access or document revision changed"):
            search(scope, "alice", "selection", "quartzsignal")
        assert search(scope, "alice", "selection", "quartzsignal", origins=set())["results"] == []
    finally:
        state.close()
