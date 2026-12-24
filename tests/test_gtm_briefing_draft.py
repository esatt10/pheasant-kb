# ruff: noqa: E402

from __future__ import annotations

import pytest

pytest.importorskip("pheasant_gtm")

from tests.drafting import seed
from tests.test_gtm_field_overrides import PAGE, PREFIX, SOURCE, _region


def test_a_company_briefing_is_a_draft_from_its_own_research(monkeypatch, loaded_config):
    from pheasant.assistant import answering

    monkeypatch.setattr(answering, "resolve_llm", lambda *_a, **_k: None)
    folder = seed(loaded_config)
    (folder / "rumour.md").write_text(
        "# Acme analytics\n\nAcme analytics for warehouse operations may be sold, a note says.\n",
        encoding="utf-8",
    )
    tools, client, _ = _region(monkeypatch, loaded_config, {"page": PAGE})
    try:
        assert client.post(PREFIX + "/companies/acme/draft", json={}).status_code == 404
        tools.engine.sync_source(SOURCE, "incremental")
        tools.engine.sync_source("architecture-notes", "incremental")
        made = client.post(PREFIX + "/companies/acme/draft", json={})
        assert made.status_code == 200, made.text
        draft = made.json()
        assert draft["title"] == "Acme: account briefing" and draft["form"]["id"] == "briefing"
        assert [s["title"] for s in draft["sections"]][0] == "Bottom line"
        assert draft["sources"] and {s["source"] for s in draft["sources"]} == {SOURCE}
        assert all(s["path"].startswith("acme/") for s in draft["sources"])
        written = client.post(f"/drafts/{draft['id']}/write", json={"wait": True}).json()
        assert written["status"] == "ready" and written["support"]["backed"]
        assert {s["source"] for s in written["sources"]} == {SOURCE}
        assert "rumour" not in str(written["sections"])
    finally:
        client.__exit__(None, None, None)
