from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from pheasant.packs import EXTENSION, records
from pheasant.persistence import pack_tables
from pheasant.services import pack_follow, pack_publish, pack_updates
from pheasant.sync import pack_switch
from tests.test_packs import Region, region  # noqa: F401

DOCS = {
    "kiln.md": "# Kiln\n\nThe zirconia shelf cools for nine hours.\n",
    "glaze.md": "# Glaze\n\nCobalt glaze is mixed at dawn.\n",
    "burner.md": "# Burner\n\nThe burner nozzle is brass.\n",
}


def _word(seed: str) -> str:
    return (
        hashlib.sha256(seed.encode())
        .hexdigest()[:9]
        .translate(str.maketrans("0123456789", "ghijklmnop"))
    )


OTHERS = {
    f"page{n}.md": f"# Page {n}\n\n"
    + "\n\n".join(" ".join(_word(f"{n}/{p}/{w}") for w in range(60)) for p in range(8))
    for n in range(12)
}


class Publisher:
    def __init__(self, region: Region, files: dict[str, str] | None = None) -> None:  # noqa: F811
        self.region = region
        self.kb = region.kb("ceramics")
        self.source = region.folder(self.kb, "docs", files or DOCS)
        self.path = region.tmp / "ws" / self.kb / "docs"

    def write(self, name: str, text: str | None) -> None:
        target = self.path / name
        if text is None:
            target.unlink()
        else:
            target.write_bytes(text.encode("utf-8"))
        self.region.engine.sync_source(self.source)

    def publish(self, **body: Any) -> dict[str, Any]:
        started = self.region.call("POST", f"/knowledge-bases/{self.kb}/publish", json=body)
        return self.region.job(started["job_id"])["result"]

    @property
    def series(self) -> str:
        return self.region.state.rows("SELECT series FROM pack_series WHERE kb_id=?", (self.kb,))[
            0
        ]["series"]

    @property
    def channel(self) -> Path:
        return pack_publish.channel_folder(self.region.services, self.series)


def follow(region: Region, digest: str, mode: str = "subscribe", **body: Any) -> str:  # noqa: F811
    return region.open(digest, mode=mode, **body)["knowledge_base"]


def state(region: Region, kb: str) -> dict[str, Any]:  # noqa: F811
    return region.call("GET", f"/knowledge-bases/{kb}/versions")["opened"]


def first_hit(region: Region, kb: str, query: str) -> str:  # noqa: F811
    return json.dumps(region.search(kb, query)[0])


def act(region: Region, kb: str, action: str, **body: Any) -> dict[str, Any]:  # noqa: F811
    done = region.call("POST", f"/knowledge-bases/{kb}/versions", json={"action": action, **body})
    return region.job(done["job_id"]) if done.get("job_id") else done


def paths(region: Region, kb: str) -> set[str]:  # noqa: F811
    return {
        str(row["relative_path"])
        for row in region.state.rows(
            "SELECT relative_path FROM artifacts WHERE source_id LIKE ?", (f"{kb}~%",)
        )
    }


def edges(region: Region, kb: str) -> dict[str, int]:  # noqa: F811
    return {
        row["type"]: row["n"]
        for row in region.state.rows(
            "SELECT type, COUNT(*) AS n FROM graph_edges WHERE source_id=? GROUP BY type",
            (f"{kb}~docs",),
        )
    }


