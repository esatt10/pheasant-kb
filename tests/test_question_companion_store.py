from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.question_companions import list_current, reconcile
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
        assert list_current(state, ["a"])["a"]["status"] == "pending"
        assert reconcile(state) == 1
        first = list_current(state, ["a"])["a"]
        assert first["status"] == "ready"
        assert first["questions"]
        assert reconcile(state) == 0
        state.execute(
            "UPDATE chunks SET text=?, text_hash=? WHERE id=?",
            ("Timeout defaults to 6 seconds.", "h2", "c"),
        )
        assert list_current(state, ["a"])["a"]["status"] == "pending"
        # A sweep wraps after reaching the end.
        reconcile(state)
        reconcile(state)
        assert list_current(state, ["a"])["a"]["status"] == "ready"
        assert list_current(state, ["a"])["a"]["revision"] != first["revision"]
    finally:
        state.close()
