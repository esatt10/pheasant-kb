from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.server import create_mcp_tools
from pheasant.media.opening import Opener
from pheasant.search import media_hits
from pheasant.security.authorization import PermissionDenied
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import a2a_answer, assistant, media_view, media_work, retrieval
from pheasant.services.media_reading import Reading

WORDS = """WEBVTT

00:00:01.000 --> 00:00:50.000
The quokka valve is greased every forty two days by the harbor crew.

00:01:10.000 --> 00:01:50.000
This episode is brought to you by Brightloaf quokka bread, use code LANTERN.

00:02:10.000 --> 00:02:50.000
The quokka pump log is kept in the blue cabinet beside the stairs.
"""
SOUND = bytes(range(256)) * 40
DURATION = 180_000


class Ears(Opener):
    def __init__(self, spool: Path):
        super().__init__(spool)

    def ask(self, operation, path, work, **args):
        if operation == "probe":
            return {
                "duration_ms": DURATION,
                "format": "mp3",
                "title": None,
                "video": [],
                "audio": [{"index": 0, "codec": "mp3", "channels": 1, "language": None}],
                "captions": [],
            }
        if operation == "sound":
            (work / args["out"]).write_bytes(b"sound")
            return {
                "file": args["out"],
                "bytes": 5,
                "pauses": [[59_000, 61_000], [119_000, 121_000]],
            }
        raise AssertionError(operation)


def _region(tmp_path, words=WORDS, **more):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "show.mp3").write_bytes(SOUND)
    (docs / "show.mp3.vtt").write_text(words)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "media",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "exports_path": str(tmp_path / "exports"),
            },
            "ingestion": {"media": {"recordings": "words"}},
            **more,
            "sources": [{"name": "files", "type": "document_folder", "path": str(docs)}],
        }
    )
    tools = create_mcp_tools(config)
    engine = tools.services.engine
    engine.sync_source("files")
    reading = Reading(
        config,
        engine.state,
        lambda source, mode: engine.sync_source(source, mode),
        opener=Ears(tmp_path / "spool"),
    )
    while reading.measure_once():
        pass
    while reading.read_once():
        pass
    engine.sync_source("files")
    media_hits.forget()
    return tools, TestClient(create_app(config))


@pytest.fixture
def region(tmp_path):
    return _region(tmp_path)


def finish(engine, reading, *sources):
    while reading.measure_once():
        pass
    while reading.read_once():
        pass
    for source in sources:
        engine.sync_source(source)
    media_hits.forget()


def test_one_recording_in_two_sources_is_heard_once_and_marked_where_wanted(
    region, tmp_path, monkeypatch
):
    from pheasant.config.schema import SourceConfig
    from pheasant.media import sponsors
    from pheasant.persistence import media_tables

    tools, _ = region
    engine = tools.services.engine
    found = [sponsors.Segment(70_000, 110_000, "Brightloaf", 0.95)]
    monkeypatch.setattr(sponsors, "find", lambda *_: found)
    shows = tmp_path / "shows"
    shows.mkdir()
    (shows / "again.mp3").write_bytes(SOUND)
    (shows / "again.mp3.vtt").write_text(WORDS)
    engine.replace_source(
        SourceConfig(name="shows", type="document_folder", path=shows).model_dump(mode="json")
    )
    media_tables.choose_source(engine.state, "shows", {"sponsors": "on"}, "me")
    engine.sync_source("shows")
    reading = Reading(
        tools.services.config,
        engine.state,
        lambda source, mode: engine.sync_source(source, mode),
        opener=Ears(tmp_path / "spool"),
    )
    finish(engine, reading, "shows")

    def sponsored(name):
        held = media_view.record(tools.services, media_view.PlaceRequest(document=name))
        return [unit["sponsor"]["mark"] for unit in held["units"] if unit.get("sponsor")]

    assert sponsored("again.mp3") == ["sure"]
    engine.sync_source("files", "full")
    assert sponsored("show.mp3") == []


def texts(payload) -> str:
    return str([(hit.get("summary"), hit.get("chunks")) for hit in payload["results"]])


