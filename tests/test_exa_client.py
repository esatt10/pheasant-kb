from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pheasant.outbound import GATE
from pheasant.persistence import exa_calls
from pheasant.persistence.state_store import StateStore
from pheasant.web import exa
from pheasant.web.search import SearchHit, SearchUnavailable
from tests.fake_exa import FakeExa


def _client(fake: FakeExa, calls: list, **kwargs) -> exa.ExaClient:
    return exa.ExaClient(
        "secret-key",
        transport=fake,
        recorder=calls.append,
        user_identifier="u" * 32,
        sleep=lambda seconds: None,
        **kwargs,
    )


def test_the_request_body_carries_the_documented_fields():
    fake, calls = FakeExa(), []
    _client(fake, calls).search(
        "robotics startups",
        count=5,
        search_type="lite",
        category="company",
        domains=["example.com"],
        since=date(2026, 12, 1),
        until=date(2026, 12, 20),
    )
    sent = fake.requests[0]
    assert sent["method"] == "POST"
    assert sent["url"] == "https://api.exa.ai/search"
    assert "@" not in sent["url"]
    assert sent["headers"]["x-api-key"] == "secret-key"
    assert sent["body"] == {
        "query": "robotics startups",
        "type": "lite",
        "numResults": 5,
        "moderation": True,
        "contents": {"highlights": {"maxCharacters": 2000}},
        "includeDomains": ["example.com"],
        "startPublishedDate": "2026-12-01T00:00:00.000Z",
        "endPublishedDate": "2026-12-20T23:59:59.999Z",
        "category": "company",
        "userIdentifier": "u" * 32,
    }


def test_passages_off_sends_no_contents():
    fake, calls = FakeExa(), []
    _client(fake, calls).search("robotics startups", passages=False)
    assert "contents" not in fake.requests[0]["body"]


def test_an_endpoint_with_userinfo_or_http_is_refused():
    with pytest.raises(ValueError):
        exa.ExaClient("k", endpoint="http://api.exa.ai")
    with pytest.raises(ValueError):
        exa.ExaClient("k", endpoint="https://user:pw@api.exa.ai")


def test_exa_cost_is_recorded_and_a_missing_cost_is_estimated():
    fake, calls = FakeExa(), []
    result = _client(fake, calls).search("robotics startups")
    assert result.cost_micros == 7000
    assert result.request_id == "req-1"
    assert calls[-1].cost_micros == 7000
    assert calls[-1].cost_source == "exa"
    assert calls[-1].outcome == "ok"
    assert calls[-1].results == len(result.hits)
    fake = FakeExa(search="search_no_cost.json")
    result = _client(fake, calls).search("robotics startups", search_type="deep", count=12)
    assert calls[-1].cost_source == "estimate"
    assert calls[-1].cost_micros == exa.estimate_micros("deep", 12) == 14000
    assert result.cost_micros == 14000


@pytest.mark.parametrize(
    ("status", "error", "outcome"),
    [(401, exa.ExaRejected, "rejected"), (402, exa.ExaOutOfBudget, "out_of_budget")],
)
def test_refusals_raise_typed_errors(status, error, outcome):
    fake, calls = FakeExa().fail("search", status), []
    with pytest.raises(error) as raised:
        _client(fake, calls).search("robotics startups")
    assert isinstance(raised.value, SearchUnavailable)
    assert raised.value.final is True
    assert len(fake.requests) == 1
    assert calls[-1].outcome == outcome


def test_429_is_retried_once_then_recorded_as_rate_limited():
    slept: list[float] = []
    fake, calls = FakeExa().fail("search", 429, {"Retry-After": "1"}, times=2), []
    client = exa.ExaClient("k", transport=fake, recorder=calls.append, sleep=slept.append)
    with pytest.raises(exa.ExaTransient):
        client.search("robotics startups")
    assert len(fake.requests) == 2
    assert slept == [1.0]
    assert calls[-1].outcome == "rate_limited"
    assert len(calls) == 1


