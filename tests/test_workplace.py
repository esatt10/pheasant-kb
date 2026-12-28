from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import time
from pathlib import Path

import pytest

pytest.importorskip("pheasant_workplace")

from pheasant_workplace import conversation, delivery, service, slack, store, teams  # noqa: E402
from pheasant_workplace import http as workplace_http  # noqa: E402
from pheasant_workplace.permissions import HTTP, PUBLIC  # noqa: E402

from pheasant.config.loader import load_config  # noqa: E402
from pheasant.extensions import extension_public_paths  # noqa: E402
from pheasant.mcp_server.tools import PheasantTools  # noqa: E402
from pheasant.persistence import change_events, gap_store  # noqa: E402

SECRET = "test-signing-secret"


def _region(tmp_path: Path):
    state, exports, workspace = (tmp_path / n for n in ("state", "exports", "workspace"))
    for folder in (state, exports, workspace):
        folder.mkdir()
    path = tmp_path / "pheasant.yaml"
    path.write_text(
        "pheasant:\n"
        "  name: workplace-test\n"
        "  defaults: standalone\n"
        f'  state_path: "{state.as_posix()}"\n'
        f'  exports_path: "{exports.as_posix()}"\n'
        f'  workspace_root: "{workspace.as_posix()}"\n'
        "security:\n"
        f'  allow_workspace_roots: ["{workspace.as_posix()}"]\n'
        "sync:\n"
        "  scheduler:\n"
        "    enabled: false\n"
        "    startup_sync: false\n"
        "artifacts:\n"
        "  index_on_save: false\n"
        "sources: []\n",
        encoding="utf-8",
    )
    config = load_config(path)
    return config, PheasantTools(config)


@pytest.fixture()
def region(tmp_path):
    return _region(tmp_path)


@pytest.fixture()
def slack_api(monkeypatch):
    monkeypatch.setenv(slack.SIGNING_SECRET_ENV, SECRET)
    monkeypatch.setenv(slack.BOT_TOKEN_ENV, "xoxb-test")
    calls: list[tuple[str, dict]] = []

    def fake(method, data, token, timeout=15.0):
        calls.append((method, dict(data)))
        if method == "conversations.open":
            return {"ok": True, "channel": {"id": "D-DM"}}
        if method == "conversations.replies":
            return {
                "ok": True,
                "messages": [
                    {"user": "U1", "text": "How do refunds work?"},
                    {"user": "U2", "text": "Within 30 days, see the policy."},
                    {"user": "U1", "text": "<@BOT> save"},
                ],
            }
        if method == "users.info":
            return {"ok": True, "user": {"real_name": "Pat"}}
        if method == "auth.test":
            return {"ok": True, "user_id": "BOT"}
        return {"ok": True, "ts": f"ts-{len(calls)}"}

    monkeypatch.setattr(slack, "_post", fake)
    return calls


@pytest.fixture()
def inline(monkeypatch):
    monkeypatch.setattr(workplace_http, "_in_background", lambda work: work())


@pytest.fixture()
def answers(monkeypatch):
    seen: list = []

    def fake(context, request):
        seen.append(request)
        return {
            "answer": "Refunds take 30 days [1]. The old memo said 14 [2].",
            "citations": [
                {"index": 1, "title": "Refund policy", "source_id": "policies"},
                {"index": 2, "title": "Old memo", "source_id": "archive"},
            ],
        }

    import pheasant.services.assistant as assistant

    monkeypatch.setattr(assistant, "answer", fake)
    return seen


def _signed(payload: dict, *, secret: str = SECRET, at: int | None = None) -> tuple[bytes, dict]:
    body = json.dumps(payload).encode("utf-8")
    stamp = str(at if at is not None else int(time.time()))
    digest = hmac.new(secret.encode(), b"v0:" + stamp.encode() + b":" + body, hashlib.sha256)
    return body, {
        "x-slack-request-timestamp": stamp,
        "x-slack-signature": "v0=" + digest.hexdigest(),
        "content-type": "application/json",
    }


