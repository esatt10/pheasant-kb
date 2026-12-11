"""SEC EDGAR refuses an undeclared client: the region's contact goes to sec.gov only.

A web source of one EDGAR filing failed every 15-minute beat for a day on prod
(HTTP 403) while GTM's own EDGAR reads, which declare the contact, worked.
"""

from __future__ import annotations

from typing import Any

import pytest

from pheasant.sync import connectors


class _Response:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {}

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def read(self) -> bytes:
        return b"<html></html>"

    def info(self) -> Any:
        from email.message import Message

        message = Message()
        message["Content-Type"] = "text/html"
        return message


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    seen: list[dict[str, str]] = []

    def fake_urlopen(request: Any, timeout: int) -> _Response:
        seen.append({key.lower(): value for key, value in request.header_items()})
        return _Response()

    monkeypatch.setattr(connectors, "urlopen", fake_urlopen)
    for name in connectors.SEC_USER_AGENT_ENV:
        monkeypatch.delenv(name, raising=False)
    return seen


EDGAR = "https://www.sec.gov/Archives/edgar/data/1/000/filing.htm"


def test_edgar_gets_the_declared_contact_and_nothing_else_does(
    sent: list[dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PHEASANT_GTM_SEC_USER_AGENT", "Example research ops@example.com")
    connectors._urlopen(EDGAR, {}, 10)
    connectors._urlopen("https://data.sec.gov/submissions/CIK1.json", {}, 10)
    connectors._urlopen("https://example.com/sec.gov/page", {}, 10)
    connectors._urlopen("https://notsec.gov/page", {}, 10)
    agents = [headers["user-agent"] for headers in sent]
    assert agents == [
        "Example research ops@example.com",
        "Example research ops@example.com",
        "pheasant/0.1",
        "pheasant/0.1",
    ]


def test_the_core_variable_wins_and_a_source_header_still_overrides(
    sent: list[dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PHEASANT_GTM_SEC_USER_AGENT", "gtm ops@example.com")
    monkeypatch.setenv("PHEASANT_SEC_USER_AGENT", "region ops@example.com")
    connectors._urlopen(EDGAR, {}, 10)
    connectors._urlopen(EDGAR, {"User-Agent": "source ops@example.com"}, 10)
    assert [headers["user-agent"] for headers in sent] == [
        "region ops@example.com",
        "source ops@example.com",
    ]


def test_without_a_contact_the_default_agent_is_unchanged(sent: list[dict[str, str]]) -> None:
    connectors._urlopen(EDGAR, {}, 10)
    assert sent[0]["user-agent"] == "pheasant/0.1"
