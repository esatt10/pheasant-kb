"""A private board and task keep their scope through revisions and end."""

import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.services.fluid import Fluid
from pheasant.services.fluid_canvas import Canvas, Tasks
from tests.conftest import seed_source


def test_board_revision_task_search_and_tombstone():
    state = StateStore()
    seed_source(state)
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) VALUES(?,?,?,?,?,?)",
        ("a", "demo", "document", "a.md", "a.md", "v1"),
    )
    state.execute(
        "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
        ("c", "demo", "a", "quartzsignal supported evidence"),
    )
    docs = [{"id": "a", "source": "demo", "path": "a.md", "sha256": "v1"}]
    allowed = {"demo"}
    fluid = Fluid(state, lambda actor, kb: kb in allowed, lambda actor, kb: docs)
    actor = "alice"
    try:
        plan = fluid.plan(actor, {"base": {"type": "leaf", "kb": "demo"}}, {"base": 0}, "base")
        preview = fluid.preview(actor, plan)
        fluid.apply(actor, plan, preview["token"])
        canvas = Canvas(fluid, actor)
        assert canvas.create_board("board")["revision"] == 0
        action = {"type": "add_card", "id": "one", "composition_id": "base", "x": 1, "y": 2}
        one = canvas.operate("board", 0, "one", action)
        assert canvas.operate("board", 0, "one", action) == one
        with pytest.raises(ValueError, match="revision conflict"):
            canvas.operate("board", 0, "stale", {"type": "select", "ids": ["one"]})
        moved = canvas.operate(
            "board", 1, "move", {"type": "move_card", "id": "one", "x": 4, "y": 5}
        )
        assert moved["cards"][0]["x"] == 4
        undone = canvas.operate("board", 2, "undo", {"type": "undo", "target_operation_id": "move"})
        assert undone["revision"] == 3 and undone["cards"][0]["x"] == 1
        tasks = Tasks(fluid, actor)
        task = tasks.create("task", "base")
        result = tasks.search("task", task["generation"], "quartzsignal")
        assert result["results"][0]["artifact_id"] == "a"
        assert tasks.receipt("task", 1, result["run_id"])["question"] == "quartzsignal"
        ended = tasks.end("task", 1)
        assert ended["status"] == "ended"
        with pytest.raises(ValueError, match="task unavailable"):
            tasks.receipt("task", 1, result["run_id"])
        allowed.clear()
        with pytest.raises(ValueError):
            canvas.get_board("board")
    finally:
        state.close()