def _event(text: str, *, event_id: str, channel: str = "C1", im: bool = False) -> dict:
    event = {"type": "message" if im else "app_mention", "user": "U1", "text": text}
    event.update(channel=channel, ts="100.1")
    if im:
        event["channel_type"] = "im"
    return {"type": "event_callback", "team_id": "T1", "event_id": event_id, "event": event}


def _drive(config, steps):
    import httpx2

    from pheasant.api.app import create_app

    app = create_app(config)

    async def scenario():
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                return await steps(client)

    return asyncio.run(scenario())


def _posted(calls, method="chat.postMessage") -> list[str]:
    return [data.get("text", "") for name, data in calls if name == method]


def test_public_paths_are_the_webhooks_and_have_permissions():
    assert set(PUBLIC) <= {path for _method, path in HTTP}
    assert extension_public_paths() >= set(PUBLIC)


def test_slack_signature_is_checked_before_anything_is_read(region, slack_api, monkeypatch):
    config, _tools = region
    challenge = {"type": "url_verification", "challenge": "abc"}

    async def steps(client):
        body, headers = _signed(challenge)
        good = await client.post("/workplace/slack/events", content=body, headers=headers)
        forged = await client.post(
            "/workplace/slack/events",
            content=body,
            headers={**headers, "x-slack-signature": "v0=00"},
        )
        stale_body, stale = _signed(challenge, at=int(time.time()) - 3600)
        old = await client.post("/workplace/slack/events", content=stale_body, headers=stale)
        monkeypatch.delenv(slack.SIGNING_SECRET_ENV)
        off = await client.post("/workplace/slack/events", content=body, headers=headers)
        return good, forged, old, off

    good, forged, old, off = _drive(config, steps)
    assert good.status_code == 200 and good.json() == {"challenge": "abc"}
    assert forged.status_code == 401
    assert old.status_code == 401
    assert off.status_code == 503


def test_unlinked_person_gets_a_private_code_then_answers_after_claiming(
    region, slack_api, inline, answers
):
    config, _tools = region

    async def steps(client):
        body, headers = _signed(_event("refunds?", event_id="E1", im=True))
        await client.post("/workplace/slack/events", content=body, headers=headers)
        offer = _posted(slack_api, "chat.postEphemeral")[-1]
        code = re.search(r"[0-9A-F]{6}-[0-9A-F]{6}", offer).group(0)
        described = await client.get("/workplace/links/code", params={"code": code})
        claimed = await client.post("/workplace/links/claim", json={"code": code})
        again = await client.post("/workplace/links/claim", json={"code": code})
        body, headers = _signed(_event("How do refunds work?", event_id="E2", im=True))
        await client.post("/workplace/slack/events", content=body, headers=headers)
        mine = await client.get("/workplace/delivery")
        return described, claimed, again, mine

    described, claimed, again, mine = _drive(config, steps)
    assert described.json()["user_id"] == "U1"
    assert claimed.status_code == 200 and claimed.json()["link"]["principal"] == "local"
    assert again.status_code == 404
    assert len(answers) == 1 and answers[0].question == "How do refunds work?"
    assert answers[0].channel == "slack"
    final = _posted(slack_api, "chat.update")[-1]
    assert "Refunds take 30 days" in final and "*Sources*" in final
    assert mine.json()["destinations"][0]["user_id"] == "U1"


def test_in_a_channel_an_unlinked_person_is_asked_to_message_the_bot(
    region, slack_api, inline, answers
):
    config, tools = region
    service.bind_channel(tools.services, "slack", "C1", label="support", sources=[])

    async def steps(client):
        body, headers = _signed(_event("refunds?", event_id="E9"))
        await client.post("/workplace/slack/events", content=body, headers=headers)

    _drive(config, steps)
    assert _posted(slack_api, "chat.postEphemeral")
    assert not answers


