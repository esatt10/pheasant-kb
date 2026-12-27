from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.persistence import commit_fence, link_input, reconcile_outbox
from pheasant.sync import enrich_passes, link_recovery
from pheasant.sync.engine import SyncEngine
from pheasant.sync.partitions import partition_of
from pheasant.sync.queue import IndexTask
from tests.test_indexer_failover import SOURCES, _config, _snapshot


class Fleet:
    def __init__(self, tmp_path: Path) -> None:
        raw = _config(tmp_path)
        raw["sync"]["concurrency"].update(index_lanes=4, live_lanes=1)
        self.config = PheasantConfig.model_validate(raw)
        self.folder = tmp_path / "ws"
        self.syncs = SyncEngine(self.config, defer_persisted_graph_load=True)
        self.links = SyncEngine(self.config, defer_persisted_graph_load=True)
        self.kb = self.config.knowledge_base_id
        self.fences = {
            name: commit_fence.take_over(self.syncs.state, partition_of(self.kb, name), "me")
            for name in SOURCES
        }

    def sync(
        self,
        source: str,
        mode: str = "incremental",
        *,
        wrote: bool = True,
        engine: SyncEngine | None = None,
    ) -> None:
        state = self.syncs.state
        seq = commit_fence.issue(state) if wrote else commit_fence.current_seq(state)
        payload: dict[str, Any] = {}
        commit_fence.stamp(payload, self.fences[source], commit_fence.Mark(seq, seq))
        with commit_fence.adopt(payload):
            (engine or self.syncs).sync_source(source, mode)

    def owed(self, source: str) -> list[dict[str, Any]]:
        return reconcile_outbox.owed(self.syncs.state, self.kb, source)

    def link(self, source: str, engine: SyncEngine | None = None) -> str:
        last = self.owed(source)[-1]
        payload = {
            "operation": "recover_links",
            "seq": last["seq"],
            "digest": last["manifest_sha256"],
        }
        commit_fence.stamp(payload, self.fences[source], None)
        task = IndexTask(id="links", source_id=source, payload=payload)
        with commit_fence.adopt(payload):
            return link_recovery.recover(engine or self.links, task).status

    def link_all(self) -> None:
        for source in SOURCES:
            if self.owed(source):
                assert self.link(source) == "healthy"

    def write(self, name: str, text: str) -> None:
        (self.folder / name).write_text(text, encoding="utf-8")

    def add(self, name: str, text: str) -> None:
        self.write(name, (self.folder / name).read_text(encoding="utf-8") + f"\n{text}\n")


@pytest.fixture()
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fleet]:
    monkeypatch.setenv("PHEASANT_INDEPENDENT_LINKS", "1")
    found = Fleet(tmp_path)
    try:
        for source in SOURCES:
            found.sync(source, "full")
        found.link_all()
        yield found
    finally:
        found.links.close()
        found.syncs.close()


