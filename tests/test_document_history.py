from __future__ import annotations

import hashlib
import json
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pheasant.persistence import document_history, time_travel, workspace_rls
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
from tests.conftest import seed_source

START = datetime(2026, 1, 1, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.minute = 0

    def tick(self) -> str:
        self.minute += 1
        return self.now()

    def now(self) -> str:
        return time_travel.stamp(START + timedelta(minutes=self.minute))


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    held = Clock()
    monkeypatch.setattr(time_travel, "now", held.now)
    return held


@pytest.fixture()
def store(_state_database: str) -> Any:
    state = StateStore(backend=PostgresBackend(_state_database, pool_size=2))
    state.migrate()
    seed_source(state)
    yield state
    state.close()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _artifact(path: str, body: str, at: str, *, kind: str = "document") -> dict[str, Any]:
    return {
        "id": f"file:demo:{path}:branch=none",
        "source_id": "demo",
        "type": kind,
        "path": f"/w/{path}",
        "relative_path": path,
        "mime_type": "text/plain",
        "size_bytes": len(body),
        "sha256": _sha(body),
        "mtime": None,
        "git_branch": None,
        "git_commit": None,
        "last_indexed_at": at,
        "status": "indexed",
        "acl": None,
    }


def _chunks(path: str, body: str) -> list[dict[str, Any]]:
    out = []
    line = 1
    for index, text in enumerate(part for part in body.split("\n") if part):
        digest = _sha(text)
        out.append(
            {
                "id": f"chunk:demo:{path}:sha256={digest}:chunk={index:04d}",
                "artifact_id": f"file:demo:{path}:branch=none",
                "source_id": "demo",
                "chunk_index": index,
                "heading_path": None,
                "start_line": line,
                "end_line": line,
                "text": text,
                "text_hash": digest,
                "summary": text,
                "token_estimate": 3,
            }
        )
        line += 1 + text.count("|")
    return out


def _write(store: StateStore, path: str, body: str, at: str, *, fresh: bool = False) -> None:
    store.replace_artifact_chunks(_artifact(path, body, at), _chunks(path, body), fresh=fresh)


def _read(store: StateStore, at: str | None) -> dict[str, list[tuple]]:
    with time_travel.bind(at):
        found: dict[str, list[tuple]] = {
            str(r["relative_path"]): [(str(r["sha256"]),)]
            for r in store.rows("SELECT relative_path, sha256 FROM artifacts")
        }
        for row in store.rows(
            "SELECT a.relative_path, c.text, c.start_line, f.text AS indexed FROM chunks c "
            "JOIN artifacts a ON a.id = c.artifact_id "
            "JOIN chunks_fts f ON f.chunk_id = c.id ORDER BY a.relative_path, c.chunk_index"
        ):
            assert row["text"] == row["indexed"]
            found[str(row["relative_path"])].append((row["text"], row["start_line"]))
    return found


def _expected(world: dict[str, str]) -> dict[str, list[tuple]]:
    return {
        path: [(_sha(body),), *((c["text"], c["start_line"]) for c in _chunks(path, body))]
        for path, body in world.items()
    }


@pytest.mark.parametrize("seed", range(6))
def test_every_past_instant_reads_exactly_what_was_indexed_then(
    store: StateStore, clock: Clock, seed: int
) -> None:
    rng = random.Random(seed)
    words = ["alpha", "beta|x", "gamma", "delta", "epsilon", "zeta|y|z", "eta"]
    paths = ["a.md", "b/c.md", "b/d.md", "e.md"]
    world: dict[str, str] = {}
    seen: list[tuple[str, dict[str, str]]] = []

    def body() -> str:
        return "\n".join(rng.choice(words) for _ in range(rng.randint(1, 5)))

    for _step in range(25):
        at = clock.tick()
        action = rng.random()
        if action < 0.55 or not world:
            path = rng.choice(paths)
            world = {**world, path: body()}
            _write(store, path, world[path], at)
        elif action < 0.7:
            path = rng.choice(sorted(world))
            world = {k: v for k, v in world.items() if k != path}
            store.delete_artifacts([f"file:demo:{path}:branch=none"], keep_history=True)
        else:
            store.delete_source_artifacts("demo")
            during = clock.minute
            assert _read(store, seen[-1][0]) == _expected(seen[-1][1])
            for path in rng.sample(paths, 2):
                if path in world and rng.random() < 0.5:
                    world = {**world, path: body()}
            if len(world) > 1 and rng.random() < 0.3:
                world = {k: v for k, v in world.items() if k != sorted(world)[0]}
            changed = seen[-1][1]
            for path in sorted(world):
                _write(store, path, world[path], clock.tick(), fresh=True)
            document_history.settle(store, "demo")
            assert during <= clock.minute
            unchanged = {p for p in world if changed.get(p) == world[p]}
            with time_travel.bind(at):
                held = {
                    str(r["relative_path"])
                    for r in store.rows("SELECT relative_path FROM artifacts")
                }
            assert unchanged <= held
        seen.append((clock.now(), dict(world)))
        assert _read(store, None) == _expected(world)

    for at, then in seen:
        assert _read(store, at) == _expected(then), at


def test_a_rebuild_of_unchanged_documents_keeps_no_second_copy(
    store: StateStore, clock: Clock
) -> None:
    for path in ("a.md", "b.md"):
        _write(store, path, "one\ntwo", clock.tick())
    first = clock.now()
    clock.tick()
    store.delete_source_artifacts("demo")
    assert store.rows("SELECT COUNT(*) AS n FROM document_versions")[0]["n"] == 2
    for path in ("a.md", "b.md"):
        _write(store, path, "one\ntwo", clock.tick(), fresh=True)
    assert document_history.settle(store, "demo") is True
    assert store.rows("SELECT COUNT(*) AS n FROM document_versions")[0]["n"] == 0
    assert store.rows("SELECT COUNT(*) AS n FROM chunk_versions")[0]["n"] == 0
    assert _read(store, first) == _expected({"a.md": "one\ntwo", "b.md": "one\ntwo"})
    assert document_history.settle(store, "demo") is False


def test_an_edit_keeps_only_the_passages_it_replaced(store: StateStore, clock: Clock) -> None:
    _write(store, "a.md", "one\ntwo\nthree", clock.tick())
    _write(store, "a.md", "one\n2\nthree", clock.tick())
    kept = [r["text"] for r in store.rows("SELECT text FROM chunk_versions")]
    assert kept == ["two"]


def test_past_text_is_searchable_and_the_latest_search_never_sees_it(
    store: StateStore, clock: Clock
) -> None:
    from pheasant.search.text_store import SearchStore

    _write(store, "price.md", "the plan costs nineteen dollars", clock.tick())
    then = clock.now()
    _write(store, "price.md", "the plan costs twentynine dollars", clock.tick())
    search = SearchStore(store)
    assert search.search("nineteen") == []
    with time_travel.bind(then):
        hits = search.search("nineteen")
        assert [h["relative_path"] for h in hits] == ["price.md"]
        assert "nineteen" in hits[0]["summary"]
        assert search.search("twentynine") == []


def test_a_past_version_follows_the_sharing_in_force_now(store: StateStore, clock: Clock) -> None:
    _write(store, "a.md", "one", clock.tick())
    then = clock.now()
    _write(store, "a.md", "two", clock.tick())
    tightened = json.dumps({"readers": ["ana@example.com"], "public": False})
    store.execute("UPDATE artifacts SET acl=?", (tightened,))
    artifact_id = "file:demo:a.md:branch=none"
    with time_travel.bind(then):
        assert store.artifact_acls([artifact_id]) == {artifact_id: tightened}


def test_removing_a_document_on_purpose_removes_its_history(
    store: StateStore, clock: Clock
) -> None:
    _write(store, "a.md", "one", clock.tick())
    then = clock.now()
    _write(store, "a.md", "two", clock.tick())
    store.delete_artifacts(["file:demo:a.md:branch=none"])
    assert _read(store, then) == {}
    assert store.rows("SELECT COUNT(*) AS n FROM chunk_versions")[0]["n"] == 0


def test_an_archived_document_is_hidden_at_every_instant(store: StateStore, clock: Clock) -> None:
    from pheasant.persistence import archive

    _write(store, "a.md", "one", clock.tick())
    then = clock.now()
    _write(store, "a.md", "two", clock.tick())
    archive.add(
        store,
        source_id="demo",
        relative_path="a.md",
        artifact_id=None,
        kind="archived",
        now=clock.now(),
    )
    assert _read(store, then) == {}


def test_memory_records_keep_their_own_validity_and_no_versions(
    store: StateStore, clock: Clock
) -> None:
    at = clock.tick()
    store.replace_artifact_chunks(
        _artifact("m.md", "one", at, kind="memory_record"), _chunks("m.md", "one")
    )
    store.replace_artifact_chunks(
        _artifact("m.md", "two", clock.tick(), kind="memory_record"), _chunks("m.md", "two")
    )
    assert store.rows("SELECT COUNT(*) AS n FROM document_versions")[0]["n"] == 0
    assert _read(store, at) == _expected({"m.md": "two"})


def test_pruning_forgets_only_what_ended_before_the_cutoff(store: StateStore, clock: Clock) -> None:
    _write(store, "a.md", "one", clock.tick())
    _write(store, "a.md", "two", clock.tick())
    cutoff = clock.now()
    second = clock.now()
    clock.tick()
    _write(store, "a.md", "three", clock.tick())
    assert document_history.prune(store, time_travel.stamp(START + timedelta(minutes=3))) == 1
    assert cutoff == second
    assert _read(store, second) == _expected({"a.md": "two"})
    assert _read(store, time_travel.stamp(START + timedelta(minutes=1))) == {}


def test_history_off_keeps_nothing(store: StateStore, clock: Clock) -> None:
    store.keep_history = False
    _write(store, "a.md", "one", clock.tick())
    _write(store, "a.md", "two", clock.tick())
    store.delete_source_artifacts("demo")
    assert store.rows("SELECT COUNT(*) AS n FROM document_versions")[0]["n"] == 0
    assert store.rows("SELECT COUNT(*) AS n FROM chunk_versions")[0]["n"] == 0


def test_the_views_have_the_columns_of_the_tables_they_stand_in_for(store: StateStore) -> None:
    for table in ("artifacts", "chunks", "chunks_fts", "symbols", "artifact_terms"):
        rows = store.rows(
            "SELECT n.nspname AS schema, string_agg(a.attname || ' ' || "
            "format_type(a.atttypid, a.atttypmod), ',' ORDER BY a.attnum) AS columns "
            "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relname = ? "
            "AND a.attnum > 0 AND NOT a.attisdropped GROUP BY n.nspname",
            (table,),
        )
        layouts = {str(r["schema"]): str(r["columns"]) for r in rows}
        assert set(layouts) == {"public", time_travel.SCHEMA_NAME}
        assert layouts["public"] == layouts[time_travel.SCHEMA_NAME]


def test_a_tables_compression_is_not_read_from_a_namesake_in_another_schema(
    store: StateStore,
) -> None:
    store.conn.execute(f"CREATE TABLE {time_travel.SCHEMA_NAME}.elsewhere (text TEXT)")
    store.conn.execute(
        f"ALTER TABLE {time_travel.SCHEMA_NAME}.elsewhere ALTER COLUMN text SET COMPRESSION pglz"
    )
    store.conn.commit()
    assert workspace_rls._compression(store, "elsewhere") == ""


def test_one_prepared_statement_serves_the_latest_and_the_past(
    store: StateStore, clock: Clock
) -> None:
    _write(store, "a.md", "one", clock.tick())
    then = clock.now()
    _write(store, "a.md", "two", clock.tick())
    sql = "SELECT * FROM artifacts WHERE relative_path=?"
    for _ in range(8):
        assert store.rows(sql, ("a.md",))[0]["sha256"] == _sha("two")
        with time_travel.bind(then):
            assert store.rows(sql, ("a.md",))[0]["sha256"] == _sha("one")


@pytest.mark.parametrize("value", ["tomorrow", "2026-13-01", "2999-01-01", "2999-01-01T00:00:00Z"])
def test_an_instant_that_cannot_be_read_is_refused(value: str) -> None:
    with pytest.raises(time_travel.InvalidInstant):
        time_travel.parse(value)


def test_a_date_is_the_end_of_that_day_and_an_offset_is_honoured() -> None:
    assert time_travel.parse("2026-01-02") == "2026-01-02T23:59:59Z"
    assert time_travel.parse("2026-01-02T10:00:00-05:00") == "2026-01-02T15:00:00Z"
    assert time_travel.parse("") is None


def test_the_views_follow_a_table_that_was_replaced(store: StateStore, clock: Clock) -> None:
    _write(store, "a.md", "alpha", clock.tick())
    then = clock.now()
    _write(store, "a.md", "beta", clock.tick())
    store.conn.execute("ALTER TABLE chunks_fts RENAME TO chunks_fts_before")
    store.conn.execute("CREATE TABLE chunks_fts (LIKE chunks_fts_before INCLUDING ALL)")
    held = [c for c in store.backend.table_columns("chunks_fts") if c != "search_vector"]
    store.conn.execute(
        f"INSERT INTO chunks_fts({', '.join(held)}) SELECT {', '.join(held)} FROM chunks_fts_before"
    )
    store.conn.execute("TRUNCATE chunks_fts_before")
    store.conn.commit()
    document_history.migrate(store)
    clock.tick()
    assert _read(store, then) == _expected({"a.md": "alpha"})
    assert _read(store, clock.now()) == _expected({"a.md": "beta"})