def test_an_unbound_channel_is_refused_and_a_replay_is_answered_once(
    region, slack_api, inline, answers
):
    config, tools = region
    store.put_link(
        tools.services,
        store.Link(
            "slack", "T1", "U1", "local", {"roles": ["Admin"]}, "Pat", "local", store.now_iso()
        ),
    )

    async def steps(client):
        body, headers = _signed(_event("refunds?", event_id="E3"))
        await client.post("/workplace/slack/events", content=body, headers=headers)
        refused = list(_posted(slack_api))
        service.bind_channel(tools.services, "slack", "C1", sources=["policies"])
        body, headers = _signed(_event("refunds?", event_id="E4"))
        for _ in range(3):
            await client.post("/workplace/slack/events", content=body, headers=headers)
        return refused

    refused = _drive(config, steps)
    assert "isn't connected" in refused[-1]
    assert len(answers) == 1
    assert answers[0].source_names == ["policies"]


def test_a_channel_shows_only_citations_from_its_own_sources():
    result = {
        "answer": "Refunds take 30 days [1]. The old memo said 14 [2].",
        "citations": [
            {"index": 1, "title": "Refund policy", "source_id": "kb2~policies"},
            {"index": 2, "title": "Old memo", "source_id": "archive"},
        ],
    }
    text = conversation.format_answer(result, ["policies"])
    assert "Refund policy" in text and "Old memo" not in text
    assert "[2]" not in text and "[1]" in text
    everything = conversation.format_answer(result, None)
    assert "Old memo" in everything


def test_removing_access_stops_answers(region, slack_api, inline, answers, monkeypatch):
    config, tools = region
    store.put_link(
        tools.services,
        store.Link(
            "slack", "T1", "U1", "pat", {"roles": ["Reader"]}, "Pat", "pat", store.now_iso()
        ),
    )
    monkeypatch.setattr(conversation, "current_access", lambda identity, _service=None: None)
    incoming = conversation.Incoming("slack", "T1", "D1", "U1", "refunds?", "1", direct=True)
    conversation.handle(tools.services, incoming, slack.Outlet("D1", "1", "U1"))
    assert "removed" in _posted(slack_api)[-1]
    assert not answers


def test_save_needs_contributor_and_keeps_the_thread(region, slack_api, monkeypatch):
    config, tools = region
    service.bind_channel(tools.services, "slack", "C1", sources=[], save_source="threads")
    reader = store.Link(
        "slack", "T1", "U1", "pat", {"roles": ["Reader"]}, "Pat", "pat", store.now_iso()
    )
    store.put_link(tools.services, reader)
    incoming = conversation.Incoming("slack", "T1", "C1", "U1", "save", "100.1")
    outlet = slack.Outlet("C1", "100.1", "U1")
    conversation.handle(tools.services, incoming, outlet)
    assert "Contributor" in _posted(slack_api)[-1]

    import pheasant.services.attachments as attachments

    monkeypatch.setattr(attachments, "archive_start", lambda context, source: {"status": "queued"})
    admin = store.Link(
        "slack", "T1", "U1", "local", {"roles": ["Admin"]}, "Pat", "local", store.now_iso()
    )
    store.put_link(tools.services, admin)
    conversation.handle(tools.services, incoming, outlet)
    assert "Saved 2 messages to *threads*" in _posted(slack_api)[-1]
    saved = list((Path(config.state_path) / "uploads").rglob("*.md"))
    assert saved and "Within 30 days" in saved[0].read_text(encoding="utf-8")


def test_binding_routes_round_trip(region):
    config, _tools = region

    async def steps(client):
        put = await client.put(
            "/workplace/bindings",
            json={
                "platform": "teams",
                "channel_id": "19:abc",
                "label": "ops",
                "sources": ["runbooks"],
            },
        )
        bad = await client.put("/workplace/bindings", json={"platform": "irc", "channel_id": "#x"})
        listed = await client.get("/workplace/bindings")
        gone = await client.delete(
            "/workplace/bindings", params={"platform": "teams", "channel_id": "19:abc"}
        )
        after = await client.get("/workplace/bindings")
        return put, bad, listed, gone, after

    put, bad, listed, gone, after = _drive(config, steps)
    assert put.status_code == 200
    assert bad.status_code in (400, 422)
    assert listed.json()["bindings"][0]["sources"] == ["runbooks"]
    assert gone.status_code == 200 and after.json()["bindings"] == []