def test_an_open_breaker_records_circuit_open_without_a_request():
    breaker = GATE.breaker(exa.SEARCH_DESTINATION)
    for _ in range(3):
        breaker.failed()
    fake, calls = FakeExa(), []
    with pytest.raises(exa.ExaError):
        _client(fake, calls).search("robotics startups")
    assert fake.requests == []
    assert calls[-1].outcome == "circuit_open"


def test_websets_calls_go_through_their_own_breaker():
    breaker = GATE.breaker(exa.WEBSETS_DESTINATION)
    for _ in range(3):
        breaker.failed()
    fake, calls = FakeExa(), []
    client = _client(fake, calls)
    client.search("robotics startups")
    with pytest.raises(exa.ExaError):
        client.webset("ws_abc")
    assert [r["route"] for r in fake.requests] == ["search"]
    assert calls[-1].endpoint == "websets.get"
    assert calls[-1].outcome == "circuit_open"


def test_a_query_holding_an_email_is_screened_before_sending():
    fake, calls = FakeExa(), []
    _client(fake, calls).search("robotics startups contact jane.doe@example.com")
    sent = fake.requests[0]["body"]["query"]
    assert "jane.doe@example.com" not in sent
    assert "robotics" in sent
    assert calls[-1].subject == sent


def test_a_query_with_nothing_left_is_never_sent_but_is_logged():
    fake, calls = FakeExa(), []
    with pytest.raises(exa.ExaError):
        _client(fake, calls).search("jane.doe@example.com")
    assert fake.requests == []
    assert calls[-1].outcome == "rejected"
    assert calls[-1].subject == ""


def test_hits_are_deduplicated_and_carry_passages():
    hits = [
        {"url": f"https://a.example.com/{i}", "title": str(i), "highlights": ["x"]}
        for i in range(4)
    ]
    hits.append({"url": "https://a.example.com/0?utm_source=y", "title": "dup"})
    hits.append(
        {"url": "https://b.example.org/", "title": "b", "text": "body", "publishedDate": "2026"}
    )
    fake, calls = FakeExa(search={"results": hits, "costDollars": {"total": 0.007}}), []
    found = _client(fake, calls).search("robotics startups", count=4).hits
    assert [h.url for h in found] == [
        "https://a.example.com/0",
        "https://a.example.com/1",
        "https://b.example.org/",
        "https://a.example.com/2",
    ]
    assert all(h.provider == "exa" for h in found)
    assert found[2].passage == "body"
    assert found[2].published == "2026"
    first = _client(FakeExa(), calls).search("robotics startups").hits[0]
    assert first.passage == "Alpha first.\n\nAlpha second."
    assert first.snippet == "Alpha first. Alpha second."
    assert first.published.startswith("2026-12-01")
    assert first.public()["provider"] == "exa"
    assert first.as_dict() == {"url": first.url, "title": first.title, "snippet": first.snippet}
    assert SearchHit("https://x.example").public() == {
        "url": "https://x.example",
        "title": "",
        "snippet": "",
    }


def test_week_time_range_sends_a_start_date_seven_days_back():
    fake, calls = FakeExa(), []
    since = exa.since_for("week")
    _client(fake, calls).search("robotics startups", since=since)
    expected = (datetime.now(UTC).date() - timedelta(days=7)).isoformat()
    assert fake.requests[0]["body"]["startPublishedDate"] == f"{expected}T00:00:00.000Z"
    assert exa.since_for("century") is None


def test_websets_pages_and_ping_are_recorded():
    fake, calls = FakeExa(), []
    client = _client(fake, calls)
    assert client.webset("ws_abc")["id"] == "ws_abc"
    first = client.webset_items("ws_abc")
    second = client.webset_items("ws_abc", cursor=first["nextCursor"])
    assert len(first["data"]) + len(second["data"]) == 5
    assert client.ping()["data"]
    assert [c.endpoint for c in calls] == [
        "websets.get",
        "websets.items",
        "websets.items",
        "websets.list",
    ]
    assert [c.subject for c in calls[:3]] == ["ws_abc"] * 3
    assert fake.requests[2]["url"].endswith(
        "/websets/v0/websets/ws_abc/items?limit=100&cursor=cur_2"
    )
    with pytest.raises(ValueError):
        client.webset("../x")


