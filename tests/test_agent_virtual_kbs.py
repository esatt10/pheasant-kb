from __future__ import annotations

from typing import Any

import pytest

from pheasant.assistant import decisions
from pheasant.assistant import request_reader as reader
from pheasant.security import workers
from pheasant.services import request_plan, virtual_kbs
from tests.test_composed_kb_reads import Region
from tests.test_composed_kb_reads import region as fresh_region
from tests.test_plain_requests import Model

pytestmark = pytest.mark.module_database


@pytest.fixture(scope="module")
def shared_region(_module_database, tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        yield from fresh_region.__wrapped__(tmp_path_factory.mktemp("region"), patch)


@pytest.fixture
def region(shared_region: Region) -> Region:
    workers.require_names(True)
    if shared_region.state.rows("SELECT to_regclass('fluid_heads') AS t")[0]["t"]:
        shared_region.state.execute("DELETE FROM fluid_heads")
        shared_region.state.execute("DELETE FROM fluid_operations")
    return shared_region


@pytest.fixture(autouse=True)
def model(monkeypatch) -> Model:
    held = Model()
    monkeypatch.setattr(request_plan, "_model", lambda *_: held)
    monkeypatch.setattr(request_plan, "_decider", lambda *_: None)
    return held


def _say(region: Region, model: Model, text: str, *replies: Any) -> list[dict[str, Any]]:
    model.replies = list(replies)
    body = {"text": text, "answer": False, "scope": "workspace"}
    reply = region.as_("shared").post("/agent/talk", headers=region.headers("shared"), json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()["parts"]


def _do(region: Region, card: dict[str, Any], status: int = 200) -> dict[str, Any]:
    body = {key: card.get(key) for key in ("action", "code")}
    body["conversation_id"] = card["session"]
    reply = region.as_("shared").post(
        "/agent/actions",
        headers=region.headers("shared"),
        json={**body, "scope": "workspace", "knowledge_base": card.get("knowledge_base")},
    )
    assert reply.status_code == status, reply.text
    return reply.json()


def _step(**values: Any) -> dict[str, Any]:
    return {"kind": "do", "steps": [values]}


def _virtual(region: Region) -> list[str]:
    held = region.as_("shared").get("/knowledge-bases/overview", headers=region.headers("shared"))
    assert held.status_code == 200, held.text
    return [one["id"] for one in held.json()["virtual"]]


def _sources(region: Region) -> list[Any]:
    return [dict(row) for row in region.state.rows("SELECT name,enabled FROM sources ORDER BY 1")]


def test_it_removes_a_virtual_knowledge_base_and_leaves_what_it_reads(region, model):
    workers.require_names(False)
    assert region.compose("shared", "launch-dev").status_code == 200
    before = _sources(region)
    [card] = _say(region, model, "Remove the launch-dev knowledge base")
    assert card["title"] == "Remove launch-dev" and card["danger"]
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert "engineering" in rows["Reads"] and "delivery" in rows["Stays as it is"]
    done = _do(region, card)
    assert done["deleted"] == 1 and "undo" not in done
    assert _virtual(region) == [] and _sources(region) == before
    _do(region, card, 404)


def test_a_shared_key_cannot_confirm_a_removal(region, model):
    assert region.compose("shared", "launch-dev").status_code == 200
    [card] = _say(region, model, "Remove the launch-dev knowledge base")
    assert _do(region, card, 403)["code"] == "PERSON_NEEDED"
    assert _virtual(region) == ["launch-dev"]


@pytest.mark.parametrize("said", ["Remove the launch-development kb", "Delete launch dev kn kb"])
def test_a_near_name_offers_only_the_one_meant(region, model, said):
    assert region.compose("shared", "launch-dev").status_code == 200
    asked, choices = _say(region, model, said)
    assert "Did you mean this one?" in asked["text"]
    assert [one["label"] for one in choices["options"]] == ["launch-dev"]
    [card] = _say(region, model, choices["options"][0]["say"])
    assert card["title"] == "Remove launch-dev"


def test_a_name_like_nothing_offers_nothing(region, model):
    [reply] = _say(region, model, "Remove the marketing knowledge base")
    assert reply["type"] == "text" and "no knowledge base called" in reply["text"]


def test_one_is_made_from_existing_ones_and_listed_everywhere(region, model):
    text = "Let's create a new kb. Engineering and delivery as one for launch"
    step = _step(do="combine", name="Launch dev", bases=["engineering", "delivery"])
    [card] = _say(region, model, text, step)
    assert card["title"] == "Make a virtual knowledge base"
    assert _virtual(region) == []
    done = _do(region, card)
    assert done["open"] == "launch-dev" and _virtual(region) == ["launch-dev"]
    found = region.as_("shared").post(
        "/search",
        headers=region.headers("shared", "launch-dev"),
        json={"query": "deliveryplan1", "mode": "text"},
    )
    assert found.json()["results"]
    [facts, *_] = _say(region, model, "Show my knowledge bases")
    assert any("Virtual. Reads" in row["value"] for row in facts["rows"])


def test_the_model_is_told_which_are_virtual(region, model):
    assert region.compose("shared", "launch-dev").status_code == 200
    step = _step(do="describe_knowledge_base", kb="launch-dev")
    parts = _say(region, model, "make the launch kb clear to me", step)
    assert "launch-dev | launch-dev | virtual, reads" in model.asked[0]
    assert parts[0]["rows"][0]["value"].startswith("Virtual")
    assert parts[1]["to"] == "/builder?built=launch-dev"


def test_what_cannot_be_done_to_one_is_said(region, model):
    assert region.compose("shared", "launch-dev").status_code == 200
    for text in ("Archive the launch-dev kb", "Add https://example.com/a to the launch-dev kb"):
        [reply] = _say(region, model, text)
        assert "is a virtual knowledge base" in reply["text"], reply


def test_one_that_another_is_built_from_is_kept(region, model):
    workers.require_names(False)
    assert region.compose("shared", "launch-dev").status_code == 200
    step = _step(do="combine", name="Wider", bases=["launch-dev", "archive"])
    [card] = _say(region, model, "make a kb of launch-dev and archive", step)
    _do(region, card)
    [card] = _say(region, model, "Remove the launch-dev kb")
    done = _do(region, card)
    assert done["deleted"] == 0 and "built from it" in done["says"]
    assert _virtual(region) == ["launch-dev", "wider"]


def test_only_the_person_who_made_one_can_remove_it(region):
    assert region.compose("local", "launch-dev").status_code == 200
    client, headers = region.as_("shared"), region.headers("shared")
    held = client.get("/knowledge-bases/overview", headers=headers).json()
    assert held["virtual"] == [] and held["virtual_of_others"] == 1
    assert client.delete("/knowledge-bases/launch-dev", headers=headers).status_code >= 400
    assert region.compose("shared", "mine-too").status_code == 200
    gone = client.delete("/knowledge-bases/mine-too", headers=headers)
    assert gone.status_code == 200 and gone.json()["removed"]


def test_a_request_about_the_apps_own_knowledge_bases_is_read_even_when_the_judge_doubts_it():
    class Doubts:
        def with_deadline(self, _deadline: float) -> Doubts:
            return self

        def decide(self, _said: str, _questions: Any) -> Any:
            said = decisions.Predicate("wants_change", 0.0)
            return decisions.DecisionResult({"wants_change": said}, 0.1)

    text = "Let's create a new kb for managing. A-kb and b-kb as one"
    assert reader.weigh(text, "", Doubts()).change >= reader.LIKELY
    assert reader.weigh("Create a summary of the plan", "", Doubts()).change < reader.LIKELY


def test_names_are_matched_by_the_words_that_tell_them_apart():
    held = [
        {"id": one, "name": one} for one in ("pheasant-kb", "pheasant-stack-kb", "pheasant-dev")
    ]
    for said in ("pheasant development kn", "Pheasant-development", "pheasant dev kb"):
        assert [one["id"] for one in virtual_kbs.nearest(said, held)] == ["pheasant-dev"]
    assert virtual_kbs.nearest("marketing", held) == []


@pytest.mark.parametrize(
    ("said", "wanted"),
    [
        ("Where is the cutover written down?", '"question"'),
        ("What's ready?", "Agent tab"),
        ("Catch me up", "Agent tab"),
        ("Show my tasks", "Agent tab"),
        ("Findings", "Agent tab"),
        ("What can you do?", "plain words"),
        ("Never used sources", "Agent tab"),
        ("Show my knowledge bases", "Agent tab"),
    ],
)
def test_the_chat_inside_a_virtual_knowledge_base_never_breaks(region, model, said, wanted):
    assert region.compose("shared", "launch-dev").status_code == 200
    headers = region.headers("shared", "launch-dev")
    body = {"text": said, "answer": False}
    reply = region.as_("shared").post("/agent/talk", headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    assert wanted in reply.text
    assert "read-only" not in reply.text