def _notice(services, notice_id: str, principal: str = "pat") -> None:
    services.state.execute(
        "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, question, title, reason, "
        "created_at) VALUES(?,?,?,?,?,?,?,?)",
        (
            notice_id,
            services.config.knowledge_base_id,
            principal,
            "q-1",
            "How do refunds work?",
            None,
            "artifact_deleted",
            store.now_iso(),
        ),
    )
    change_events.noticed(
        services.state, [(notice_id, services.config.knowledge_base_id, principal)]
    )


def test_a_notice_reaches_the_linked_account_once(region, slack_api):
    _config, tools = region
    services = tools.services
    _notice(services, "wn-old")
    delivery.run_once(services)
    store.put_delivery(services, "pat", "slack", "T1", "U1", ["watch_notice"])
    _notice(services, "wn-new")
    first = delivery.run_once(services)
    second = delivery.run_once(services)
    sent = _posted(slack_api)
    assert first["sent"] == 1 and second["sent"] == 0
    assert len(sent) == 1 and "How do refunds work?" in sent[0]
    assert store.recent_deliveries(services, "pat")[0]["status"] == "sent"


def test_an_assigned_gap_reaches_its_new_owner(region, slack_api):
    _config, tools = region
    services = tools.services
    delivery.run_once(services)
    store.put_delivery(services, "pat", "slack", "T1", "U1", ["gap_assigned"])
    at = store.now_iso()
    for event_id, owner in (("ge-1", "pat"), ("ge-2", "sam")):
        gap_store.add_event(
            services.state,
            event_id=event_id,
            gap_id="g-1",
            kb_id=services.config.knowledge_base_id,
            at=at,
            actor="lee",
            action="assign",
            detail={"owner": owner},
        )
    assert delivery.run_once(services)["sent"] == 1
    assert "assigned to you" in _posted(slack_api)[-1]


def test_quiet_hours_hold_a_notice(region, slack_api):
    _config, tools = region
    services = tools.services
    delivery.run_once(services)
    store.put_delivery(
        services, "pat", "slack", "T1", "U1", ["watch_notice"], "00:00", "23:59", "UTC"
    )
    _notice(services, "wn-quiet")
    held = delivery.run_once(services)
    assert held["sent"] == 0 and not _posted(slack_api)
    store.put_delivery(services, "pat", "slack", "T1", "U1", ["watch_notice"])
    assert delivery.run_once(services)["sent"] == 1