def test_the_default_transport_is_refused_in_tests():
    with pytest.raises(AssertionError):
        exa.ExaClient("k").search("robotics startups")


def test_the_log_table_round_trips():
    state = StateStore()
    month = "2026-12-01"
    base = {"feature": "answer", "endpoint": "search", "outcome": "ok", "search_type": "auto"}
    exa_calls.record(
        state,
        {
            **base,
            "created_at": "2026-12-02T10:00:00.000Z",
            "workspace_id": "w1",
            "kb_id": "kb1",
            "cost_micros": 7000,
            "cost_source": "exa",
            "subject": "robotics startups",
        },
    )
    exa_calls.record(
        state,
        {
            **base,
            "created_at": "2026-12-03T10:00:00.000Z",
            "workspace_id": "w1",
            "kb_id": "kb2",
            "cost_micros": 4000,
            "cost_source": "estimate",
        },
    )
    exa_calls.record(
        state,
        {
            **base,
            "created_at": "2026-12-04T10:00:00.000Z",
            "workspace_id": "w1",
            "kb_id": "kb1",
            "outcome": "error",
            "cost_micros": 9000,
            "error": "x" * 500,
        },
    )
    exa_calls.record(
        state,
        {
            **base,
            "created_at": "2026-11-20T10:00:00.000Z",
            "workspace_id": "w1",
            "kb_id": "kb1",
            "cost_micros": 1000,
        },
    )
    exa_calls.record(
        state,
        {**base, "created_at": "2026-12-05T10:00:00.000Z", "workspace_id": "w2", "cost_micros": 50},
    )
    assert exa_calls.spent_micros(state, workspace="w1", kb_id="kb1", since_day=month) == 7000
    assert exa_calls.spent_micros(state, workspace="w1", kb_id=None, since_day=month) == 11000
    assert exa_calls.spent_micros(state, workspace="w3", kb_id=None, since_day=month) == 0
    first = exa_calls.page(
        state, workspace="w1", kb_id=None, feature=None, since_day=month, limit=2, before=None
    )
    assert [r["kb_id"] for r in first] == ["kb1", "kb2"]
    assert len(first[0]["error"]) == 300
    assert first[0]["key_owner"] == "workspace"
    cursor = (first[-1]["created_at"], first[-1]["id"])
    rest = exa_calls.page(
        state, workspace="w1", kb_id=None, feature=None, since_day=month, limit=5, before=cursor
    )
    assert [r["subject"] for r in rest] == ["robotics startups"]
    everyone = exa_calls.page(
        state, workspace=None, kb_id=None, feature="answer", since_day=month, limit=10, before=None
    )
    assert len(everyone) == 4
    totals = exa_calls.totals(state, workspace="w1", since_day=month)
    assert sum(t["calls"] for t in totals) == 3
    assert sum(t["estimated_micros"] for t in totals) == 4000
    assert exa_calls.prune(state, month) == 1
    assert (
        exa_calls.spent_micros(state, workspace="w1", kb_id="kb1", since_day="2026-01-01") == 7000
    )


def test_tracking_parameters_are_stripped_from_cited_urls():
    hits = [{"url": "https://a.example.com/p?id=7&utm_source=x&UTM_medium=y&gclid=z", "title": "a"}]
    fake, calls = FakeExa(search={"results": hits, "costDollars": {"total": 0.007}}), []
    found = _client(fake, calls).search("robotics startups").hits
    assert [h.url for h in found] == ["https://a.example.com/p?id=7"]
    assert exa.clean_url("https://a.example.com/x") == "https://a.example.com/x"
    assert exa.clean_url("https://a.example.com/x?utm_campaign=q") == "https://a.example.com/x"
