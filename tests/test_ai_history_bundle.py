# ruff: noqa: F811
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from pheasant_capture.ai_history import atif, bundle, topics  # noqa: E402

from tests.test_ai_history import (  # noqa: E402
    T0,
    _system_reads,  # noqa: F401
    exchange,
    get,
    send,
    switch_on,
    visible,
)
from tests.test_private_visibility import region  # noqa: E402, F401

TABLES = [t for t in bundle.KEYS if t != "ai_changes"]
CASES = Path(__file__).parent / "fixtures" / "atif"


def held(state, *without: str) -> dict[str, list[str]]:
    drop = {"seq", "revision", "vector_json", *without}
    return {
        t: sorted(
            json.dumps({k: v for k, v in dict(r).items() if k not in drop}, sort_keys=True)
            for r in state.rows(f"SELECT * FROM {t}")
        )
        for t in bundle.KEYS
    }


def talk(client, dana, words: list[str], session: str = "s1", at: float = T0) -> None:
    events = []
    for n, said in enumerate(words, 1):
        events += exchange(session, n, said, f"About {said}, here is a reply", at + n * 60)
    send(client, dana, events)


BREAD = [
    "How long should sourdough bread dough rest before baking",
    "Which flour gives sourdough bread dough the best crust",
    "Can sourdough bread dough rest overnight before baking",
]
BOATS = [
    "What harbour permits does a sailing boat need",
    "How much does mooring a sailing boat in the harbour cost",
    "Who inspects a sailing boat before harbour permits are given",
]


def test_topics_are_suggested_and_yours_stay(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana)
    talk(client, dana, [*BREAD, "ok thanks", *BOATS])
    before = state.rows("SELECT turn_id, seq FROM ai_turns ORDER BY 1")
    told = topics.sweep(state, None)
    assert told == {"conversations": 1, "topics": 2}
    found = get(client, dana, "/topics")["items"]
    assert len(found) == 2 and all(t["suggested"] for t in found)
    assert "Suggested by pheasant" == found[0]["says"]
    assert state.rows("SELECT turn_id, seq FROM ai_turns ORDER BY 1") == before
    turns = [e for e in get(client, dana, "/timeline")["items"] if e["kind"] == "turn"]
    names = {t["topics"][0]["name"] for t in turns}
    assert len(names) == 2 and turns[0]["topics"][0]["set_by"] == "pheasant"
    boats = next(t for t in found if "boat" in t["name"].lower() or "harbour" in t["name"].lower())
    body = {"action": "rename", "revision": boats["revision"], "name": "Boats"}
    assert client.patch(f"/ai-history/topics/{boats['id']}", json=body, headers=dana).is_success
    chat = turns[0]["conversation"]["id"]
    given = {"action": "move", "conversation": chat, "first": 1, "last": 2}
    held_topic = get(client, dana, "/topics", topic="Boats")["items"][0]
    moved = client.patch(
        f"/ai-history/topics/{boats['id']}",
        json={**given, "revision": held_topic["revision"]},
        headers=dana,
    )
    assert moved.is_success, moved.text
    talk(client, dana, [BREAD[2], BREAD[0]], session="s2", at=T0 + 9000)
    talk(client, dana, [*BREAD, "ok thanks", *BOATS, "And mooring a sailing boat at night?"])
    topics.sweep(state, None)
    own = state.rows("SELECT * FROM ai_topic_spans WHERE set_by='you' AND last_exchange>0")
    assert [(int(s["first_exchange"]), int(s["last_exchange"])) for s in own] == [(1, 2)]
    after = get(client, dana, "/topics")["items"]
    assert {t["name"] for t in after} >= {"Boats"} and len(after) == 2
    assert after == get(client, dana, "/topics", since="1990-01-01")["items"]
    visible(region)