@pytest.fixture
def feed(region: Region, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    fetched: list[str] = []
    held: dict[str, Any] = {"root": None, "down": False, "fetched": fetched}

    def download(url: str, target: Path, limit: int, tell: Any = None) -> None:
        if held["down"]:
            from pheasant.packs.faults import Unreachable

            raise Unreachable("packs.example.com could not be reached")
        name = url.rsplit("/", 1)[1]
        fetched.append(name)
        shutil.copyfile(held["root"] / name, target)
        assert target.stat().st_size <= limit
        if tell is not None:
            tell(target.stat().st_size)

    monkeypatch.setattr(pack_updates, "download", download)
    return held


def test_an_update_sends_what_changed_and_switches_in_one_step(region: Region) -> None:  # noqa: F811
    maker = Publisher(region, {**DOCS, **OTHERS})
    first = maker.publish()
    assert first["published"]["version"] == 1
    kb = follow(region, first["digest"], updates="manual")
    assert state(region, kb)["status"] == "ready"

    maker.write("kiln.md", "# Kiln\n\nThe zirconia shelf cools for eleven hours.\n")
    maker.write("glaze.md", None)
    maker.write("clay.md", "# Clay\n\nPorcelain arrives wet.\n")
    second = maker.publish()
    assert second["published"]["version"] == 2
    assert second["update_bytes"] < second["bytes"]

    act(region, kb, "check")
    waiting = state(region, kb)
    assert waiting["status"] == "update ready" and waiting["latest_version"] == 2
    assert "nine hours" in first_hit(region, kb, "zirconia shelf")

    done = act(region, kb, "update")["result"]
    assert done["version"] == 2 and done["status"] == "ready"
    assert "eleven hours" in first_hit(region, kb, "zirconia shelf")
    assert paths(region, kb) == paths(region, maker.kb)
    assert edges(region, kb) == edges(region, maker.kb)
    assert region.search(kb, "porcelain wet", "vector")[0]["relative_path"] == "clay.md"

    fresh = follow(region, second["digest"], again=True, name="fresh", mode="copy")
    assert edges(region, fresh) == edges(region, kb)

    back = act(region, kb, "rollback")["result"]
    assert back["version"] == 1
    assert "nine hours" in first_hit(region, kb, "zirconia shelf")
    assert "glaze.md" in paths(region, kb) and "clay.md" not in paths(region, kb)
    assert state(region, kb)["status"] == "ready", "a version stepped back from is not offered"


def test_nothing_changed_makes_no_version(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    maker.publish()
    assert maker.publish()["unchanged"]
    assert region.state.rows("SELECT COUNT(*) AS n FROM pack_releases")[0]["n"] == 1


def test_missed_versions_arrive_in_order_or_whole(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    kb = follow(region, maker.publish()["digest"], updates="manual")
    for hours in ("ten", "twelve"):
        maker.write("kiln.md", f"# Kiln\n\nThe zirconia shelf cools for {hours} hours.\n")
        maker.publish()
    act(region, kb, "update")
    assert state(region, kb)["version"] == 3
    assert "twelve" in first_hit(region, kb, "zirconia shelf")
    assert paths(region, kb) == set(DOCS)


def test_the_plan_prefers_the_smaller_way() -> None:
    def step(base: str, digest: str, size: int, version: int) -> dict[str, Any]:
        return {"base": base, "digest": digest, "file": f"d{version}", "bytes": size} | {
            "version": version
        }

    latest = {
        "digest": "c",
        "version": 3,
        "full": {"file": "c", "bytes": 100},
        "deltas": [step("a", "b", 10, 2), step("b", "c", 10, 3)],
    }
    assert [s["file"] for s in pack_updates.plan("a", latest)] == ["d2", "d3"]
    assert [s["file"] for s in pack_updates.plan("gone", latest)] == ["c"]
    latest["deltas"][0]["bytes"] = 95
    assert [s["file"] for s in pack_updates.plan("a", latest)] == ["c"]


def test_a_failed_switch_leaves_the_old_version_answering(
    region: Region,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    maker = Publisher(region)
    kb = follow(region, maker.publish()["digest"], updates="manual")
    before = (paths(region, kb), edges(region, kb))
    maker.write("kiln.md", "# Kiln\n\nThe zirconia shelf cools for eleven hours.\n")
    maker.write("glaze.md", None)
    maker.publish()

    real = pack_switch._flag

    def stop(*args: Any) -> None:
        raise RuntimeError("the power went out")

    monkeypatch.setattr(pack_switch, "_flag", stop)
    started = region.call("POST", f"/knowledge-bases/{kb}/versions", json={"action": "update"})
    region.job(started["job_id"], "failed")
    assert (paths(region, kb), edges(region, kb)) == before
    assert "nine hours" in first_hit(region, kb, "zirconia shelf")
    assert state(region, kb)["status"] == "update waiting"
    assert state(region, kb)["version"] == 1

    monkeypatch.setattr(pack_switch, "_flag", real)
    region.state.execute(
        "UPDATE opened_packs SET detail_json=replace(detail_json, ?, ?) WHERE kb_id=?",
        ('"failed": {"at": "20', '"failed": {"at": "19', kb),
    )
    pack_tables.forget_partial()
    pack_updates.beat(region.services, region.app.state.jobs)
    assert state(region, kb)["version"] == 2
    assert "eleven hours" in first_hit(region, kb, "zirconia shelf")


def test_a_redaction_reaches_every_kept_version(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    kb = follow(region, maker.publish()["digest"], updates="manual")
    maker.write("kiln.md", "# Kiln\n\nThe zirconia shelf cools for eleven hours.\n")
    maker.publish()
    act(region, kb, "update")
    region.state.execute(
        "INSERT INTO source_guides(kb_id, source_name, generation, guide_json, built_at) "
        "VALUES(?,?,?,?,?)",
        (kb, f"{kb}~docs", "x", '{"headings": ["Cobalt glaze"]}', "2026-01-01"),
    )

    region.call(
        "POST",
        f"/knowledge-bases/{maker.kb}/redact",
        json={"source": maker.source, "documents": ["glaze.md"], "reason": "asked to"},
        headers={"x-pheasant-knowledge-base": maker.kb},
    )
    assert region.state.rows("SELECT MAX(version) AS v FROM pack_releases")[0]["v"] == 3
    pack_updates._check(region.services, kb)
    pack_updates.beat(region.services, region.app.state.jobs)

    assert state(region, kb)["version"] == 2, "it is applied although updates are by hand"
    assert "glaze.md" not in paths(region, kb)
    assert not region.search(kb, "cobalt dawn")
    act(region, kb, "rollback")
    assert "glaze.md" not in paths(region, kb) and not region.search(kb, "cobalt dawn")

    where = region.tmp / "exports" / "packs"
    import duckdb

    for file in where.rglob("chunks.parquet"):
        found = duckdb.sql(f"SELECT COUNT(*) FROM '{file.as_posix()}' WHERE text ILIKE '%cobalt%'")
        assert found.fetchall() == [(0,)], file
    names = {path.name.removesuffix(EXTENSION) for path in where.rglob(f"*{EXTENSION}")}
    old = region.state.rows("SELECT digest, delta_digest FROM pack_releases WHERE version<3")
    assert not names & {row[c] for row in old for c in ("digest", "delta_digest")}
    for table, column in (("chunks", "text"), ("source_guides", "guide_json")):
        rows = region.state.rows(f"SELECT {column} AS held FROM {table}")
        assert not [row for row in rows if "obalt" in str(row["held"])], table


def test_a_mount_is_read_only_and_shared_once(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    digest = maker.publish()["digest"]
    kb = follow(region, digest, "mount")
    again = region.call(
        "POST", "/knowledge-bases/packs/open", json={"pack": digest, "mode": "mount"}
    )
    assert again["already_open"] == kb and "job_id" not in again
    headers = {"x-pheasant-knowledge-base": kb}
    for method, path, body in (
        ("POST", "/documents/archive", {"documents": ["kiln.md"]}),
        ("DELETE", f"/sources/{kb}~docs", None),
        ("POST", "/sources", {"name": "more", "type": "document_folder", "path": str(maker.path)}),
    ):
        refused = region.call(method, path, 409, json=body, headers=headers)
        assert "READ_ONLY_PACK" in json.dumps(refused), path
    assert paths(region, kb) == set(DOCS)
    assert region.call(
        "POST",
        "/artifacts",
        json={"title": "My note", "kind": "report", "markdown": "I kept this."},
        headers=headers,
    )


def test_a_note_whose_source_changed_says_so(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    kb = follow(region, maker.publish()["digest"], updates="manual")
    region.state.execute(
        "INSERT INTO saved_artifacts(id, kb_id, owner, kind, title, payload_json, created_at, "
        "updated_at) VALUES('n1',?,'me','report','Cooling',?,'2026-01-01','2026-01-01')",
        (
            kb,
            json.dumps({"citations": [{"source": f"{kb}~docs", "path": "kiln.md", "n": 1}]}),
        ),
    )
    maker.write("kiln.md", "# Kiln\n\nThe zirconia shelf cools for eleven hours.\n")
    maker.publish()
    act(region, kb, "update")
    seen = state(region, kb)
    assert seen["status"] == "needs review"
    assert [(f["item"], f["reason"]) for f in seen["needs_review"]] == [("n1", "changed")]
    act(region, kb, "keep_note", item="n1")
    assert state(region, kb)["status"] == "ready"


def test_an_update_that_answers_worse_is_held(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    kb = follow(region, maker.publish()["digest"], updates="manual")
    region.call(
        "PATCH",
        f"/knowledge-bases/{kb}/versions",
        json={"questions": [{"question": "cobalt glaze", "expect": ["glaze.md"]}]},
    )
    maker.write("glaze.md", None)
    maker.publish()
    act(region, kb, "update")
    seen = state(region, kb)
    assert seen["status"] == "update held" and seen["version"] == 1
    assert region.search(kb, "cobalt glaze")
    act(region, kb, "update", accept_worse=True)
    assert state(region, kb)["version"] == 2 and not region.search(kb, "cobalt dawn")


def test_a_locked_subscription_closes_and_opens_again(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    first = maker.publish(ends_at="2030-01-01", at_end="lock")
    kb = follow(region, first["digest"], updates="manual")

    def ends(day: str) -> None:
        row = region.state.rows("SELECT settings_json FROM pack_series")[0]
        held = {**json.loads(row["settings_json"]), "ends_at": day}
        region.state.execute("UPDATE pack_series SET settings_json=?", (json.dumps(held),))
        pack_follow.save(region.services, kb, tried_at=None)

    ends((pack_follow.today()).isoformat())
    pack_updates.beat(region.services, region.app.state.jobs)
    seen = state(region, kb)
    assert seen["status"] == "ended" and not paths(region, kb)
    assert not region.search(kb, "zirconia shelf")
    refused = region.call("POST", f"/knowledge-bases/{kb}/versions", 403, json={"action": "update"})
    assert "GRANT_ENDED" in json.dumps(refused)

    ends("2031-01-01")
    pack_updates.beat(region.services, region.app.state.jobs)
    for job in region.call("GET", "/jobs")["jobs"]:
        region.job(job["id"])
    assert paths(region, kb) == set(DOCS) and state(region, kb)["status"] == "ready"


def test_a_static_folder_is_enough_and_offline_keeps_answering(
    region: Region,  # noqa: F811
    feed: dict[str, Any],
) -> None:
    maker = Publisher(region)
    first = maker.publish()
    feed["root"] = maker.channel
    kb = follow(
        region, first["digest"], updates="auto", feed="https://packs.example.com/k/latest.json"
    )
    assert state(region, kb)["feed"] == "https"
    maker.write("kiln.md", "# Kiln\n\nThe zirconia shelf cools for eleven hours.\n")
    maker.publish()

    feed["down"] = True
    pack_updates._check(region.services, kb)
    assert state(region, kb)["problem"]["code"] == "PACK_FEED_UNREACHABLE"
    assert region.search(kb, "zirconia shelf")
    pack_follow.save(region.services, kb, checked_at="2026-01-01T00:00:00+00:00")
    assert state(region, kb)["status"] == "stale"

    feed["down"] = False
    pack_follow.save(region.services, kb, tried_at=None)
    pack_updates.beat(region.services, region.app.state.jobs)
    for job in region.call("GET", "/jobs")["jobs"]:
        region.job(job["id"])
    assert state(region, kb)["version"] == 2 and state(region, kb)["problem"] is None
    assert feed["fetched"][0] == records.LATEST and len(feed["fetched"]) == 2


def test_a_new_key_needs_the_old_ones_word(region: Region, feed: dict[str, Any]) -> None:  # noqa: F811
    maker = Publisher(region)
    recovery = region.call("POST", "/knowledge-bases/packs/keys/recovery")["recovery_key"]
    region.call("POST", "/knowledge-bases/packs/keys/recovery", 422)
    first = maker.publish()
    feed["root"] = maker.channel
    kb = follow(region, first["digest"], updates="manual", feed="https://p.example.com/latest.json")
    assert recovery not in json.dumps(
        [dict(r) for r in region.state.rows("SELECT * FROM pack_keys")]
    )

    region.call("POST", "/knowledge-bases/packs/keys/rotate", json={})
    act(region, kb, "check")
    assert state(region, kb)["problem"] is None

    region.call(
        "POST",
        "/knowledge-bases/packs/keys/rotate",
        json={"withdraw": True, "recovery_key": recovery},
    )
    act(region, kb, "check")
    assert state(region, kb)["problem"] is None, "the recovery key named in the pack vouches"

    region.call("POST", "/knowledge-bases/packs/keys/rotate", json={"withdraw": True})
    region.state.execute("UPDATE pack_keys SET public_key='AAAA' WHERE kind='nobody'")
    held = region.state.rows("SELECT public_key, sealed FROM pack_keys WHERE kind='signing'")[0]
    region.state.execute("DELETE FROM pack_keys WHERE kind='signing'")
    act(region, kb, "check")
    seen = state(region, kb)
    assert seen["problem"]["code"] == "PACK_KEY_WITHDRAWN" and seen["status"] == "key withdrawn"
    assert region.search(kb, "zirconia shelf"), "what it has keeps answering"
    maker.write("kiln.md", "# Kiln\n\nThe zirconia shelf cools for eleven hours.\n")
    assert held["sealed"]


def test_a_pack_can_keep_its_own_model(region: Region) -> None:  # noqa: F811
    from pheasant.config.models import EmbeddingModelSettings

    maker = Publisher(region)
    first = maker.publish()
    region.config.models.embeddings = [
        EmbeddingModelSettings(
            id="theirs",
            provider="stub",
            model=region.config.search.embeddings.model,
            dimensions=64,
        )
    ]
    kb = follow(region, first["digest"], index="pack", updates="manual")
    assert state(region, kb)["index"] == "pack" and state(region, kb)["status"] == "ready"
    held = region.state.rows("SELECT id FROM chunks WHERE source_id=?", (f"{kb}~docs",))
    assert not region.engine.vectors.store.existing_ids([str(r["id"]) for r in held])
    assert region.search(kb, "zirconia shelf", "vector")[0]["relative_path"] == "kiln.md"
    region.engine.rebuild_vectors()
    region.engine.heal_vectors(f"{kb}~docs")
    assert not region.engine.vectors.store.existing_ids([str(r["id"]) for r in held])

    maker.write("clay.md", "# Clay\n\nPorcelain arrives wet.\n")
    maker.publish()
    act(region, kb, "update")
    assert region.search(kb, "porcelain wet", "vector")[0]["relative_path"] == "clay.md"


def test_a_redaction_passes_on_with_the_pack_through_each_holder(region: Region) -> None:  # noqa: F811
    maker = Publisher(region)
    first = maker.publish(onward=True, licence="CC BY 4.0")["digest"]
    second = follow(region, first, visibility="everyone")
    started = region.call("POST", f"/knowledge-bases/{second}/publish", json={"onward": True})
    passed = region.job(started["job_id"])["result"]
    third = follow(region, passed["digest"])
    config = region.state.rows("SELECT config_json FROM sources WHERE name=?", (f"{third}~docs",))
    assert "CC BY 4.0" in config[0]["config_json"]
    assert region.search(third, "cobalt dawn")

    region.call(
        "POST",
        f"/knowledge-bases/{maker.kb}/redact",
        json={"source": maker.source, "documents": ["glaze.md"]},
    )
    for kb in (second, third):
        pack_updates._check(region.services, kb)
        pack_updates.beat(region.services, region.app.state.jobs)
        assert "glaze.md" not in paths(region, kb) and not region.search(kb, "cobalt dawn")


def test_two_companies_never_share_a_stored_pack(region: Region) -> None:  # noqa: F811
    digest = Publisher(region).publish()["digest"]
    first = follow(region, digest, "mount")
    place = region.state.rows("SELECT config_json FROM sources WHERE name=?", (f"{first}~docs",))[
        0
    ]["config_json"]
    from pheasant.packs import connector

    mine = connector.stored_file("one", digest)
    assert connector.stored_file("two", digest) != mine
    assert connector.stored_file("two", digest) not in place


def test_the_agent_action_does_what_the_route_does(region: Region) -> None:  # noqa: F811
    from pheasant.services import pack_versions
    from pheasant.services.errors import InvalidRequest

    maker = Publisher(region)
    kb = follow(region, maker.publish()["digest"], updates="manual")
    maker.write("kiln.md", "# Kiln\n\nThe zirconia shelf cools for eleven hours.\n")
    maker.publish()

    def manage(action: str, **pack: Any) -> dict[str, Any]:
        return pack_versions.manage(region.services, region.app.state.jobs, kb, action, None, pack)

    assert manage("check") == state(region, kb)
    region.job(manage("update_pack")["job_id"])
    assert state(region, kb)["version"] == 2
    region.job(manage("rollback", version=1)["job_id"])
    assert manage("versions")["opened"] == state(region, kb)
    listed = region.call("GET", "/knowledge-bases")["knowledge_bases"]
    badge = next(entry["pack"] for entry in listed if entry["id"] == kb)
    assert (badge["mode"], badge["version"]) == ("subscribe", 1)
    with pytest.raises(InvalidRequest, match="takes version"):
        manage("rollback", to=1)
