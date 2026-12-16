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
