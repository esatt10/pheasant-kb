from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from pheasant.api.app import create_app
from pheasant.services import (
    ServiceContext,
    artifact_lifecycle,
    artifacts,
    watch_notices,
    watch_recheck,
    watches,
)
from pheasant.services.errors import ArtifactNotFound
from pheasant.sync import change_feed


@pytest.fixture()
def answering(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from pheasant.assistant import chat

    box: dict[str, Any] = {"answer": "Refunds take 5 days [1].", "calls": 0}

    def answer(question: str, **_kwargs: Any) -> dict[str, Any]:
        box["calls"] += 1
        return {
            "question": question,
            "answer": box["answer"],
            "answer_mode": "llm",
            "route": {"intent": "lookup"},
            "citations": [{"index": 1, "source_id": "docs", "relative_path": "refunds.md"}],
            "steps": [],
            "visual": {"status": "none"},
        }

    monkeypatch.setattr(chat, "answer_question", answer)
    return box


@pytest.fixture()
def evidence(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    box: dict[str, Any] = {
        "entries": [
            {
                "document": "file:docs:refunds.md:branch=main",
                "source": "docs",
                "path": "refunds.md",
                "sha256": "a",
                "chunks": ["c1"],
            }
        ],
        "calls": 0,
    }

    def found(context, question, principal, sources):
        box["calls"] += 1
        return [dict(e) for e in box["entries"]]

    monkeypatch.setattr(watch_recheck, "evidence", found)
    return box


@pytest.fixture()
def context(loaded_config) -> ServiceContext:
    app = create_app(config=loaded_config)
    return ServiceContext(config=app.state.config, state=app.state.state, searcher=None, graph=None)


def _watch(context: ServiceContext, who: str, question: str = "How long do refunds take?"):
    return watches.watch(context, watches.WatchRequest(question=question, principal=who))


def _change_sha(evidence: dict[str, Any], sha: str) -> None:
    evidence["entries"][0]["sha256"] = sha


def test_watching_makes_one_question_artifact_that_people_share(
    context, answering, evidence
) -> None:
    first = _watch(context, "ana@example.com")
    assert first["created_question"] is True and first["kind"] == "question"
    assert first["version"] == 1 and first["unread"] == 0
    assert first["latest"]["answer"] == "Refunds take 5 days [1]."
    assert first["sources"] == ["docs"]

    again = _watch(context, "ana@example.com", "  how long do REFUNDS take? ")
    assert again["id"] == first["id"] and again["already_watching"] is True

    second = _watch(context, "bo@example.com")
    assert second["id"] == first["id"] and second["created_question"] is False
    assert second["watchers"] == 2
    assert answering["calls"] == 1, "a shared question is answered once"

    stored = artifacts.get(context, first["id"])
    assert stored["kind"] == "question"
    assert stored["payload"]["watch"]["fingerprint"]


def test_an_unchanged_fingerprint_asks_no_model_and_a_changed_one_versions_the_answer(
    context, answering, evidence
) -> None:
    watch = _watch(context, "ana@example.com")
    calls = answering["calls"]

    tally = watch_recheck.recheck(context, {"docs"})
    assert tally["unchanged"] == 1 and answering["calls"] == calls

    _change_sha(evidence, "b")
    answering["answer"] = "Refunds take 10 days [1]."
    tally = watch_recheck.recheck(context, {"docs"})
    assert tally["changed"] == 1

    now = watches.get_watch(context, watch["id"], "ana@example.com")
    assert now["version"] == 2 and now["unread"] == 1
    assert now["latest"]["answer"] == "Refunds take 10 days [1]."

    changes = watches.list_changes(context, watch["id"], "ana@example.com")["changes"]
    assert len(changes) == 1 and changes[0]["unread"] is True
    assert changes[0]["before"] == "Refunds take 5 days [1]."
    assert changes[0]["after"] == "Refunds take 10 days [1]."
    assert [d["path"] for d in changes[0]["documents"]["modified"]] == ["refunds.md"]

    seen = watches.update_watch(
        context, watch["id"], "ana@example.com", watches.WatchUpdate(seen=True)
    )
    assert seen["unread"] == 0


def test_a_sync_of_another_source_does_not_recheck_the_question(
    context, answering, evidence
) -> None:
    _watch(context, "ana@example.com")
    before = evidence["calls"]
    assert watch_recheck.recheck(context, {"elsewhere"})["checked"] == 0
    assert evidence["calls"] == before


def test_moved_evidence_with_the_same_answer_tells_nobody(context, answering, evidence) -> None:
    watch = _watch(context, "ana@example.com")
    _change_sha(evidence, "b")
    assert watch_recheck.recheck(context, {"docs"})["same_answer"] == 1
    assert watches.get_watch(context, watch["id"], "ana@example.com")["version"] == 1
    calls = answering["calls"]
    assert watch_recheck.recheck(context, {"docs"})["unchanged"] == 1
    assert answering["calls"] == calls, "the stored fingerprint followed the evidence"


def test_over_the_cap_a_question_waits_for_the_next_pass(context, answering, evidence) -> None:
    watch = _watch(context, "ana@example.com")
    context.config.artifacts.watch_reanswers_per_pass = 0
    _change_sha(evidence, "b")
    answering["answer"] = "Ten days."
    assert watch_recheck.recheck(context, {"docs"})["deferred"] == 1
    assert artifacts.get(context, watch["id"])["payload"]["watch"]["dirty"] is True

    context.config.artifacts.watch_reanswers_per_pass = 8
    assert watch_recheck.recheck(context, {"elsewhere"})["changed"] == 1


def test_deleting_tells_every_other_watcher_and_ends_their_watches(
    context, answering, evidence
) -> None:
    watch = _watch(context, "ana@example.com")
    _watch(context, "bo@example.com")
    artifacts.delete(context, watch["id"], "ana@example.com")

    with pytest.raises(ArtifactNotFound):
        artifacts.get(context, watch["id"])
    told = watch_notices.list_notices(context, "bo@example.com")
    assert told["unread"] == 1
    notice = told["notices"][0]
    assert notice["reason"] == "deleted" and notice["actor"] == "ana@example.com"
    assert notice["question"] == "How long do refunds take?"
    assert notice["last_answer"] == "Refunds take 5 days [1]."
    assert watch_notices.list_notices(context, "ana@example.com")["notices"] == []
    assert watches.list_watches(context, "bo@example.com")["watches"] == []

    watch_notices.mark_notices_read(context, "bo@example.com")
    assert watch_notices.list_notices(context, "bo@example.com")["unread"] == 0


def test_archiving_pauses_and_restoring_resumes(context, answering, evidence) -> None:
    watch = _watch(context, "ana@example.com")
    _watch(context, "bo@example.com")
    selection = artifact_lifecycle.Selection(ids=[watch["id"]])
    artifact_lifecycle.archive(context, selection, principal="ana@example.com")

    paused = watches.list_watches(context, "bo@example.com")["watches"][0]
    assert paused["state"] == "paused" and paused["pause_reason"] == "archived"
    notice = watch_notices.list_notices(context, "bo@example.com")["notices"][0]
    assert notice["reason"] == "archived" and notice["restorable"] is True
    assert watch_recheck.recheck(context, None)["checked"] == 0, "an archived question waits"

    artifact_lifecycle.restore(context, selection, principal="ana@example.com")
    resumed = watches.list_watches(context, "bo@example.com")["watches"][0]
    assert resumed["state"] == "active"
    notices = watch_notices.list_notices(context, "bo@example.com")["notices"]
    reasons = [n["reason"] for n in notices]
    assert reasons == ["restored", "archived"]


def test_a_bulk_delete_counts_watchers_first_and_batches_its_notices(
    context, answering, evidence
) -> None:
    one = _watch(context, "ana@example.com", "How long do refunds take?")
    two = _watch(context, "ana@example.com", "Who approves refunds?")
    _watch(context, "bo@example.com", "How long do refunds take?")
    _watch(context, "bo@example.com", "Who approves refunds?")
    selection = artifact_lifecycle.Selection(ids=[one["id"], two["id"]])

    dry = artifact_lifecycle.delete_many(
        context, selection, principal="ana@example.com", dry_run=True
    )
    assert dry["watchers"] == 2
    artifact_lifecycle.delete_many(context, selection, principal="ana@example.com")
    notices = watch_notices.list_notices(context, "bo@example.com")["notices"]
    assert {n["reason"] for n in notices} == {"deleted_bulk"}
    assert len({n["batch_id"] for n in notices}) == 1 and notices[0]["batch_id"]


def test_unwatch_is_the_callers_own_and_idempotent(context, answering, evidence) -> None:
    watch = _watch(context, "ana@example.com")
    _watch(context, "bo@example.com")
    assert watches.unwatch(context, watch["id"], "bo@example.com")["status"] == "unwatched"
    assert watches.unwatch(context, watch["id"], "bo@example.com")["status"] == "not watching"
    assert watches.list_watches(context, "ana@example.com")["watches"][0]["watchers"] == 1
    assert artifacts.get(context, watch["id"])["kind"] == "question"

    _watch(context, "ana@example.com", "Who approves refunds?")
    gone = watches.unwatch(context, "all", "ana@example.com")
    assert len(gone["unwatched"]) == 2
    assert watches.list_watches(context, "ana@example.com")["watches"] == []


def test_any_artifact_can_be_watched_for_removal(context, answering, evidence) -> None:
    report = artifacts.save(
        context,
        artifacts.SaveRequest(
            kind="report", title="Refund notes", markdown="Five days.", principal="ana@example.com"
        ),
    )
    watched = watches.watch(
        context, watches.WatchRequest(artifact_id=report["id"], principal="bo@example.com")
    )
    assert watched["kind"] == "report" and watched["created_question"] is False
    artifacts.delete(context, report["id"], "ana@example.com")
    notice = watch_notices.list_notices(context, "bo@example.com")["notices"][0]
    assert notice["title"] == "Refund notes" and notice["reason"] == "deleted"


def test_losing_access_pauses_only_that_persons_watches(context, answering, evidence) -> None:
    watch = _watch(context, "ana@example.com")
    _watch(context, "bo@example.com")
    assert watch_notices.pause_principal(context, "bo@example.com") == 1
    bo = watches.list_watches(context, "bo@example.com")["watches"][0]
    assert bo["state"] == "paused" and bo["pause_reason"] == "access_lost"
    notice = watch_notices.list_notices(context, "bo@example.com")["notices"][0]
    assert notice["reason"] == "access_lost" and notice["question"] is None
    assert watches.get_watch(context, watch["id"], "ana@example.com")["state"] == "active"
    assert watch_notices.list_notices(context, "ana@example.com")["notices"] == []

    assert watch_notices.resume_principal(context, "bo@example.com") == 1
    assert watches.list_watches(context, "bo@example.com")["watches"][0]["state"] == "active"


def _event(context: ServiceContext, event_id: str, source: str, at: str, **details) -> None:
    context.state.execute(
        "INSERT INTO sync_events(id, source_id, event_type, status, started_at, finished_at, "
        "details_json) VALUES(?,?,?,?,?,?,?)",
        (event_id, source, "sync.completed", "healthy", at, at, json.dumps(details)),
    )


def test_the_change_feed_starts_now_and_hands_each_sync_over_once(context) -> None:
    kb = context.config.knowledge_base_id
    _event(context, "000001", "docs", "2026-12-01T00:00:00+00:00", indexed_artifacts=1)
    assert change_feed.pending(context.state, kb, "test") == [], "a new consumer starts now"

    _event(context, "000002", "docs", "2026-12-02T00:00:00+00:00", indexed_artifacts=0)
    _event(context, "000003", "web", "2026-12-02T00:00:00+00:00", indexed_artifacts=2)
    seen: list[list[str]] = []
    feed = change_feed.Runner(context.state, kb)
    feed.register("test", lambda changes: seen.append([c.id for c in changes]))
    assert feed.tick() == {"test": 2}
    assert seen == [["000002", "000003"]]
    assert feed.tick() == {"test": 0}

    changes = [
        change_feed.Change("a", "docs", "healthy", "t", {"indexed_artifacts": 0}),
        change_feed.Change("b", "web", "healthy", "t", {"removed_artifacts": 1}),
        change_feed.Change("c", "old", "healthy", "t", {}),
    ]
    assert [c.changed_content for c in changes] == [False, True, True]


def test_a_failing_consumer_waits_then_sets_the_event_aside_and_goes_on(context) -> None:
    kb = context.config.knowledge_base_id
    feed = change_feed.Runner(context.state, kb, retry_seconds=(0, 0))
    calls: list[list[str]] = []

    def broken(changes):
        calls.append([change.id for change in changes])
        if "bad" in calls[-1]:
            raise RuntimeError("down")

    feed.register("broken", broken)
    feed.tick()
    at = datetime.now(UTC).isoformat()
    _event(context, "bad", "docs", at, indexed_artifacts=1)
    for _ in range(5):
        feed.tick()
    assert calls == [["bad"]] * 3, "tried three times in all, then set aside"
    _event(context, "good", "docs", at, indexed_artifacts=1)
    assert feed.tick() == {"broken": 1}
    row = context.state.rows("SELECT state, attempts, error FROM change_acks WHERE event_id='bad'")
    assert dict(row[0]) == {"state": "set_aside", "attempts": 3, "error": "RuntimeError: down"}


def test_a_failing_consumer_is_not_asked_again_before_its_wait(context) -> None:
    feed = change_feed.Runner(context.state, context.config.knowledge_base_id)
    calls: list[int] = []

    def broken(changes):
        calls.append(len(changes))
        raise RuntimeError("down")

    feed.register("broken", broken)
    feed.tick()
    _event(context, "one", "docs", datetime.now(UTC).isoformat(), indexed_artifacts=1)
    feed.tick()
    feed.tick()
    assert calls == [1]


def test_two_changes_saved_in_the_opposite_order_to_their_times_both_arrive(context) -> None:
    kb = context.config.knowledge_base_id
    seen: dict[str, list[str]] = {"a": [], "b": []}
    feed = change_feed.Runner(context.state, kb)
    for name, box in seen.items():
        feed.register(name, lambda changes, box=box: box.extend(c.id for c in changes))
    feed.tick()
    _event(context, "later", "docs", "2027-03-01T10:00:05+00:00", indexed_artifacts=1)
    feed.tick()
    _event(context, "earlier", "docs", "2027-03-01T10:00:00+00:00", indexed_artifacts=1)
    feed.tick()
    assert seen == {"a": ["later", "earlier"], "b": ["later", "earlier"]}


def test_a_reader_looks_back_a_little_each_time_and_at_everything_now_and_then(
    context, monkeypatch
) -> None:
    kb = context.config.knowledge_base_id
    state = context.state
    reads: list[str] = []
    real = state.rows

    def rows(sql, params=()):
        if "FROM sync_events e LEFT JOIN" in sql:
            reads.append(params[2])
        return real(sql, params)

    monkeypatch.setattr(state, "rows", rows)
    change_feed.pending(state, kb, "bounded")
    assert change_feed.pending(state, kb, "bounded") == []
    _event(context, "new", "docs", datetime.now(UTC).isoformat(), indexed_artifacts=1)
    _event(context, "old-stamp", "docs", "2026-01-02T00:00:00Z", indexed_artifacts=1)
    found = change_feed.pending(state, kb, "bounded")
    assert [change.id for change in found] == ["new"]
    assert reads[0] == "" and reads[1] > "2026-01-02", "only the first read goes over them all"
    change_feed.acknowledge(state, "bounded", found)

    monkeypatch.setattr(change_feed, "SWEEP_SECONDS", -1.0)
    assert [c.id for c in change_feed.pending(state, kb, "bounded")] == ["old-stamp"]
    assert [c.id for c in change_feed.pending(state, kb, "bounded")] == ["old-stamp"]


def test_a_position_from_before_carries_over_once(context) -> None:
    kb = context.config.knowledge_base_id
    _event(context, "read", "docs", "2026-12-01T00:00:00+00:00", indexed_artifacts=1)
    _event(context, "unread", "docs", "2026-12-02T00:00:00+00:00", indexed_artifacts=1)
    context.state.execute(
        "INSERT INTO change_cursors(consumer, kb_id, position_at, position_id, updated_at) "
        "VALUES('old',?,?,?,?)",
        (kb, "2026-12-01T00:00:00+00:00", "read", "2026-12-01T00:00:00+00:00"),
    )
    assert [c.id for c in change_feed.pending(context.state, kb, "old")] == ["unread"]


def test_a_persons_edit_during_a_re_check_survives(context, answering, evidence) -> None:
    watch_id = _watch(context, "ana@example.com")["id"]
    watch_recheck.recheck(context, {"docs"})
    evidence["entries"][0]["sha256"] = "b"
    answering["answer"] = "Refunds take 9 days [1]."
    real, edits = watch_recheck._answer, []

    def edited_meanwhile(*args, **kwargs):
        found = real(*args, **kwargs)
        if not edits:
            edits.append(1)
            row = context.state.rows(
                "SELECT payload_json FROM saved_artifacts WHERE id=?", (watch_id,)
            )
            payload = {**json.loads(row[0]["payload_json"]), "note": "by hand"}
            context.state.execute(
                "UPDATE saved_artifacts SET payload_json=? WHERE id=?",
                (json.dumps(payload), watch_id),
            )
        return found

    watch_recheck._answer = edited_meanwhile
    try:
        watch_recheck.recheck(context, {"docs"})
    finally:
        watch_recheck._answer = real
    row = context.state.rows("SELECT payload_json FROM saved_artifacts WHERE id=?", (watch_id,))
    payload = json.loads(row[0]["payload_json"])
    assert payload["note"] == "by hand"
    assert payload["answer"].startswith("Refunds take 9 days"), "the re-check tried once more"


def test_the_consumer_ignores_the_artifacts_source(context, answering, evidence) -> None:
    _watch(context, "ana@example.com")
    before = evidence["calls"]
    only_artifacts = [change_feed.Change("x", "artifacts", "healthy", "t", {})]
    assert watch_recheck.consume(context, only_artifacts) == {"checked": 0}
    assert evidence["calls"] == before
    docs = [change_feed.Change("y", "docs", "healthy", "t", {"indexed_artifacts": 1})]
    assert watch_recheck.consume(context, docs)["checked"] == 1


def test_http_and_mcp_are_one_operation(loaded_config, answering, evidence) -> None:
    from fastapi.testclient import TestClient

    from pheasant.mcp_server.tools import PheasantTools

    app = create_app(config=loaded_config)
    client = TestClient(app)
    tools = PheasantTools(loaded_config)
    tools.services = ServiceContext(
        config=app.state.config, state=app.state.state, searcher=None, graph=None
    )
    kb = loaded_config.knowledge_base_id

    made = client.post(
        "/watches", json={"question": "How long do refunds take?", "principal": "ana@x.com"}
    )
    assert made.status_code == 200, made.text
    watch_id = made.json()["id"]
    joined = tools.watch_question(kb, question="how long do refunds take?", principal="bo@x.com")
    assert joined["id"] == watch_id and joined["watchers"] == 2

    over_http = client.get("/watches", params={"principal": "bo@x.com"}).json()
    over_mcp = tools.list_watches(kb, principal="bo@x.com")
    assert over_http == over_mcp

    _change_sha(evidence, "b")
    answering["answer"] = "Ten days."
    watch_recheck.recheck(tools.services, {"docs"})
    changes = client.get(f"/watches/{watch_id}/changes", params={"principal": "bo@x.com"})
    assert changes.json() == tools.list_watch_changes(kb, watch_id, principal="bo@x.com")
    assert changes.json()["changes"][0]["after"] == "Ten days."

    seen = client.patch(f"/watches/{watch_id}", json={"seen": True, "principal": "bo@x.com"})
    assert seen.json()["unread"] == 0
    paused = tools.update_watch(kb, watch_id, state="paused", principal="bo@x.com")
    assert paused["state"] == "paused"

    missing_http = client.get("/watches/nope", params={"principal": "bo@x.com"})
    assert missing_http.status_code == 404
    with pytest.raises(Exception) as missing_mcp:
        tools.update_watch(kb, "nope", seen=True, principal="bo@x.com")
    assert str(missing_mcp.value) in missing_http.text

    artifacts.delete(tools.services, watch_id, "ana@x.com")
    notices_http = client.get("/watches/notices", params={"principal": "bo@x.com"}).json()
    assert notices_http == tools.list_watch_notices(kb, principal="bo@x.com")
    assert notices_http["notices"][0]["reason"] == "deleted"
    read = client.post("/watches/notices/read", json={"principal": "bo@x.com"}).json()
    assert read["unread"] == 0
    assert tools.list_watch_notices(kb, principal="bo@x.com")["unread"] == 0

    gone = client.delete(f"/watches/{watch_id}", params={"principal": "bo@x.com"}).json()
    assert gone["status"] == "not watching"
    assert tools.unwatch(kb, watch_id, principal="bo@x.com") == gone


def test_a_saved_artifact_is_watched_from_its_own_route(loaded_config, answering) -> None:
    from fastapi.testclient import TestClient

    app = create_app(config=loaded_config)
    client = TestClient(app)
    context = ServiceContext(
        config=app.state.config, state=app.state.state, searcher=None, graph=None
    )
    report = artifacts.save(
        context,
        artifacts.SaveRequest(kind="report", title="Notes", markdown="Hi.", principal="ana@x.com"),
    )
    on = client.post(f"/artifacts/{report['id']}/watch", params={"principal": "bo@x.com"})
    assert on.status_code == 200 and on.json()["kind"] == "report"
    off = client.delete(f"/artifacts/{report['id']}/watch", params={"principal": "bo@x.com"})
    assert off.json()["status"] == "unwatched"


def test_watching_can_be_turned_off(context, answering, evidence) -> None:
    context.config.artifacts.watches_enabled = False
    with pytest.raises(Exception, match="(?i)watch"):
        _watch(context, "ana@example.com")


def test_at_watch_in_the_chat_keeps_the_answer_as_a_watched_question(
    loaded_config, answering, evidence
) -> None:
    from fastapi.testclient import TestClient

    client = TestClient(create_app(config=loaded_config))
    asked = client.post("/assistant/chat", json={"question": "@watch How long do refunds take?"})
    assert asked.status_code == 200, asked.text
    kept = asked.json()["watch"]
    assert kept["question"] == "How long do refunds take?"
    assert kept["created_question"] is True
    assert answering["calls"] == 1
    listed = client.get("/watches").json()
    assert [w["id"] for w in listed["watches"]] == [kept["id"]]

    again = client.post(
        "/assistant/chat",
        json={
            "question": "@watch",
            "history": [{"question": "Who approves refunds?", "answer": "Finance."}],
        },
    ).json()
    assert again["watch"]["question"] == "Who approves refunds?"
    assert answering["calls"] == 2
    assert len(client.get("/watches").json()["watches"]) == 2


def test_at_unwatch_in_the_chat_ends_the_callers_watch_without_a_model(
    loaded_config, evidence
) -> None:
    from fastapi.testclient import TestClient

    loaded_config.assistant.provider = "none"
    app = create_app(config=loaded_config)
    client = TestClient(app)
    context = ServiceContext(
        config=app.state.config, state=app.state.state, searcher=None, graph=None
    )
    answer = {"answer": "Refunds take 5 days.", "citations": []}
    for question in ("How long do refunds take?", "Who approves refunds?"):
        watches.watch(context, watches.WatchRequest(question=question, answer=answer))

    def ask(question: str, **extra: Any) -> dict[str, Any]:
        response = client.post("/assistant/chat", json={"question": question, **extra})
        assert response.status_code == 200, response.text
        return response.json()

    ended = ask("@unwatch how long do refunds take?")
    assert ended["route"]["intent"] == "unwatch"
    assert ended["citations"] == []
    assert len(ended["unwatch"]["unwatched"]) == 1
    assert ended["answer"].startswith("Stopped watching")
    assert "You were not watching" in ask("@unwatch how long do refunds take?")["answer"]
    previous = ask("@unwatch", history=[{"question": "Who approves refunds?", "answer": "x"}])
    assert len(previous["unwatch"]["unwatched"]) == 1
    assert client.get("/watches").json()["watches"] == []
    assert "Say what to stop watching" in ask("@unwatch")["answer"]


def test_unwatch_words_matches_only_the_callers_questions(context, answering, evidence) -> None:
    _watch(context, "ana@x.com")
    _watch(context, "bo@x.com")
    ended = watches.unwatch_words(context, "HOW long do refunds   take?", "ana@x.com")
    assert len(ended["unwatched"]) == 1
    assert watches.list_watches(context, "bo@x.com")["watches"]
    assert watches.unwatch_words(context, "all", "bo@x.com")["status"] == "unwatched"