def _during(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    real, pending = enrich_passes.link, [change]

    def link(*args: Any, **kwargs: Any) -> bool:
        done = real(*args, **kwargs)
        if pending:
            pending.pop()()
        return done

    monkeypatch.setattr(enrich_passes, "link", link)


def _same_as_a_full_sync(fleet: Fleet) -> None:
    fleet.link_all()
    linked = _snapshot(fleet.links)
    for source in SOURCES:
        fleet.sync(source, "full")
    fleet.link_all()
    assert _snapshot(fleet.links) == linked


@pytest.mark.parametrize("indexer", ["the same", "another"])
def test_another_source_changing_during_a_link_run_does_not_discard_it(fleet, monkeypatch, indexer):
    fleet.add("alpha/note0.md", "See [the last one](note4.md).")
    fleet.sync("alpha")
    fresh = SyncEngine(fleet.config, defer_persisted_graph_load=True)

    def elsewhere() -> None:
        fleet.write("beta/new.md", "# Something new\n\nA page about beta alone.\n")
        fleet.sync("beta", engine=fresh if indexer == "another" else None)

    try:
        _during(monkeypatch, elsewhere)
        assert fleet.link("alpha") == "healthy"
    finally:
        fresh.close()
    assert fleet.owed("alpha") == [] and fleet.owed("beta")
    _same_as_a_full_sync(fleet)


def test_a_link_run_whose_target_was_removed_starts_again(fleet, monkeypatch):
    fleet.add("alpha/note0.md", "See [beta](extra.md).")
    fleet.write("beta/extra.md", "# Extra\n\nMore.\n")
    fleet.sync("beta")
    fleet.link("beta")
    fleet.sync("alpha")

    def removed() -> None:
        (fleet.folder / "beta" / "extra.md").unlink()
        fleet.sync("beta")

    _during(monkeypatch, removed)
    assert fleet.link("alpha") == "skipped"
    assert fleet.owed("alpha")
    dangling = fleet.syncs.state.rows(
        "SELECT source, target FROM graph_edges e WHERE NOT EXISTS ("
        "SELECT 1 FROM graph_nodes n WHERE n.kb_id=e.kb_id AND n.node_id=e.target)"
    )
    assert dangling == []
    _same_as_a_full_sync(fleet)


def test_a_sync_that_finds_nothing_new_does_not_widen_the_links_owed(fleet):
    fleet.add("alpha/note0.md", "See [the last one](note4.md).")
    fleet.sync("alpha")
    [before] = fleet.owed("alpha")
    assert before["mode"] == "incremental" and len(before["changed"]) == 1
    fleet.sync("alpha", wrote=False)
    fleet.sync("alpha")
    after = fleet.owed("alpha")
    assert {tuple(row["changed"] or ("everything",)) for row in after if row["changed"] != []} == {
        tuple(before["changed"])
    }
    assert after[0]["created_at"] == before["created_at"]
    _same_as_a_full_sync(fleet)


def test_an_edge_drawn_underneath_is_kept_and_the_retry_draws_beside_it(fleet, monkeypatch):
    fleet.add("alpha/note0.md", "See [the last one](note4.md).")
    fleet.sync("alpha")
    pair = ("file:alpha:note0.md:branch=none", "file:beta:note4.md:branch=none")

    def types() -> list[str]:
        return sorted(e[2] for e in _snapshot(fleet.links)["edges"] if e[:2] == pair)

    assert types() == []
    _during(
        monkeypatch,
        lambda: fleet.syncs.graph_store.rows.apply_delta(
            fleet.kb, edge_upserts=[(*pair, 0, {"type": "about"})]
        ),
    )
    assert fleet.link("alpha") == "skipped"
    assert types() == ["about"] and fleet.owed("alpha")
    assert fleet.link("alpha") == "healthy"
    assert types() == ["about", "references"]


def test_a_better_target_arriving_during_a_link_run_is_linked_afterwards(fleet, monkeypatch):
    fleet.add("alpha/note0.md", "See [later](later.md).")
    fleet.sync("alpha")

    def arrives() -> None:
        fleet.write("beta/later.md", "# Later\n\nIt came after.\n")
        fleet.sync("beta")

    _during(monkeypatch, arrives)
    assert fleet.link("alpha") == "healthy"
    fleet.link_all()
    wanted = ("file:alpha:note0.md:branch=none", "file:beta:later.md:branch=none", "references")
    assert wanted in _snapshot(fleet.links)["edges"]
    _same_as_a_full_sync(fleet)


def test_a_run_that_overlaps_another_finished_run_starts_again(fleet, monkeypatch):
    (fleet.folder / "gamma" / "old").mkdir()
    fleet.write("gamma/old/later.md", "plain words\n")
    fleet.sync("gamma")
    fleet.link_all()
    fleet.add("alpha/note0.md", "about alpha [next](later.md)")
    fleet.sync("alpha")
    other = SyncEngine(fleet.config, defer_persisted_graph_load=True)

    def finishes() -> None:
        fleet.write("beta/later.md", "plain words\n")
        fleet.sync("beta")
        assert fleet.link("beta", other) == "healthy"

    try:
        _during(monkeypatch, finishes)
        assert fleet.link("alpha") == "skipped"
    finally:
        other.close()
    assert fleet.link("alpha") == "healthy"
    _same_as_a_full_sync(fleet)


def test_links_and_their_completion_are_saved_together(fleet, monkeypatch):
    fleet.add("alpha/note0.md", "See [the last one](note4.md).")
    fleet.sync("alpha")
    before = _snapshot(fleet.links)

    def broken(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("the database went away")

    rows = fleet.links.graph_store.rows
    for owner, name in ((reconcile_outbox, "mark_done"), (rows, "_insert_edges")):
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, broken)
            with pytest.raises(RuntimeError, match="went away"):
                fleet.link("alpha")
        fleet.links.reload_graph()
        assert _snapshot(fleet.links) == before and fleet.owed("alpha")
    assert fleet.link("alpha") == "healthy"
    assert not fleet.owed("alpha")


@pytest.mark.parametrize("behind", [0, 5, 2**31])
def test_a_rows_age_is_read_across_a_transaction_id_wraparound(fleet, behind):
    state = fleet.syncs.state
    now = 2**33 + 3
    written = now - behind
    row = state.rows(
        f"SELECT {link_input.SINCE} AS since FROM (SELECT ?::text::xid AS xmin) held",
        (now >> 32 << 32, now >> 32 << 32, now, f"{now - 1}:{now - 1}:", str(written % 2**32)),
    )[0]
    assert row["since"] is (written >= now - 1)


def test_two_passes_owed_under_one_number_become_one_with_both_documents():
    merged = reconcile_outbox._merged
    one = {"mode": "incremental", "changed": ["a"], "manifest_sha256": "1"}
    two = {"mode": "incremental", "changed": ["b"], "manifest_sha256": "2"}
    assert merged(one, two) == {**two, "changed": ["a", "b"]}
    assert merged(one, {**two, "changed": []})["changed"] == ["a"]
    for unknown in ({**one, "changed": None}, {**one, "mode": "full"}):
        assert merged(unknown, two)["mode"] == merged(two, unknown)["mode"] == "full"
    many = {**one, "changed": [str(n) for n in range(reconcile_outbox.MAX_CHANGED)]}
    assert merged(many, two)["mode"] == "full"
