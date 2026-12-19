from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.question_companions import (
    cancel_job,
    get_job,
    list_current,
    list_history,
    list_jobs,
    process_job,
    reconcile,
    request_job,
    reserve_budget,
    reserve_budgets,
    revision,
)
from pheasant.persistence.state_store import StateStore


def test_companions_reconcile_and_rechunk(fresh_database):
    state = StateStore(backend=PostgresBackend(fresh_database()))
    try:
        state.execute(
            "INSERT INTO knowledge_bases(id,name,created_at,updated_at) VALUES(?,?,?,?)",
            ("kb", "kb", "now", "now"),
        )
        state.execute(
            "INSERT INTO sources(id,knowledge_base_id,name,type,path,enabled,config_json) "
            "VALUES(?,?,?,?,?,?,?)",
            ("s", "kb", "s", "file", "/", 1, "{}"),
        )
        state.execute(
            "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) "
            "VALUES(?,?,?,?,?,?)",
            ("a", "s", "file", "/doc.md", "doc.md", "hash"),
        )
        state.execute(
            "INSERT INTO chunks(id,artifact_id,source_id,chunk_index,text,text_hash) "
            "VALUES(?,?,?,?,?,?)",
            ("c", "a", "s", 0, "Timeout defaults to 5 seconds.", "h1"),
        )
        state.execute(
            "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
            ("c", "s", "a", "Timeout defaults to 5 seconds."),
        )
        # A pilot database can hold current-looking rows without a lineage.
        from pheasant.companion_rules import VERSION

        digest = state.rows("SELECT md5(?) AS value", ("c:h1:",))[0]["value"]
        state.execute(
            """INSERT INTO question_companions
               (artifact_id, content_hash, path, chunk_digest, policy_version, revision,
                status, questions_json, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "a",
                "hash",
                "doc.md",
                digest,
                VERSION,
                revision("hash", "doc.md", digest),
                "ready",
                "[]",
                "now",
            ),
        )
        assert list_current(state, ["a"])["a"]["status"] == "pending"
        assert reconcile(state) == 1
        first = list_current(state, ["a"])["a"]
        assert first["status"] == "ready"
        assert first["questions"]
        history = list_history(state, "a")
        assert [event["event_type"] for event in history] == ["observed", "published"]
        assert all("question" not in event and "path" not in event for event in history)
        assert state.rows("SELECT question_id FROM question_routes WHERE artifact_id=?", ("a",))
        job = request_job(state, ["a"], "request_more", "alice", "once")
        assert request_job(state, ["a"], "request_more", "alice", "once")["id"] == job["id"]
        assert get_job(state, job["id"], "bob") is None
        assert process_job(state)
        assert get_job(state, job["id"], "alice")["status"] == "succeeded"
        assert reserve_budget(state, "2026-12", "call-1", 3, 2)
        assert reserve_budget(state, "2026-12", "call-1", 3, 2)
        assert not reserve_budget(state, "2026-12", "call-2", 3, 2)
        assert reserve_budget(state, "2026-12", "call-2", 3, 1)
        assert not reserve_budgets(state, "batch-denied", [("tokens", 10, 3), ("cost", 1, 2)])
        assert (
            state.rows("SELECT used FROM question_companion_budgets WHERE scope=?", ("tokens",))[0][
                "used"
            ]
            == 0
        )
        assert reserve_budgets(state, "batch-ok", [("tokens", 10, 3), ("cost", 2, 2)])
        assert reserve_budgets(state, "batch-ok", [("tokens", 10, 3), ("cost", 2, 2)])
        assert (
            state.rows("SELECT used FROM question_companion_budgets WHERE scope=?", ("tokens",))[0][
                "used"
            ]
            == 3
        )
        stale = request_job(state, ["a"], "retry", "alice", "stale")
        assert reconcile(state) == 0
        state.execute(
            "UPDATE chunks SET text=?, text_hash=? WHERE id=?",
            ("Timeout defaults to 6 seconds.", "h2", "c"),
        )
        assert list_current(state, ["a"])["a"]["status"] == "pending"
        assert process_job(state)
        assert get_job(state, stale["id"], "alice")["status"] == "stale"
        # A sweep wraps after reaching the end.
        reconcile(state)
        reconcile(state)
        assert list_current(state, ["a"])["a"]["status"] == "ready"
        assert list_current(state, ["a"])["a"]["revision"] != first["revision"]
        history = list_history(state, "a")
        assert any(event["event_type"] == "superseded" for event in history)
        assert len({event["lineage_id"] for event in history}) == 1
        lineage = history[0]["lineage_id"]
        cancel = request_job(state, ["a"], "retry", "alice", "cancel")
        assert cancel_job(state, cancel["id"], "alice")
        assert not cancel_job(state, cancel["id"], "alice")
        assert any(item["status"] == "cancelled" for item in list_jobs(state, "alice"))
        assert state.delete_artifacts(["a"]) == 1
        assert not state.rows("SELECT * FROM question_routes WHERE artifact_id=?", ("a",))
        assert not state.rows(
            "SELECT * FROM question_companion_lineages WHERE artifact_id=?", ("a",)
        )
        state.execute(
            "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) "
            "VALUES(?,?,?,?,?,?)",
            ("a", "s", "file", "/doc.md", "doc.md", "new"),
        )
        state.execute(
            "INSERT INTO chunks(id,artifact_id,source_id,chunk_index,text,text_hash) "
            "VALUES(?,?,?,?,?,?)",
            ("c", "a", "s", 0, "Timeout defaults to 5 seconds.", "h3"),
        )
        state.execute(
            "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
            ("c", "s", "a", "Timeout defaults to 5 seconds."),
        )
        reconcile(state)
        assert len({event["lineage_id"] for event in list_history(state, "a")}) == 1
        assert (
            lineage
            != state.rows(
                "SELECT lineage_id FROM question_companion_lineages WHERE artifact_id=?", ("a",)
            )[0]["lineage_id"]
        )
    finally:
        state.close()


def test_request_more_resumes_past_first_chunk_window(fresh_database):
    state = StateStore(backend=PostgresBackend(fresh_database()))
    try:
        state.execute(
            "INSERT INTO knowledge_bases(id,name,created_at,updated_at) VALUES(?,?,?,?)",
            ("kb", "kb", "now", "now"),
        )
        state.execute(
            "INSERT INTO sources(id,knowledge_base_id,name,type,path,enabled,config_json) "
            "VALUES(?,?,?,?,?,?,?)",
            ("s", "kb", "s", "file", "/", 1, "{}"),
        )
        state.execute(
            "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) "
            "VALUES(?,?,?,?,?,?)",
            ("a", "s", "file", "/doc.md", "doc.md", "hash"),
        )
        with state.conn:
            for index in range(257):
                chunk_id = f"c{index:03d}"
                text = (
                    "Timeout defaults to 5 seconds.\nOther timeout defaults to 7 seconds."
                    if index == 256
                    else "No facts here."
                )
                state.conn.execute(
                    "INSERT INTO chunks(id,artifact_id,source_id,chunk_index,text,text_hash) "
                    "VALUES(?,?,?,?,?,?)",
                    (chunk_id, "a", "s", index, text, f"hash{index}"),
                )
                state.conn.execute(
                    "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
                    (chunk_id, "s", "a", text),
                )
        assert reconcile(state) == 1
        assert list_current(state, ["a"])["a"]["status"] == "budget_deferred"
        for request_key in ("first", "second"):
            job = request_job(state, ["a"], "request_more", "alice", request_key)
            assert process_job(state)
            assert get_job(state, job["id"], "alice")["status"] == "succeeded"
        current = list_current(state, ["a"])["a"]
        assert current["questions"][0]["minimal_answer"] == "5 seconds"
        from pheasant.persistence import builder_question_listing

        docs = [{"id": "a", "origin": "kb", "source": "s", "path": "doc.md", "sha256": "hash"}]
        all_first = builder_question_listing.page(state, docs, "", 1, 0)
        all_second = builder_question_listing.page(state, docs, "", 1, 1)
        assert all_first["total"] == all_second["total"] == 2
        assert all_first["rows"][0]["question"]["id"] != all_second["rows"][0]["question"]["id"]
        assert (
            builder_question_listing.page(state, docs, "", 1, 0, fingerprint_only=True)[
                "fingerprint"
            ]
            == all_first["fingerprint"]
        )
        projection = builder_question_listing.page(state, docs, "5 seconds", 1, 0)
        assert projection["total"] == 1
        assert projection["rows"][0]["question"]["minimal_answer"] == "5 seconds"
        state.execute(
            "UPDATE chunks SET text=? WHERE id=?",
            ("Timeout defaults to 9 seconds.\nOther timeout defaults to 8 seconds.", "c256"),
        )
        assert builder_question_listing.page(state, docs, "", 1, 0)["total"] == 0
        state.execute(
            "UPDATE chunks SET text=? WHERE id=?",
            ("Timeout defaults to 5 seconds.\nOther timeout defaults to 7 seconds.", "c256"),
        )
        prior = list_history(state, "a")
        cancelled = request_job(state, ["a"], "retry", "alice", "cancel-during-model")

        def cancelling_enricher(*args, **kwargs):
            assert cancel_job(state, cancelled["id"], "alice")
            return {"status": "ready", "questions": []}

        assert process_job(state, enrich=cancelling_enricher)
        assert get_job(state, cancelled["id"], "alice")["status"] == "cancelled"
        assert list_history(state, "a") == prior
    finally:
        state.close()
