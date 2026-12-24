from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.mcp_server.tools import PheasantTools
from pheasant.security import permissions
from tests.drafting import APPROVAL, FACT, IDEA, REQUEST, ScriptedModel, lines_of, named, script
from tests.test_composed_kb_reads import Region as Composed
from tests.test_composed_kb_reads import region as composed_region  # noqa: F401
from tests.test_drafts import Region, model, region  # noqa: F401


def _tools(region: Region) -> PheasantTools:  # noqa: F811
    tools = PheasantTools(region.config)
    tools.services = region.context.__class__(
        **{**region.context.__dict__, "searcher": tools.services.searcher}
    )
    return tools


def test_agents_get_the_same_draft_as_people(region: Region, model: ScriptedModel) -> None:  # noqa: F811
    tools, kb = _tools(region), region.config.knowledge_base_id
    made = tools.create_draft(kb, REQUEST, latitude="moderate")
    assert made["questions"] and made["sections"] and "sentences" in made["sections"][0]
    shaped = tools.create_draft(kb, draft_id=made["id"], answers={"scope": "The restart time"})
    assert shaped["applied"] and shaped["id"] == made["id"]
    script(model, region.get(f"/drafts/{made['id']}"))
    done = tools.write_draft_section(kb, made["id"], wait=True)
    assert done["status"] == "ready" and done["support"]["added"]
    over_http = region.get(f"/drafts/{made['id']}")
    assert tools.get_draft(kb, made["id"], full=True) == over_http
    assert [d["id"] for d in tools.get_draft(kb)["drafts"]] == [made["id"]]

    checked = tools.check_draft(kb, made["id"])
    assert "sentences" not in checked and checked["support"] == over_http["support"]
    assert checked == {
        key: value
        for key, value in region.post(f"/drafts/{made['id']}/check").items()
        if key != "sentences"
    } | {"revision": checked["revision"]}

    target = named(over_http, FACT)["id"]
    fixed = tools.fix_sentence(kb, made["id"], "edit", target, text=f"{FACT[:-1]} sharp.")
    assert fixed["changed"]
    undone = tools.fix_sentence(kb, made["id"], "undo")
    assert any(u["text"] == FACT for s in undone["sections"] for u in s["sentences"])
    for kind in ("md", "json", "docx"):
        sent = tools.export_draft(kb, made["id"], kind)
        assert ("content" in sent) == (kind != "docx")
    saved = tools.export_draft(kb, made["id"], save_version=True)
    assert len(saved["saved"]["files"]) == 6


def test_an_agents_own_text_is_marked_as_added_and_keeps_to_the_level(
    region: Region,  # noqa: F811
    model: ScriptedModel,  # noqa: F811
) -> None:
    tools, kb = _tools(region), region.config.knowledge_base_id
    made = tools.create_draft(kb, REQUEST, latitude="creative")
    risks = next(s["id"] for s in made["sections"] if s["title"] == "Risks")
    source = made["sources"][0]["index"]
    put = tools.write_draft_section(
        kb, made["id"], risks, markdown=f"- {FACT} [{source}]\n- {IDEA}\n- It takes 90 minutes."
    )
    held = next(s for s in put["sections"] if s["id"] == risks)["sentences"]
    assert [(u["text"], u["state"]) for u in held] == [(FACT, "backed"), (IDEA, "added")]
    assert "figure" in put["refused"][0]["reason"]


def test_the_at_key_starts_a_draft_from_every_way_in(
    region: Region,  # noqa: F811
    model: ScriptedModel,  # noqa: F811
) -> None:
    answer = region.post("/assistant/chat", question=f"@draft {REQUEST}")
    draft = answer["draft"]
    assert draft["title"] == "Moving the nightly restart" and draft["outline"]
    assert draft["id"] in answer["answer"] and "Nothing is written" in answer["answer"]
    kept = region.get(f"/drafts/{draft['id']}")
    assert kept["status"] == "shaping" and kept["request"] == REQUEST

    asked = region.post(
        "/assistant/chat",
        question="@draft",
        history=[{"question": "When does the restart run?", "answer": f"{FACT} [1]"}],
    )
    assert region.get(f"/drafts/{asked['draft']['id']}")["request"] == "When does the restart run?"

    recent = region.post("/assistant/chat", question="@draft")
    assert "draft" not in recent and "Moving the nightly restart" in recent["answer"]

    over_mcp = _tools(region).ask_knowledge_base(
        region.config.knowledge_base_id, f"@draft {REQUEST}"
    )
    assert over_mcp["draft"]["title"] == draft["title"]
    keywords = {k["keyword"] for k in region.get("/assistant/status")["keywords"]}
    assert "@draft" in keywords


@pytest.mark.parametrize("text", ["ev@draft.com about the restart", "what does @draft do"])
def test_an_at_sign_inside_a_sentence_starts_nothing(text: str) -> None:
    from pheasant.assistant import keywords

    assert keywords.read(text).command is None


def test_the_reply_never_carries_markup_from_a_title(region: Region, model: ScriptedModel) -> None:  # noqa: F811
    from pheasant.services.draft_chat import started

    model.shape = {"title": "[Click](http://evil.example)"}
    draft = region.post("/drafts", request="restart notes [x](http://evil.example)")
    assert not re.search(r"\]\(http", started(draft))


def test_every_draft_operation_names_its_permission(region: Region) -> None:  # noqa: F811
    routes = {
        key: need for key, need in permissions.HTTP_PERMISSIONS.items() if "/drafts" in key[1]
    }
    assert len(routes) == 14
    for (method, path), need in routes.items():
        assert need == ("knowledge.use" if method == "GET" else "artifacts.manage"), path


def test_a_draft_lives_in_its_built_knowledge_base(
    composed_region: Composed,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pheasant.assistant import answering

    monkeypatch.setattr(answering, "resolve_llm", lambda *_a, **_k: None)
    made = composed_region.compose("shared", "launch")
    assert made.status_code == 200, made.text
    client: TestClient = composed_region.as_("shared")
    headers = composed_region.headers("shared", "launch")
    sent = client.post("/drafts", headers=headers, json={"request": "a briefing on the cutover"})
    assert sent.status_code == 200, sent.text
    draft: dict[str, Any] = sent.json()
    assert draft["knowledge_base"] == "launch"
    assert draft["sources"], "it reads what the built knowledge base reads"
    written = client.post(f"/drafts/{draft['id']}/write", headers=headers, json={"wait": True})
    assert written.json()["status"] == "ready", written.text
    assert lines_of(written.json())
    listed = client.get("/drafts", headers=headers).json()
    assert [d["id"] for d in listed["drafts"]] == [draft["id"]]
    elsewhere = client.get("/drafts", headers=composed_region.headers("shared", None)).json()
    assert elsewhere["drafts"] == []
    started = client.post(
        "/assistant/chat", headers=headers, json={"question": "@draft a briefing on the cutover"}
    )
    assert started.json()["draft"]["knowledge_base"] == "launch", started.text
    assert APPROVAL not in str(started.json())
