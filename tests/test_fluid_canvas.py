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
    fluid = Fluid(
        state,
        lambda actor, kb: kb in allowed,
        lambda actor, kb: docs,
        lambda actor, kb, source, document_id, path, text: True,
    )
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
        assert (
            tasks.history("task", 1, result["run_id"])["occurrences"][0]["text"]
            == "quartzsignal supported evidence"
        )
        assert tasks.list_history("task", 1)["runs"][0]["run_id"] == result["run_id"]
        receipt = tasks.receipt("task", 1, result["run_id"])
        assert receipt["question"] == "quartzsignal"
        occurrence = receipt["occurrences"][0]
        reference = {
            k: occurrence[k]
            for k in (
                "origin",
                "document_id",
                "chunk_id",
                "source",
                "path",
                "sha256",
                "chunk_sha256",
            )
        }
        reference.update(task_id="task", generation=1, run_id=result["run_id"])
        board = canvas.operate(
            "board",
            3,
            "evidence",
            {"type": "add_card", "id": "ev", "evidence": reference, "x": 3, "y": 4},
        )
        assert len(board["cards"]) == 2
        tasks.create("multi", knowledge_bases=["demo"])
        old_run = tasks.search("multi", 1, "quartzsignal")
        assert len(old_run["results"]) == 1
        extended = tasks.extend("multi", 1, 120, add_composition_ids=["base"])
        assert extended["generation"] == 2
        assert not state.rows(
            "SELECT 1 FROM fluid_evidence_versions WHERE run_id=?", (old_run["run_id"],)
        )
        assert not state.rows(
            "SELECT 1 FROM fluid_evidence_receipts WHERE run_id=?", (old_run["run_id"],)
        )
        with pytest.raises(ValueError, match="generation"):
            tasks.search("multi", 1, "quartzsignal")
        assert len(tasks.search("multi", 2, "quartzsignal")["results"]) == 1
        promotion = tasks.preview_promotion("multi", 2, "p1", "promoted")
        assert promotion["eligible_documents"] == 1
        with pytest.raises(ValueError, match="preview"):
            tasks.apply_promotion("multi", 2, "p1", "wrong")
        applied = tasks.apply_promotion("multi", 2, "p1", promotion["preview_token"])
        assert applied == tasks.apply_promotion("multi", 2, "p1", promotion["preview_token"])
        assert len(fluid.explain(actor, "promoted")["documents"]["promoted"]) == 1
        fluid.undo(actor, applied["operation_id"], "undo-promotion")
        stale_task = tasks.create("stale-task", knowledge_bases=["demo"])
        stale_promotion = tasks.preview_promotion(
            "stale-task", stale_task["generation"], "p2", "never"
        )
        allowed.clear()
        with pytest.raises(ValueError):
            tasks.apply_promotion("stale-task", 1, "p2", stale_promotion["preview_token"])
        allowed.add("demo")
        tasks.end("stale-task", 1)
        tasks.end("multi", 2)
        from pheasant.services.fluid_evidence import purge_expired

        tasks.create("expired-task", knowledge_bases=["demo"])
        expired = tasks.search("expired-task", 1, "quartzsignal")
        state.execute(
            "UPDATE fluid_tasks SET expires_at=? WHERE owner=? AND id=?",
            ("2000-01-01T00:00:00+00:00", actor, "expired-task"),
        )
        purge_expired(state)
        assert not state.rows(
            "SELECT 1 FROM fluid_evidence_versions WHERE run_id=?", (expired["run_id"],)
        )
        assert not state.rows(
            "SELECT 1 FROM fluid_evidence_receipts WHERE run_id=?", (expired["run_id"],)
        )
        assert (
            state.rows(
                "SELECT status FROM fluid_tasks WHERE owner=? AND id=?", (actor, "expired-task")
            )[0]["status"]
            == "expired"
        )
        ended = tasks.end("task", 1)
        assert ended["status"] == "ended"
        assert not state.rows(
            "SELECT 1 FROM fluid_evidence_versions WHERE run_id=?", (result["run_id"],)
        )
        assert not state.rows(
            "SELECT 1 FROM fluid_evidence_receipts WHERE run_id=?", (result["run_id"],)
        )
        assert [c["id"] for c in canvas.get_board("board")["cards"]] == ["one"]
        with pytest.raises(ValueError, match="task unavailable"):
            tasks.receipt("task", 1, result["run_id"])
        with pytest.raises(ValueError, match="task unavailable"):
            tasks.history("task", 1, result["run_id"])
        allowed.clear()
        with pytest.raises(ValueError):
            canvas.get_board("board")
    finally:
        state.close()
