from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pheasant.services import ServiceContext, artifact_lifecycle, kb_scope
from tests.test_composed_kb_reads import Region, region  # noqa: F401


def _built(region: Region, who: str, name: str = "launch") -> dict[str, str]:  # noqa: F811
    made = region.compose(who, name)
    assert made.status_code == 200, made.text
    return region.headers(who, name)


def _save(region: Region, who: str, headers: dict[str, str], text: str) -> dict[str, Any]:  # noqa: F811
    saved = region.as_(who).post("/artifacts", headers=headers, json={"markdown": text})
    assert saved.status_code == 200, saved.text
    return saved.json()


def _upload(region: Region, who: str, headers: dict[str, str], name: str, text: str) -> Any:  # noqa: F811
    return region.as_(who).post(
        "/sources/upload",
        headers=headers,
        files=[("files", (name, text.encode(), "text/markdown"))],
        data={"source_name": "uploads", "sync": "true"},
    )


def _index(region: Region, source: str) -> None:  # noqa: F811
    region.app.state.engine.sync_source(source)
    kb_scope.invalidate()


def _search(region: Region, who: str, headers: dict[str, str], query: str) -> list[dict]:  # noqa: F811
    found = region.as_(who).post(
        "/search", headers=headers, json={"query": query, "mode": "text", "max_results": 10}
    )
    assert found.status_code == 200, found.text
    return found.json()["results"]


def _row(region: Region, kb: str) -> dict[str, Any]:  # noqa: F811
    return dict(region.state.rows("SELECT * FROM knowledge_base_lifecycle WHERE kb_id=?", (kb,))[0])


def _remove(region: Region, who: str, name: str = "launch") -> Any:  # noqa: F811
    client, headers = region.as_(who), region.headers(who)
    revision = client.get("/builder/models", headers=headers).json()["models"][0]["revision"]
    return client.delete(f"/builder/models/{name}?expected={revision}", headers=headers)


def test_saves_and_uploads_stay_in_the_built_knowledge_base_and_are_searched_there(
    region: Region,  # noqa: F811
) -> None:
    headers = _built(region, "shared")
    client = region.as_("shared")
    saved = _save(region, "shared", headers, "# Cutover\n\nzebrafish friday")
    assert (saved["knowledge_base"], saved["source"]) == ("launch", "launch~artifacts")
    sent = _upload(region, "shared", headers, "notes.md", "# Notes\n\nquokka budget")
    assert sent.status_code == 200, sent.text
    for source in ("launch~artifacts", "launch~uploads"):
        _index(region, source)

    for word, source in (("zebrafish", "launch~artifacts"), ("quokka", "launch~uploads")):
        hits = _search(region, "shared", headers, word)
        assert hits and {h["knowledge_base"] for h in hits} == {"launch"}
        assert {h["provenance"]["source_id"] for h in hits} == {source}
        for other in (None, "engineering", "delivery"):
            assert not _search(region, "shared", region.headers("shared", other), word)

    listed = {s["name"]: s for s in client.get("/sources", headers=headers).json()}
    assert listed["launch~uploads"]["owned"] and listed["launch~artifacts"]["owned"]
    assert not listed["engineering~docs"].get("owned")
    tree = client.get("/documents/tree", headers=headers, params={"source_name": "launch~uploads"})
    assert [f["path"] for f in tree.json()["files"]] == ["notes.md"]
    read = client.get(
        "/documents/content",
        headers=headers,
        params={"source_name": "launch~uploads", "path": "notes.md"},
    )
    assert read.status_code == 200 and "quokka" in read.text


def test_two_people_with_the_same_name_never_see_each_others_things(
    region: Region,  # noqa: F811
) -> None:
    first, second = _built(region, "shared"), _built(region, "entra")
    mine = _save(region, "shared", first, "# Mine\n\nzebrafish")
    theirs = _save(region, "entra", second, "# Theirs\n\nquokka")
    assert mine["knowledge_base"] == "launch"
    assert theirs["knowledge_base"].startswith("launch-")
    for source in (mine["source"], theirs["source"]):
        _index(region, source)

    def ids(who: str, headers: dict[str, str]) -> list[str]:
        found = region.as_(who).get("/artifacts", headers=headers)
        return [row["id"] for row in found.json()["artifacts"]]

    assert ids("shared", first) == [mine["id"]]
    assert ids("entra", second) == [theirs["id"]]
    assert _search(region, "shared", first, "zebrafish")
    assert not _search(region, "shared", first, "quokka")
    assert _search(region, "entra", second, "quokka")
    assert not _search(region, "entra", second, "zebrafish")

    client = region.as_("entra")
    assert client.get(f"/artifacts/{mine['id']}", headers=second).status_code == 404
    reached = client.get("/artifacts", headers=region.headers("entra", mine["knowledge_base"]))
    assert mine["id"] not in reached.text
    peeked = client.get(
        "/documents/tree", headers=second, params={"source_name": "launch~artifacts"}
    )
    assert peeked.status_code == 404
    for path in ("/knowledge-bases", "/knowledge-bases/access"):
        named = client.get(path, headers=region.headers("entra")).text
        assert theirs["knowledge_base"] not in named