def test_everything_goes_out_and_comes_back_the_same(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana)
    talk(client, dana, [*BREAD, "Line one [x] & <b>\n---\n`two`", *BOATS])
    topics.sweep(state, None)
    channel = get(client, dana, "/channels")["items"][0]
    body = {"action": "rename", "revision": channel["revision"], "name": "Zinc: a # name"}
    client.patch(f"/ai-history/channels/{channel['id']}", json=body, headers=dana)
    turn = next(e for e in get(client, dana, "/timeline", voice="assistant")["items"])
    marked = client.post(
        f"/ai-history/turns/{turn['id']}/mark", json={"mark": "confirm"}, headers=dana
    )
    assert marked.is_success, marked.text
    before = held(state)
    out = client.get("/ai-history/bundle", headers=dana)
    assert out.is_success and out.headers["cache-control"] == "no-store"
    names = zipfile.ZipFile(io.BytesIO(out.content)).namelist()
    assert "ai-history/index.md" in names and "ai-history/changes.jsonl" in names
    assert any(re.fullmatch(r"ai-history/conversations/\d{4}-\d\d/cv_\w+\.md", n) for n in names)
    assert any(n.startswith("ai-history/decisions/dc_") for n in names)
    for table in bundle.KEYS:
        state.execute(f"DELETE FROM {table}")
    sent = client.post("/ai-history/imports", content=out.content, headers=dana).json()
    assert sent["state"] == "preview" and sent["counts"]["new"] == 1, sent
    assert not state.rows("SELECT 1 AS x FROM ai_turns")
    done = client.post(f"/ai-history/imports/{sent['id']}/store", headers=dana).json()
    assert done["state"] == "stored"
    after = held(state)
    for table in bundle.KEYS:
        assert after[table] == before[table], table
    visible(region)


def test_a_name_that_differs_is_shown_first_and_newer_copies_are_held(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana)
    talk(client, dana, BREAD)
    out = client.get("/ai-history/bundle", headers=dana).content
    channel = get(client, dana, "/channels")["items"][0]
    body = {"action": "rename", "revision": channel["revision"], "name": "Bakery"}
    client.patch(f"/ai-history/channels/{channel['id']}", json=body, headers=dana)
    before = held(state)
    sent = client.post("/ai-history/imports", content=out, headers=dana).json()
    assert sent["counts"]["names_changed"] == [
        {"kind": "channel", "id": channel["id"], "here": "Bakery", "in_file": channel["name"]}
    ]
    client.post(f"/ai-history/imports/{sent['id']}/store", headers=dana)
    assert held(state) == before
    eve = region["eve"]
    switch_on(client, eve)
    other = client.post("/ai-history/imports", content=out, headers=eve)
    assert other.status_code in (400, 422) and "another account" in other.text
    changed = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(out)) as old,
        zipfile.ZipFile(changed, "w", zipfile.ZIP_DEFLATED) as new,
    ):
        for name in old.namelist():
            text = old.read(name).decode()
            new.writestr(name, text.replace("pheasant.ai-history/1", "pheasant.ai-history/2"))
    late = client.post("/ai-history/imports", content=changed.getvalue(), headers=dana).json()
    assert late["state"] == "held" and held(state) == before