def test_quiet_hours_span_midnight():
    window = {"quiet_start": "22:00", "quiet_end": "07:00", "tz": "UTC"}
    from datetime import UTC, datetime

    assert delivery.quiet(window, datetime(2026, 12, 13, 23, 30, tzinfo=UTC))
    assert delivery.quiet(window, datetime(2026, 12, 13, 6, 59, tzinfo=UTC))
    assert not delivery.quiet(window, datetime(2026, 12, 13, 12, 0, tzinfo=UTC))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def test_teams_token_is_verified_against_the_bot_frameworks_keys(monkeypatch):
    rsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.rsa")
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    jwk = {
        "kid": "k1",
        "kty": "RSA",
        "n": _b64(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": _b64(numbers.e.to_bytes(3, "big")),
        "endorsements": ["msteams"],
    }
    monkeypatch.setenv(teams.APP_ID_ENV, "app-1")
    monkeypatch.setattr(teams, "_signing_keys", lambda force=False: {"k1": jwk})
    activity = {"channelId": "msteams", "serviceUrl": "https://smba.example/"}
    now = time.time()

    def token(**claims):
        body = {
            "iss": teams.ISSUER,
            "aud": "app-1",
            "exp": now + 300,
            "nbf": now - 10,
            "serviceurl": "https://smba.example/",
            **claims,
        }
        head = _b64(json.dumps({"alg": "RS256", "kid": "k1"}).encode())
        payload = _b64(json.dumps(body).encode())
        signature = key.sign(f"{head}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"Bearer {head}.{payload}.{_b64(signature)}"

    assert teams.verify(token(), activity, now=now)
    assert not teams.verify(token(aud="someone-else"), activity, now=now)
    assert not teams.verify(token(exp=now - 3600), activity, now=now)
    assert not teams.verify(token(serviceurl="https://evil.example/"), activity, now=now)
    assert not teams.verify(token()[:-4] + "AAAA", activity, now=now)
    assert not teams.verify(None, activity, now=now)


def _one_notice(region, slack_api):
    services = region[1].services
    delivery.run_once(services)
    store.put_delivery(services, "pat", "slack", "T1", "U1", ["watch_notice"])
    _notice(services, "wn-crash")
    delivery.collect(services, "")
    return services


def test_a_notice_cut_off_while_sending_is_not_sure_and_never_sent_again(region, slack_api):
    services = _one_notice(region, slack_api)
    row = store.pending(services)[0]
    assert store.start_sending(services, row["notice_key"], row["platform"])
    services.state.execute(
        "UPDATE workplace_deliveries SET sending_at='2026-01-01T00:00:00+00:00' "
        "WHERE status='sending'"
    )
    first, second = delivery.run_once(services), delivery.run_once(services)
    assert (first["not_sure"], first["sent"], second["sent"]) == (1, 0, 0)
    assert not _posted(slack_api)
    assert store.recent_deliveries(services, "pat")[0]["status"] == "not_sure"


def test_a_dropped_connection_while_sending_is_not_sure(region, slack_api, monkeypatch):
    services = _one_notice(region, slack_api)

    def dropped(_services, _row, _destination):
        raise RuntimeError("slack did not answer") from TimeoutError("timed out")

    monkeypatch.setattr(delivery, "send", dropped)
    assert delivery.run_once(services)["not_sure"] == 1
    assert store.recent_deliveries(services, "pat")[0]["status"] == "not_sure"


def test_a_person_confirms_a_finding_from_chat(region):
    from pheasant.security.identity import Identity
    from pheasant.services import findings

    _config, tools = region
    services = tools.services
    tools.state.execute(
        "INSERT INTO sources(id, knowledge_base_id, name, type, path, enabled, config_json) "
        "SELECT 'docs', id, 'docs', 'markdown_folder', '/x', 1, '{}' FROM knowledge_bases LIMIT 1"
    )
    tools.state.execute(
        "INSERT INTO artifacts(id, source_id, type, path, relative_path, sha256, status) "
        "VALUES('file:docs:a.md','docs','markdown','a.md','a.md','s1','indexed')"
    )
    note = findings.leave(
        services,
        findings.LeaveRequest(
            findings.parse(
                [
                    {
                        "text": "Refunds take thirty days",
                        "evidence": [{"source": "docs", "path": "a.md"}],
                    }
                ]
            ),
            agent="codex",
        ),
    )["findings"][0]
    said: list[str] = []

    class Outlet:
        platform = "slack"

        def post(self, text: str, parts: object = None, base: str = "") -> str:
            said.append(text)
            return "1"

        update = private = post

    def say(text: str, role: str = "Admin") -> str:
        who = Identity(principal="pat", method="workplace_link", roles=(role,))
        with conversation.acting_as(who):
            word, _, rest = text.partition(" ")
            from pheasant_workplace import findings as chat

            if word == "findings":
                chat.show(services, Outlet(), None, None)
            else:
                chat.decide(services, Outlet(), None, None, *chat.decision(word, rest))
        return said[-1]

    listed = say("findings")
    assert "Refunds take thirty days" in listed and "codex" in listed and "a.md" in listed
    named = re.search(r"confirm (\w+\.\d+)", listed)[1]
    short = named.split(".")[0]
    assert say(f"confirm {short}.9").startswith("Not confirmed")
    assert say(f"reject {named}").startswith("Not rejected")
    assert findings.get(services, note["id"])["state"] == "proposed"
    assert say(f"confirm {named}") == "Shared with the team."
    assert findings.get(services, note["id"])["state"] == "shared"
    assert "isn't waiting" in say(f"confirm {named}")
    from pheasant_workplace import findings as chat

    assert chat.decision("confirm", "that the invoice is right") is None