def test_storage_is_made_on_the_first_save_and_never_listed(
    region: Region,  # noqa: F811
) -> None:
    headers = _built(region, "shared")
    client = region.as_("shared")
    assert client.get("/artifacts", headers=headers).json()["artifacts"] == []
    assert client.get("/documents/archived", headers=headers).status_code == 200
    assert not region.state.rows("SELECT 1 FROM composed_storage")
    _save(region, "shared", headers, "# One")
    assert _row(region, "launch")["kind"] == "composed"
    plain = region.headers("shared")
    listed = client.get("/knowledge-bases", headers=plain).json()["knowledge_bases"]
    assert [k["kind"] for k in listed if k["id"] == "launch"] == ["composed"]
    taken = client.post("/knowledge-bases", headers=plain, json={"name": "launch"})
    assert taken.status_code == 409
    for change in ("archive", "restore"):
        refused = client.post(f"/knowledge-bases/launch/{change}", headers=plain)
        assert refused.status_code == 404, refused.text


def test_the_origins_stay_read_only(region: Region) -> None:  # noqa: F811
    headers = _built(region, "shared")
    client = region.as_("shared")
    _save(region, "shared", headers, "# One")
    for method, path, body in (
        ("DELETE", "/sources/engineering~docs", None),
        ("POST", "/sync/engineering~docs", {}),
        ("PATCH", "/sync/pipelines/engineering~docs", {"paused": True}),
        ("POST", "/sources/engineering~docs/urls", {"add": ["https://example.com"]}),
        ("PUT", "/documents/private", {"source": "engineering~docs", "path": "notes"}),
    ):
        refused = client.request(method, path, headers=headers, json=body)
        assert refused.json().get("code") == "READ_ONLY_COMPOSITION", (path, refused.text)
    kept = client.post(
        "/documents/archive",
        headers=headers,
        json={"documents": ["engineering~docs/notes/engineering-1.md"]},
    )
    assert kept.status_code >= 400
    assert region.state.rows("SELECT 1 FROM artifacts WHERE id='engineering-1'")


def test_deleting_and_removing_work_on_its_own_things(region: Region) -> None:  # noqa: F811
    headers = _built(region, "shared")
    client = region.as_("shared")
    saved = _save(region, "shared", headers, "# Cutover\n\nzebrafish")
    _upload(region, "shared", headers, "notes.md", "quokka")
    for source in ("launch~artifacts", "launch~uploads"):
        _index(region, source)
    gone = client.delete(f"/artifacts/{saved['id']}", headers=headers)
    assert gone.status_code == 200, gone.text
    assert client.get("/artifacts", headers=headers).json()["artifacts"] == []
    removed = client.post(
        "/documents/archive", headers=headers, json={"documents": ["launch~uploads/notes.md"]}
    )
    assert removed.status_code == 200, removed.text
    for source in ("launch~artifacts", "launch~uploads"):
        _index(region, source)
    assert not _search(region, "shared", headers, "quokka")
    assert not _search(region, "shared", headers, "zebrafish")


def test_deleting_the_knowledge_base_takes_its_things_with_it_after_a_wait(
    region: Region,  # noqa: F811
) -> None:
    headers = _built(region, "shared")
    client = region.as_("shared")
    saved = _save(region, "shared", headers, "# Cutover")
    removed = _remove(region, "shared")
    assert removed.status_code == 200, removed.text
    assert removed.json()["storage_kept_until"]
    assert _row(region, "launch")["status"] == "purge_scheduled"
    assert client.get("/artifacts", headers=headers).status_code == 404

    again = _rebuild(region)
    assert again.status_code == 200, again.text
    assert client.get("/artifacts", headers=headers).json()["artifacts"]
    second = _save(region, "shared", headers, "# Second")
    listed = client.get("/artifacts", headers=headers).json()["artifacts"]
    assert {row["id"] for row in listed} == {saved["id"], second["id"]}

    assert _remove(region, "shared").status_code == 200
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    region.state.execute(
        "UPDATE knowledge_base_lifecycle SET purge_after=? WHERE kb_id='launch'", (past,)
    )
    from pheasant.services import upkeep_rules

    keeper = upkeep_rules.caretaker(region.app.state, region.app.state.config)
    next(task for task in keeper.tasks if task.id == "knowledge_bases").run()
    assert _row(region, "launch")["status"] == "purged"
    assert not region.state.rows("SELECT 1 FROM saved_artifacts WHERE kb_id='launch'")


