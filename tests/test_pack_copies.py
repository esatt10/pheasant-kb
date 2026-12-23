from __future__ import annotations

import shutil

import pytest

from pheasant.persistence import pack_tables
from pheasant.search import fusion
from tests.test_packs import FILES, Region, region  # noqa: F401


def _copy(region: Region) -> str:  # noqa: F811
    kb = region.kb("ceramics")
    region.folder(kb, "docs", FILES)
    _result, data = region.export(kb)
    return region.open(region.inspect(data)["digest"])["knowledge_base"]


def _paths(region: Region, source: str) -> set[str]:  # noqa: F811
    rows = region.state.rows("SELECT relative_path FROM artifacts WHERE source_id=?", (source,))
    return {str(row["relative_path"]) for row in rows}


def _call(region: Region, method: str, path: str, kb: str, status: int = 200, **kw):  # noqa: F811
    return region.call(method, path, status, headers={"x-pheasant-knowledge-base": kb}, **kw)


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_an_attached_source_removes_nothing_without_a_yes(region: Region, mode: str) -> None:  # noqa: F811
    copy = _copy(region)
    source = f"{copy}~docs"
    told = region.call("GET", f"/knowledge-bases/{copy}")["portability"]["parts"][0]["copy"]
    assert told["status"] == "detached" and told["next"]
    before = _paths(region, source)
    here = region.tmp / "ws" / "here"
    shutil.copytree(region.tmp / "ws" / "ceramics" / "docs", here)
    gone = sorted(before)[0]
    (here / gone).unlink()
    refused = _call(region, "POST", f"/sources/{source}/attach", copy, 422, json={})
    assert "path" in refused["detail"]
    _call(region, "POST", f"/sources/{source}/attach", copy, json={"path": str(here)})
    region.engine.sync_source(source, mode)
    assert _paths(region, source) == before
    told = region.call("GET", f"/knowledge-bases/{copy}")["portability"]["parts"][0]["copy"]
    assert told["status"] == "needs review"
    assert told["review"]["examples"] == [gone] and told["from_pack"]
    done = _call(region, "POST", f"/sources/{source}/attach/confirm", copy)
    assert done["status"] == "attached"
    assert _paths(region, source) == before - {gone}


def test_partial_meaning_search_is_said_with_the_results(region: Region) -> None:  # noqa: F811
    copy = _copy(region)
    asked = {"query": "zirconia shelf", "mode": "hybrid"}
    assert "coverage" not in _call(region, "POST", "/search", copy, json=asked)
    region.state.execute("UPDATE opened_packs SET status='catching_up' WHERE kb_id=?", (copy,))
    pack_tables.forget_partial()
    found = _call(region, "POST", "/search", copy, json=asked)["coverage"]
    assert found["meaning"] == "partial" and found["keyword"] == "full"
    assert found["parts"][0]["knowledge_base"] == copy
    batch = _call(region, "POST", "/search/batch", copy, json={"queries": ["kiln", "shelf"]})
    assert batch["coverage"] == found
    wide = region.call(
        "POST", "/search", json={"query": "kiln", "knowledge_bases": ["ceramics", copy]}
    )
    assert [p["knowledge_base"] for p in wide["coverage"]["parts"]] == [copy]


def test_a_part_without_vectors_is_not_ranked_down_for_it() -> None:
    def merged(unmeant: bool) -> list[str]:
        text = [fusion.Candidate("new", "new", unmeant=unmeant), fusion.Candidate("old", "old")]
        vector = [fusion.Candidate("old", "old")]
        found = fusion.fuse({"text": text, "vector": vector}, max_results=5)
        return [item.key for item in found.selected]

    assert merged(False) == ["old", "new"]
    assert merged(True) == ["new", "old"]