def marked(tools):
    held = media_view.record(tools.services, media_view.PlaceRequest(document="show.mp3"))
    ad = next(m for m in held["units"] if "Brightloaf" in str(m))
    media_work.mark(
        tools.services,
        media_view.PlaceRequest(document="show.mp3"),
        ad["start_ms"],
        ad["end_ms"],
        "ad",
    )
    media_hits.forget()
    return ad


def test_moments_cover_the_recording_and_both_surfaces_place_a_hit(region):
    tools, http = region
    record = http.get("/media/record", params={"document": "show.mp3"}).json()
    assert record["notes"] == ["The words come from its own captions."]
    moments = [unit for unit in record["units"] if unit["kind"] == "moment"]
    assert moments[0]["start_ms"] == 0 and moments[-1]["end_ms"] == DURATION
    assert all(a["end_ms"] == b["start_ms"] for a, b in zip(moments, moments[1:], strict=False))
    assert all(m["end_ms"] - m["start_ms"] <= 120_000 for m in moments)
    over_http = http.post("/search", json={"query": "quokka valve greased"}).json()["results"][0]
    over_mcp = tools.search_context("media", "quokka valve greased")["results"][0]
    assert over_http["place"] == over_mcp["place"]
    assert over_http["place"]["kind"] == "moment" and over_http["place"]["start_ms"] == 0


def test_a_sponsor_part_is_left_out_until_someone_asks(region):
    tools, http = region
    asked = {"query": "quokka", "max_results": 20}
    assert "Brightloaf" in texts(http.post("/search", json=asked).json())
    ad = marked(tools)
    assert "Brightloaf" not in texts(http.post("/search", json=asked).json())
    assert "Brightloaf" not in texts(tools.search_context("media", "quokka", max_results=20))
    assert "Brightloaf" in texts(
        http.post("/search", json={**asked, "include_sponsors": True}).json()
    )
    assert "Brightloaf" in texts(
        tools.search_context("media", "quokka", max_results=20, include_sponsors=True)
    )
    sponsor = "Which sponsor brought quokka bread?"
    assert "Brightloaf" in texts(http.post("/search", json={**asked, "query": sponsor}).json())
    assert "Brightloaf" not in texts(
        http.post("/search", json={**asked, "query": sponsor, "include_sponsors": False}).json()
    )
    batch = retrieval.BatchSearchRequest(
        ("quokka",), retrieval.SearchRequest("", max_results=20, include_sponsors=True)
    )
    assert "Brightloaf" in str(retrieval.search_batch(tools.services, batch))
    from_graph = [{"node_id": ad["chunk_id"], "type": "chunk"}]
    assert media_hits.placed(tools.services.config, tools.services.state, "quokka", from_graph) == [
        []
    ]
    put_back = {"document": "show.mp3", "start_ms": ad["start_ms"], "end_ms": ad["end_ms"]}
    http.post("/media/sponsors", json={**put_back, "verdict": "not_an_ad"}).raise_for_status()
    tools.services.engine.sync_source("files", "full")
    media_hits.forget()
    assert "Brightloaf" in texts(http.post("/search", json=asked).json())


def test_a_whole_document_read_for_an_answer_leaves_the_sponsor_out(region):
    from pheasant.assistant.document_assembly import document_descriptors

    tools, _ = region
    marked(tools)
    state, config = tools.services.state, tools.services.config
    artifact = "file:files:show.mp3:branch=none"
    everything = document_descriptors(config, state, [artifact], "who is the sponsor?")[artifact]
    kept = document_descriptors(config, state, [artifact], "how often is it greased?")[artifact]
    assert len(kept) == len(everything) - 1
    said = assistant.answer(
        tools.services, assistant.AnswerRequest(question="quokka bread", save=False)
    )
    assert "Brightloaf" not in str(said["citations"])


def test_a_player_link_plays_the_middle_and_needs_no_header(region):
    _, http = region
    made = http.post("/media/play-links", json={"document": "show.mp3"}).json()
    middle = http.get(made["url"], headers={"Range": "bytes=100-199"})
    assert middle.status_code == 206 and middle.content == SOUND[100:200]
    assert middle.headers["content-range"] == f"bytes 100-199/{len(SOUND)}"
    assert http.get("/media/play-links/not-a-ticket").status_code in {401, 403, 404}
    direct = http.get("/media/play", params={"document": "show.mp3"}, headers={"Range": "bytes=-5"})
    assert direct.status_code == 206 and direct.content == SOUND[-5:]