def _rebuild(region: Region) -> Any:  # noqa: F811
    client, headers = region.as_("shared"), region.headers("shared", "engineering")
    body = {
        "id": "launch",
        "origins": ["engineering", "delivery"],
        "expected": 0,
        "idempotency_key": "again",
    }
    plan = client.post("/scope-plans/union", headers=headers, json=body).json()
    return client.post(
        f"/scope-plans/{plan['plan_id']}/apply",
        headers=headers,
        json={**plan["apply_body"], "preview_token": plan["token"]},
    )


def test_a_file_is_asked_about_before_it_is_indexed_and_confirmed_after(
    region: Region,  # noqa: F811
) -> None:
    headers = _built(region, "shared")
    client = region.as_("shared")
    text = base64.b64encode(b"# Trip\n\nThe quokka budget is nine dollars.").decode()
    added = client.post(
        "/assistant/attachments",
        headers=headers,
        json={
            "content_encoding": "base64",
            "documents": [{"relative_path": "trip.md", "text": text}],
        },
    )
    assert added.status_code == 200, added.text
    assert added.json()["source_name"].startswith("launch~")
    body = {
        "question": "what is the quokka budget?",
        "attachments": added.json()["attachments"],
    }
    answer = client.post("/assistant/chat", headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    assert "trip.md" in {c.get("relative_path") for c in answer.json()["citations"]}
    _index(region, added.json()["source_name"])
    confirmed = client.post(
        "/assistant/attachments/confirm",
        headers=headers,
        json={**body, "cited": added.json()["attachments"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"


def test_a_file_indexed_while_the_question_starts_is_still_read(
    region: Region,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pheasant.services import attachments

    headers = _built(region, "shared")
    client = region.as_("shared")
    text = base64.b64encode(b"# Trip\n\nThe quokka budget is nine dollars.").decode()
    added = client.post(
        "/assistant/attachments",
        headers=headers,
        json={
            "content_encoding": "base64",
            "documents": [{"relative_path": "trip.md", "text": text}],
        },
    )
    assert added.status_code == 200, added.text
    inner = attachments.reader

    def late(*args: Any, **kwargs: Any) -> Any:
        _index(region, added.json()["source_name"])
        return inner(*args, **kwargs)

    monkeypatch.setattr(attachments, "reader", late)
    body = {"question": "what is the quokka budget?", "attachments": added.json()["attachments"]}
    answer = client.post("/assistant/chat", headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    assert "trip.md" in {c.get("relative_path") for c in answer.json()["citations"]}


def test_agents_save_and_submit_into_the_built_knowledge_base(
    region: Region,  # noqa: F811
) -> None:
    from pheasant.mcp_server.kb_binding import bound_to
    from pheasant.mcp_server.tools import PheasantTools
    from pheasant.security.identity import (
        API_TOKEN,
        SHARED_TOKEN_PRINCIPAL,
        Identity,
        bind_identity,
        reset_identity,
    )

    region.compose("shared", "launch")
    tools = PheasantTools(region.app.state.config)
    context = tools.services

    def call(operation: str, *args: Any, **kwargs: Any) -> Any:
        named = {"knowledge_base": "launch", **kwargs}
        with bound_to(operation, named, context):
            return getattr(tools, operation)(*args, **named)

    identity = bind_identity(Identity(SHARED_TOKEN_PRINCIPAL, API_TOKEN, roles=("Admin",)))
    caps = kb_scope.bind_capabilities({"composition_v1"})
    try:
        saved = call("save_artifact", markdown="# Agent", title="Agent")
        assert saved["source"] == "launch~artifacts"
        assert [a["id"] for a in call("list_artifacts")["artifacts"]] == [saved["id"]]
        sent = call("submit_documents", documents=[{"relative_path": "a.md", "text": "hello"}])
        assert sent["source_name"].startswith("launch~")
        assert call("get_ingest_status")["found"]
    finally:
        kb_scope.unbind_capabilities(caps)
        reset_identity(identity)


def test_retention_reaches_what_a_built_knowledge_base_keeps(
    region: Region,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _built(region, "shared")
    _save(region, "shared", headers, "# Old")
    seen: list[str] = []
    monkeypatch.setattr(
        artifact_lifecycle,
        "_retain",
        lambda context, **_: seen.append(context.knowledge_base()) or {},
    )
    config, state = region.app.state.config, region.state
    artifact_lifecycle.run_retention(ServiceContext(config=config, state=state, searcher=None))
    assert "launch" in seen