def test_forgotten_lines_leave_the_next_copy_and_stay_out(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    settings = switch_on(client, dana)
    assert settings["bundle_folder"] is None
    refused = client.put("/ai-history/settings", json={"bundle_folder": "../x"}, headers=dana)
    assert refused.status_code in (400, 422)
    client.put("/ai-history/settings", json={"bundle_folder": "mine"}, headers=dana)
    talk(client, dana, BREAD)
    talk(client, dana, BOATS, session="s2", at=T0 + 9000)
    config = region["tools"].config
    assert bundle.nightly(state, config) == 1
    owner = state.rows("SELECT principal FROM ai_turns LIMIT 1")[0]["principal"]
    folder = bundle.folder_of(config, owner, "mine")
    assert "sourdough" in "".join(p.read_text("utf-8") for p in folder.rglob("*.jsonl"))
    copy = client.get("/ai-history/bundle", headers=dana).content
    gone = next(
        s["conversation"]["id"]
        for s in get(client, dana, "/sessions")["items"]
        if "sourdough" in s["conversation"]["title"]
    )
    client.delete("/ai-history", params={"conversation": gone}, headers=dana)
    assert not folder.exists()
    bundle.nightly(state, config)
    said = "".join(p.read_text("utf-8") for p in folder.rglob("*") if p.is_file())
    assert "sourdough" not in said and "harbour" in said
    sent = client.post("/ai-history/imports", content=copy, headers=dana).json()
    client.post(f"/ai-history/imports/{sent['id']}/store", headers=dana)
    assert not state.rows("SELECT 1 AS x FROM ai_turns WHERE text LIKE '%sourdough%'")
    visible(region)


def test_patterns_and_the_parquet_file(region) -> None:
    client, dana = region["client"], region["dana"]
    switch_on(client, dana, "claude-code", "codex")
    for n, product in enumerate(("claude-code", "codex", "codex")):
        ask = "How do I rotate the zinc key?" if n else "how do i rotate the zinc key"
        send(
            client,
            dana,
            exchange(f"s{n}", 1, ask, "Use the vault", T0 + n * 5000, product=product),
        )
    repo = {"channel": get(client, dana, "/channels")["items"][0]["id"], "brief": False}
    assert client.post("/ai-history/context", json=repo, headers=dana).is_success
    found = get(client, dana, "/patterns")
    assert {p["id"]: p["exchanges"] for p in found["products"]} == {"codex": 2, "claude-code": 1}
    assert found["asked_again"][0]["times"] == 3 and found["asked_again"][0]["products"] == 2
    assert found["never_confirmed"] and found["disagreed"] == []
    data = client.get("/ai-history/parquet", headers=dana)
    assert data.is_success and data.content[:4] == b"PAR1"
    duckdb = pytest.importorskip("duckdb")
    path = Path(region["tools"].config.pheasant.state_path) / "x.parquet"
    path.write_bytes(data.content)
    got = duckdb.sql(f"SELECT voice, count(*) FROM '{path.as_posix()}' GROUP BY 1").fetchall()
    assert dict(got) == {"you": 3, "assistant": 3}


def test_turn_files_pass_the_atif_schema() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    schemas = [json.loads(p.read_text("utf-8")) for p in sorted(CASES.glob("*.schema.json"))]
    registry = referencing.Registry().with_resources(
        (s["$id"], referencing.Resource.from_contents(s)) for s in schemas
    )
    record = next(s for s in schemas if s["$id"].endswith("atif-record.schema.json"))
    check = jsonschema.Draft202012Validator(record, registry=registry)
    chat = {
        "conversation_id": "cv_1",
        "title": "A",
        "product": "codex",
        "parent_id": None,
        "branch_of": None,
        "started_at": T0,
    }
    turn = {name: None for name in atif.TURN}
    turns = [
        {**turn, "turn_id": f"tn_{v}", "voice": v, "text": f"hi {v}", "at": T0 + n, "model": "m"}
        for n, v in enumerate(atif.SOURCES)
    ]
    call = {"call_id": "tc_1", "name": "Edit", "target": "a.py", "ok": 0, "exchange_key": "k"}
    made = "".join(atif.lines(chat, turns, [{**call, "at": T0 + 2}], T0))
    records = [json.loads(line) for line in made.splitlines()]
    for held_record in records:
        errors = [e.message for e in check.iter_errors(held_record)]
        assert not errors, errors
    ids = [r["event"]["event_id"] for r in records[1:]]
    assert len(ids) == len(set(ids)) and [r["event"]["seq"] for r in records[1:]] == list(
        range(1, len(ids) + 1)
    )
    back, calls = atif.read((made + '{"type": "ev').encode())
    assert [(b["voice"], b["text"]) for b in back] == [(t["voice"], t["text"]) for t in turns]
    assert calls[0]["target"] == "a.py" and SimpleNamespace(**calls[0]).ok == 0
    for case in sorted(CASES.glob("invalid/*.jsonl")):
        lines = case.read_text("utf-8").splitlines()
        assert any(list(check.iter_errors(json.loads(x))) for x in lines), case.name