def test_a_time_range_is_read_on_both_surfaces(region):
    tools, http = region
    asked = {"path": "show.mp3", "start": 130, "end": 175}
    found = http.get("/documents/content", params=asked).json()
    assert "blue cabinet" in str(found["media"]) and "Brightloaf" not in str(found["media"])
    assert found["media"] == tools.read_document("media", **asked)["media"]


def test_a_reader_looks_and_only_an_editor_or_admin_changes(region):
    tools, _ = region
    context, place = tools.services, media_view.PlaceRequest(document="show.mp3")
    held = bind_identity(Identity("reader", "api_token", roles=("Reader",)))
    try:
        assert media_view.record(context, place)["units"]
        media_work.status(context)
        for change in (
            lambda: media_work.mark(context, place, 0, 10, "ad"),
            lambda: media_work.approve(context),
            lambda: media_work.retry(context, place),
        ):
            with pytest.raises(PermissionDenied):
                change()
    finally:
        reset_identity(held)
    held = bind_identity(Identity("editor", "api_token", roles=("Contributor",)))
    try:
        media_work.mark(context, place, 0, 10, "ad")
        with pytest.raises(PermissionDenied):
            media_work.approve(context)
    finally:
        reset_identity(held)
    marks = context.state.rows("SELECT marked_by FROM media_marks")
    assert [row["marked_by"] for row in marks] == ["editor"]


def test_an_agent_to_agent_citation_carries_the_time_range():
    place = {"kind": "moment", "time": "1:00", "start_ms": 60_000, "end_ms": 90_000, "still": "x"}
    told = a2a_answer._locator({"relative_path": "show.mp3", "place": place})
    assert told == {
        "path": "show.mp3",
        "kind": "moment",
        "time": "1:00",
        "start_ms": 60_000,
        "end_ms": 90_000,
    }


def test_an_answer_sees_every_page_its_passage_spans():
    from pheasant.media import shown

    spans = {"content_id": "c", "still": "page-00001", "page": 1, "pages": [1, 2]}
    moment = {"content_id": "m", "still": "at-1000"}
    held = shown.illustrate("Q", [{"index": 1, "place": spans}, {"index": 2, "place": moment}])
    assert held.stills == ((1, "c", "page-00001"), (1, "c", "page-00002"), (2, "m", "at-1000"))
    assert "page 2" in shown.label("[1], page 2,")


def test_the_page_a_picture_matched_wins_over_the_page_words_matched():
    by_words = {"place": {"page": 1}}
    media_hits.keep_matched(by_words, {"place": {"page": 2, "matched": True}})
    assert by_words["place"]["page"] == 2
    media_hits.keep_matched(by_words, {"place": {"page": 3, "matched": True}})
    assert by_words["place"]["page"] == 2


def test_an_answer_read_off_a_picture_is_not_judged_by_words_alone():
    from pheasant.media import shown

    chart = {"used": True, "place": {"still": "page-00002", "page": 2}}
    described = {"used": True, "place": {"still": "at-1000", "seen": "a pump"}}
    assert shown.read_by_eye([chart, described])
    assert not shown.read_by_eye([described, {**chart, "used": False}])


def test_a_words_only_search_still_asks_the_picture_search():
    class Engine:
        pictures = object()

    assert media_hits.with_pictures(Engine(), ["text"]) == ["text", "vector"]
    assert media_hits.with_pictures(Engine(), ["hybrid"]) == ["hybrid"]
    assert media_hits.with_pictures(object(), ["text"]) == ["text"]


def test_a_file_that_could_not_be_read_says_why_among_the_quality_issues(region):
    from pheasant.services import quality

    tools, _ = region
    context = tools.services
    context.state.execute(
        "UPDATE media_jobs SET state='unreadable', reason='the file is encrypted' "
        "WHERE relative_path='show.mp3'"
    )
    issues = quality.quality_issues(context, quality.QualityRequest())["issues"]
    found = {issue["path"]: issue["flags"] for issue in issues}["show.mp3"]
    assert [flag["code"] for flag in found] == ["unreadable"]
    assert "the file is encrypted" in found[0]["reason"]


def test_sponsors_are_looked_for_again_after_the_file_was_let_go(region, tmp_path, monkeypatch):
    from pheasant.media import sponsors
    from pheasant.persistence import media_tables

    tools, _ = region
    context = tools.services
    found = [sponsors.Segment(70_000, 110_000, "Brightloaf", 0.95)]
    monkeypatch.setattr(sponsors, "find", lambda *_: found)
    (tmp_path / "docs" / "show.mp3").unlink()
    media_work.choose(context, "files", {"sponsors": "on"})
    reading = Reading(
        context.config, context.state, lambda source, mode: None, opener=Ears(tmp_path / "spool")
    )
    while reading.measure_once():
        pass
    while reading.read_once():
        pass
    job = context.state.rows("SELECT * FROM media_jobs WHERE relative_path='show.mp3'")[0]
    assert (job["state"], job["reason"]) == (media_tables.READY, None)
    record = media_tables.part(context.state, job["content_id"], "record")
    assert [u["sponsor"]["sponsor"] for u in record["units"] if u.get("sponsor")] == ["Brightloaf"]


def test_a_secret_read_aloud_is_masked_everywhere(tmp_path):
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    spoken = WORDS.replace("kept in the blue cabinet", f"opened with {secret} at the cabinet")
    tools, client = _region(tmp_path, spoken, security={"content_guard": {"enabled": True}})
    document = "file:files:show.mp3:branch=none"
    held = client.get("/media/record", params={"document": document}).json()
    read = client.get("/documents/content", params={"source_name": "files", "path": "show.mp3"})
    found = client.post("/search", json={"query": "quokka pump log cabinet"}).json()
    assert "pump log" in str(held) and "pump log" in str(found)
    for answer in (held, read.json(), found):
        assert secret not in str(answer)
    assert "[masked:" in str(held)
    assert not tools.services.state.rows(
        "SELECT 1 FROM chunk_places WHERE place_json LIKE ?", (f"%{secret}%",)
    )


def test_reading_above_the_limit_waits_for_a_yes_at_a_known_cost(region):
    from pheasant.persistence import media_tables

    tools, client = region
    context = tools.services
    context.state.execute("UPDATE media_jobs SET state='measured', estimate_micros=7000000")
    kb_id = context.knowledge_base()
    assert media_tables.settle(context.state, kb_id, 5_000_000) == media_tables.ASKING
    assert media_tables.claim(context.state, "x", media_tables.WAITING, "reading", 60) is None
    seen = client.get("/media/status").json()
    assert (seen["needs_approval"], seen["approval_dollars"]) == (True, 7.0)
    assert client.post("/media/approve", json={"most_dollars": 5}).status_code == 422
    assert client.post("/media/approve", json={"most_dollars": 7}).status_code == 200
    assert media_tables.claim(context.state, "x", media_tables.WAITING, "reading", 60)


def test_the_agent_takes_back_a_sponsor_mark_and_a_source_choice(region):
    from pheasant.persistence import media_tables
    from pheasant.services import agent_undo, manage_more

    context = region[0].services
    kb_id = context.knowledge_base()

    def did_and_undid(action):
        kind = manage_more.offered()[action["do"]]
        action = {"knowledge_base": kb_id, **action}
        back = dict(kind.back(context, kb_id, action))
        kind.run(context, kb_id, action)
        held = look()
        agent_undo.take_back(context, {"kb_id": kb_id, "undo": {"action": back}})
        return held, look()

    def look():
        request = media_view.PlaceRequest(document="show.mp3", source_name="files")
        marks = [s["mark"] for s in media_view.record(context, request)["sponsors"]]
        return marks, media_tables.source_choices(context.state, "files")["sponsors"]

    span = {"document": "show.mp3", "source": "files", "start": 61_000, "end": 120_000}
    assert did_and_undid({"do": "media.mark_sponsor", **span}) == (
        (["sure"], "auto"),
        (["cleared"], "auto"),
    )
    choice = {"do": "media.source", "source": "files", "sponsors": "off"}
    held, after = did_and_undid(choice)
    assert (held[1], after[1]) == ("off", "auto")
