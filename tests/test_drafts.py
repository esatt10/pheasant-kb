from __future__ import annotations

import io
import time
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.services import ServiceContext, draft_recheck
from pheasant.sync.change_feed import Change
from tests.drafting import (
    APPROVAL,
    FACT,
    IDEA,
    REQUEST,
    ScriptedModel,
    lines_of,
    named,
    script,
    seed,
)


@pytest.fixture()
def model(monkeypatch: pytest.MonkeyPatch) -> ScriptedModel:
    from pheasant.assistant import answering

    scripted = ScriptedModel()
    monkeypatch.setattr(answering, "resolve_llm", lambda *_a, **_k: scripted)
    return scripted


@pytest.fixture()
def no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from pheasant.assistant import answering

    monkeypatch.setattr(answering, "resolve_llm", lambda *_a, **_k: None)


class Region:
    def __init__(self, config: Any) -> None:
        self.folder = seed(config)
        self.config = config
        self.app = create_app(config=config)
        self.client = TestClient(self.app)
        self.sync()

    def sync(self, name: str | None = None) -> None:
        if name:
            self.app.state.engine.sync_source(name)
            return
        assert self.client.post("/sync", json={}).status_code == 200

    def post(self, path: str, status: int = 200, **body: Any) -> Any:
        sent = self.client.post(path, json=body)
        assert sent.status_code == status, sent.text
        return sent.json()

    def get(self, path: str) -> Any:
        found = self.client.get(path)
        assert found.status_code == 200, found.text
        return found.json()

    def search(self, query: str) -> list[dict[str, Any]]:
        return self.post("/search", query=query, mode="text", max_results=20)["results"]

    @property
    def context(self) -> ServiceContext:
        return ServiceContext(
            config=self.config,
            state=self.app.state.state,
            searcher=None,
            graph=None,
            engine=self.app.state.engine,
        )


@pytest.fixture()
def region(loaded_config: Any) -> Region:
    return Region(loaded_config)


def written(region: Region, model: ScriptedModel, latitude: str = "minimal") -> dict[str, Any]:
    draft = region.post("/drafts", request=REQUEST, latitude=latitude)
    script(model, draft)
    return region.post(f"/drafts/{draft['id']}/write", wait=True)


def test_a_new_draft_asks_shapes_and_writes_nothing(region: Region, model: ScriptedModel) -> None:
    model.shape = {
        "title": "Kestrel restarts",
        "intent": "brief",
        "readers": ["The on-call rota", "New platform engineers"],
        "scope_question": "Cover the backup window too?",
        "scope_options": ["Yes, both", "Only the restart"],
    }
    draft = region.post("/drafts", request="kestrel nightly restarts")
    assert draft["status"] == "shaping" and draft["support"]["total"] == 0
    assert [q["id"] for q in draft["questions"]] == ["intent", "reader", "scope", "latitude"]
    assert all(q["you_choose"] and 2 <= len(q["options"]) <= 4 for q in draft["questions"])
    assert draft["form"]["id"] == "briefing"
    assert {a["id"]: a["by"] for a in draft["assumptions"]}["reader"] == "assumed"
    assert not model.of("write")
    kept = region.get(f"/drafts/{draft['id']}")
    assert kept["sections"] == draft["sections"]


def test_a_settled_request_gets_only_the_creativity_setting(
    region: Region, model: ScriptedModel
) -> None:
    draft = region.post(
        "/drafts",
        request="a creative decision memo covering the restart time and the backup window, "
        "for the platform leads",
    )
    assert [q["id"] for q in draft["questions"]] == ["latitude"]
    assert draft["questions"][0]["selected"] == "creative"
    assert draft["brief"]["latitude"] == {"value": "creative", "by": "request"}
    assert draft["brief"]["reader"] == {"value": "The platform leads", "by": "request"}
    assert not model.of("shape"), "a settled request needs no model to shape it"


def test_skipping_uses_minimal_and_says_it_was_assumed(region: Region, no_model: None) -> None:
    draft = region.post("/drafts", request="kestrel restarts", skip_questions=True, wait=True)
    assert draft["brief"]["latitude"] == {"value": "minimal", "by": "assumed"}
    assert draft["status"] == "ready" and draft["questions"] == []
    assert draft["support"]["total"] and draft["support"]["added"] == 0


def test_the_outline_can_be_changed_and_shows_its_backing(
    region: Region, model: ScriptedModel
) -> None:
    draft = region.post("/drafts", request=REQUEST)
    first, *rest = draft["sections"]
    sent = [
        {"id": rest[0]["id"]},
        {"id": first["id"], "title": "What I suggest"},
        {"title": "The canary", "job": "Say what happened to the canary."},
    ]
    changed = region.client.put(f"/drafts/{draft['id']}/outline", json={"sections": sent}).json()
    assert [s["title"] for s in changed["sections"]] == ["Options", "What I suggest", "The canary"]
    assert changed["sections"][2]["passages"], "a new section looks for its own passages"
    assert {s["support"] for s in changed["sections"]} <= {"none", "thin", "good"}
    model.sections = {"What I suggest": "HEADING: Another heading\n\nGAP: Nothing."}
    done = region.post(f"/drafts/{draft['id']}/write", wait=True)
    assert done["sections"][1]["heading"] == "What I suggest", "a person's own title stays"
    assert "Say what happened to the canary." in model.of("write")[-1] + "".join(model.of("write"))


def test_each_level_keeps_to_what_it_allows(region: Region, model: ScriptedModel) -> None:
    kept = {
        level: written(region, model, level)
        for level in ("strict", "minimal", "moderate", "creative")
    }
    caps = {"strict": 0, "minimal": 0.1, "moderate": 0.35, "creative": 0.6}
    for level, draft in kept.items():
        added = [u for u in lines_of(draft) if u["origin"] == "added"]
        assert len(added) <= caps[level] * draft["support"]["total"] + 1e-9, level
        assert all(u["state"] == "added" and not u["citations"] for u in added)
        assert not any("45 minutes" in u["text"] for u in lines_of(draft)), "an invented figure"
        assert any("figure" in r["reason"] for r in draft["removed"]) or level == "strict"
        assert [s["title"] for s in draft["sections"]] == [
            "Recommendation",
            "Options",
            "Evidence",
            "Risks",
            "Next step",
        ]
    assert kept["strict"]["support"]["added"] == 0
    assert kept["strict"]["sections"][3]["gap"] == "The sources don't name any risk."
    simplest = "This is the simplest change to make."
    assert not any(simplest == u["text"] for u in lines_of(kept["minimal"]))
    assert kept["creative"]["support"]["added"] > kept["minimal"]["support"]["added"]


def test_an_added_sentence_that_contradicts_a_passage_is_rewritten_once_or_removed(
    region: Region, model: ScriptedModel
) -> None:
    model.contradicts = {IDEA}
    model.rewrite = "The new hour could overlap with work nobody has listed."
    draft = written(region, model, "creative")
    assert not any(u["text"] == IDEA for u in lines_of(draft))
    assert named(draft, "nobody has listed")["state"] == "added"

    model.contradicts = {IDEA, model.rewrite}
    draft = written(region, model, "creative")
    assert not any("nobody has listed" in u["text"] for u in lines_of(draft))
    assert any("contradicts" in r["reason"] for r in draft["removed"])


def test_check_says_what_is_weak_and_never_checks_twice(
    region: Region, model: ScriptedModel
) -> None:
    model.verdicts = {FACT: "partly"}
    draft = written(region, model)
    weak = named(draft, FACT)
    assert weak["state"] == "partly" and weak["check"]["claims"][0]["quote"] == FACT
    asked = len(model.of("check"))
    found = region.post(f"/drafts/{draft['id']}/check")
    assert len(model.of("check")) == asked, "an unchanged sentence is not checked again"
    assert [row["sentence"] for row in found["needs_work"]] == [weak["id"]]
    assert found["needs_work"][0]["why"]
    assert {"id", "state", "claims"} <= set(found["sentences"][0])
    assert all({"text", "met"} <= set(rule) for rule in found["ready"])
    span = weak["check"]["claims"][0]["span"]
    source = next(s for s in draft["sources"] if s["index"] == weak["citations"][0])
    assert source["text"][span[0] : span[1]] == FACT


def test_editing_checks_only_that_sentence_and_undo_brings_it_back(
    region: Region, model: ScriptedModel
) -> None:
    draft = written(region, model)
    target = named(draft, FACT)
    before = len(model.of("check"))
    path = f"/drafts/{draft['id']}/sentences/{target['id']}/fix"
    text = "The daemon restarts every night at 03:00 UTC."
    model.verdicts = {text: "unsupported"}
    fixed = region.post(path, action="edit", text=text)
    checks = model.of("check")[before:]
    assert len(checks) == 1 and checks[0].count("<sentence id=") == 1
    assert fixed["result"]["state"] == "not_backed"
    assert fixed["result"]["citations"] == target["citations"]

    model.rewrite = FACT
    assert region.post(path, action="trim")["result"] | {"note": None} == {
        "id": target["id"],
        "text": FACT,
        "citations": target["citations"],
        "origin": "source",
        "state": "backed",
        "note": None,
    }
    assert region.post(f"/drafts/{draft['id']}/undo")["undone"] == "Trim to source"
    back = region.post(f"/drafts/{draft['id']}/undo")
    assert back["undone"] == "Edit a sentence"
    assert named(back, FACT)["state"] == "backed"


def test_added_sentences_find_support_only_when_a_passage_backs_them(
    region: Region, model: ScriptedModel
) -> None:
    draft = written(region, model, "creative")
    idea = named(draft, IDEA)
    path = f"/drafts/{draft['id']}/sentences/{idea['id']}/fix"
    model.verdicts = {IDEA: "partly"}
    missed = region.post(path, action="find_support")
    assert missed["changed"] is False and missed["note"]
    assert named(region.get(f"/drafts/{draft['id']}"), IDEA)["origin"] == "added"
    model.verdicts = {}
    region.post(path, action="edit", text="The canary step was retired in November.")
    found = region.post(path, action="find_support")
    assert found["changed"] and found["result"]["origin"] == "source"
    assert found["result"]["citations"] and found["result"]["state"] == "backed"
    mine = region.post(path, action="mine")
    assert mine["result"]["origin"] == "person" and mine["result"]["state"] == "no_citation"


def test_a_stricter_level_lists_what_it_removes_first(region: Region, model: ScriptedModel) -> None:
    draft = written(region, model, "creative")
    added = {u["id"] for u in lines_of(draft) if u["origin"] == "added"}
    asked = region.post(f"/drafts/{draft['id']}/brief", answers={"latitude": "strict"})
    assert asked["applied"] is False and {r["id"] for r in asked["would_remove"]} == added
    assert asked["support"]["added"] == len(added)
    done = region.post(f"/drafts/{draft['id']}/brief", answers={"latitude": "strict"}, confirm=True)
    assert done["support"]["added"] == 0 and done["brief"]["latitude"]["by"] == "person"
    freer = region.post(f"/drafts/{draft['id']}/brief", answers={"latitude": "moderate"})
    assert any(p["title"] == "Risks" for p in freer["proposals"])
    risks = next(s for s in freer["sections"] if s["title"] == "Risks")
    more = region.post(
        f"/drafts/{draft['id']}/write", sections=[risks["id"]], additions_only=True, wait=True
    )
    assert more["support"]["added"] > 0
    assert [u["text"] for u in lines_of(more) if u["origin"] == "source"] == [
        u["text"] for u in lines_of(freer) if u["origin"] == "source"
    ]


def test_changing_the_intent_moves_every_sentence_and_can_be_undone(
    region: Region, model: ScriptedModel
) -> None:
    draft = written(region, model, "creative")
    before = sorted((u["text"], tuple(u["citations"])) for u in lines_of(draft))
    moved = region.post(f"/drafts/{draft['id']}/brief", answers={"intent": "agree"})
    assert moved["form"]["id"] == "proposal"
    assert sorted((u["text"], tuple(u["citations"])) for u in lines_of(moved)) == before
    back = region.post(f"/drafts/{draft['id']}/undo")
    assert back["form"]["id"] == "decision-memo"
    assert [s["title"] for s in back["sections"]] == [s["title"] for s in draft["sections"]]
    brief = region.post(f"/drafts/{draft['id']}/brief", answers={"intent": "brief"})
    held = {s["title"]: str(s["blocks"]) for s in brief["sections"]}
    assert FACT in held["Key facts"] and IDEA in held["Open questions"]
    assert APPROVAL in held["Bottom line"] and "Kept from the previous outline" in held


def test_a_persons_words_survive_a_rewrite(region: Region, model: ScriptedModel) -> None:
    draft = written(region, model)
    evidence = next(s for s in draft["sections"] if s["title"] == "Evidence")
    text = f"{evidence['markdown']}\n\nWe should move it to the quieter hour."
    edited = region.client.patch(
        f"/drafts/{draft['id']}", json={"section": evidence["id"], "markdown": text}
    ).json()
    own = named(edited, "quieter hour")
    assert own["origin"] == "person" and own["state"] == "no_citation"
    assert named(edited, FACT)["id"] == named(draft, FACT)["id"], "untouched text keeps its id"
    again = region.post(f"/drafts/{draft['id']}/write", sections=[evidence["id"]], wait=True)
    assert named(again, "quieter hour")["origin"] == "person"


def test_two_writers_never_overwrite_each_other(region: Region, model: ScriptedModel) -> None:
    draft = written(region, model)
    path = f"/drafts/{draft['id']}/sentences/{named(draft, FACT)['id']}/fix"
    stale = draft["revision"] - 1
    refused = region.post(path, 409, action="remove", expected_revision=stale)
    assert refused["code"] == "DRAFT_CHANGED"
    region.post(path, action="remove", expected_revision=draft["revision"])


def test_a_saved_version_is_searched_once_and_never_through_an_added_sentence(
    region: Region, model: ScriptedModel
) -> None:
    draft = written(region, model, "creative")
    assert not any(
        "artifacts" in str(hit["provenance"]) for hit in region.search("restart platform leads")
    ), "not yet saved"
    saved = region.post(f"/drafts/{draft['id']}/versions")
    assert [f["format"] for f in saved["saved"]["files"]] == [
        "json",
        "md",
        "html",
        "pdf",
        "docx",
        "pptx",
    ]
    assert not any(f.get("error") for f in saved["saved"]["files"])
    region.sync("artifacts")
    rows = region.app.state.state.rows(
        "SELECT relative_path FROM artifacts WHERE source_id='artifacts'"
    )
    assert [str(r["relative_path"]).rsplit("/", 1)[-1] for r in rows] == ["README.md"]
    held = " ".join(
        str(r["text"])
        for r in region.app.state.state.rows("SELECT text FROM chunks WHERE source_id='artifacts'")
    )
    assert APPROVAL in held and IDEA not in held
    hits = region.search("hide a clash with other nightly work")
    assert not any(IDEA in str(hit) for hit in hits)
    listed = region.get("/artifacts?kind=draft")["artifacts"]
    assert listed[0]["draft"]["saved_revision"] == draft["revision"]

    folder = region.config.state_path if hasattr(region.config, "state_path") else None
    root = next(
        p
        for p in __import__("pathlib")
        .Path(str(folder or region.app.state.engine.paths.state))
        .rglob("formats")
    )
    assert sorted(p.name for p in root.iterdir()) == [
        f"draft.{kind}" for kind in ("docx", "html", "json", "md", "pdf", "pptx")
    ]
    assert region.client.delete(f"/artifacts/{draft['id']}").status_code == 200
    assert not root.exists(), "the built files go with the artifact"


def test_saving_again_replaces_the_indexed_copy(region: Region, model: ScriptedModel) -> None:
    draft = written(region, model)
    region.post(f"/drafts/{draft['id']}/versions")
    region.sync("artifacts")
    target = named(draft, FACT)
    region.post(f"/drafts/{draft['id']}/sentences/{target['id']}/fix", action="remove")
    again = region.post(f"/drafts/{draft['id']}/versions")
    assert again["saved"]["earlier"]
    region.sync("artifacts")
    texts = [
        str(r["text"])
        for r in region.app.state.state.rows("SELECT text FROM chunks WHERE source_id='artifacts'")
    ]
    assert not any(f"- {FACT}" in text for text in texts)


def test_both_export_routes_send_the_same_bytes(region: Region, model: ScriptedModel) -> None:
    draft = written(region, model, "moderate")
    for kind in ("json", "md", "html", "docx", "pptx", "zip"):
        one = region.client.get(f"/drafts/{draft['id']}/export?format={kind}")
        two = region.client.get(f"/artifacts/{draft['id']}/export?format={kind}")
        assert one.status_code == 200, one.text
        assert (
            one.content == two.content
            and one.headers["content-type"] == (two.headers["content-type"])
        )
    names = zipfile.ZipFile(io.BytesIO(two.content)).namelist()
    assert sorted(name.rsplit(".", 1)[-1] for name in names) == [
        "docx",
        "html",
        "json",
        "md",
        "pdf",
        "pptx",
    ]
    refused = region.client.get(f"/drafts/{draft['id']}/export?format=odt")
    assert refused.status_code == 422 and "pptx" in refused.text


def _changed(name: str) -> Change:
    return Change("event", name, "healthy", "now", {"indexed_artifacts": 1})


def test_a_synced_change_marks_and_rechecks_only_what_cites_it(
    region: Region, model: ScriptedModel
) -> None:
    draft = written(region, model)
    before = len(model.of("check"))
    page = region.folder / "restarts.md"
    page.write_text(page.read_text().replace("at 03:00 UTC", "at 05:30 UTC"), encoding="utf-8")
    region.sync("architecture-notes")
    model.verdicts = {FACT: "contradicted"}
    jobs = region.app.state.jobs
    touched = draft_recheck.consume(region.context, [_changed("architecture-notes")], jobs)
    assert touched == 1
    after = region.get(f"/drafts/{draft['id']}")
    stale = named(after, FACT)
    assert stale["state"] == "stale" and "changed" in stale["stale_note"]
    assert named(after, APPROVAL)["state"] == "backed"
    prompts = "".join(model.of("check")[before:])
    assert FACT in prompts and f">{APPROVAL}<" not in prompts, "only citing sentences"
    assert any("Checked again" in row["label"] for row in jobs.list())
    assert after["follow_ups"][0]["action"] == "find_support"

    page.write_text(page.read_text().replace("at 05:30 UTC", "at 03:00 UTC"), encoding="utf-8")
    region.sync("architecture-notes")
    model.verdicts = {}
    draft_recheck.consume(region.context, [_changed("architecture-notes")], jobs)
    assert named(region.get(f"/drafts/{draft['id']}"), FACT)["state"] == "backed"
    assert draft_recheck.consume(region.context, [_changed("architecture-notes")], jobs) == 0


def test_a_removed_document_marks_its_sentences(region: Region, model: ScriptedModel) -> None:
    draft = written(region, model)
    (region.folder / "owners.md").unlink()
    region.sync("architecture-notes")
    draft_recheck.consume(region.context, [_changed("architecture-notes")])
    after = region.get(f"/drafts/{draft['id']}")
    gone = named(after, APPROVAL)
    assert gone["state"] == "stale" and "no longer" in gone["stale_note"]


def test_a_passage_the_reader_cannot_open_is_withheld_everywhere(
    region: Region, model: ScriptedModel
) -> None:
    draft = written(region, model)
    region.config.security.acl_enforced = True
    region.config.security.default_visibility = "public"
    region.app.state.state.execute(
        "UPDATE artifacts SET acl=? WHERE relative_path='owners.md'",
        ('{"public": false, "allow": ["user:lead@example.com"]}',),
    )
    seen = region.get(f"/drafts/{draft['id']}")
    source = next(s for s in seen["sources"] if s["path"] == "owners.md")
    assert source["availability"] == "withheld" and "approve" not in source["text"]
    cited = named(seen, APPROVAL)
    assert all("quote" not in claim for claim in cited["check"]["claims"])
    for kind in ("json", "md", "html"):
        body = region.client.get(f"/drafts/{draft['id']}/export?format={kind}").text
        assert "never changes without an approval" not in body
        assert "have access to this passage" in body or kind == "md"
    raw = region.client.get(f"/artifacts/{draft['id']}").text
    assert "never changes without an approval" not in raw
    fresh = region.post("/drafts", request=REQUEST)
    assert not any(s["path"] == "owners.md" for s in fresh["sources"])


def test_an_answer_opens_as_a_draft(region: Region, model: ScriptedModel) -> None:
    from pheasant.services import answer_resume

    row = region.app.state.state.rows("SELECT id FROM chunks WHERE text LIKE '%canary%'")[0]
    recorder = answer_resume.start(region.context, "answer-0001", None)
    recorder.answered(
        {
            "question": "Why was the canary retired?",
            "answer": "It was retired in November [1].",
            "citations": [
                {
                    "index": 1,
                    "chunk_id": row["id"],
                    "source_id": "architecture-notes",
                    "relative_path": "restarts.md",
                }
            ],
        }
    )
    draft = region.post("/drafts", answer_id="answer-0001")
    assert draft["request"] == "Why was the canary retired?"
    assert draft["sources"][0]["path"] == "restarts.md"
    assert draft["form"]["id"] == "explainer"


def test_writing_in_the_background_reports_its_progress(
    region: Region, model: ScriptedModel
) -> None:
    draft = region.post("/drafts", request=REQUEST)
    script(model, draft)
    started = region.post(f"/drafts/{draft['id']}/write")
    assert started["job_id"]
    deadline = time.monotonic() + 20
    while region.get(f"/drafts/{draft['id']}")["status"] == "writing":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    done = region.get(f"/drafts/{draft['id']}")
    assert done["status"] == "ready" and done["support"]["total"]
    job = region.app.state.jobs.get(started["job_id"])
    assert job["status"] == "succeeded" and job["result"]["draft_id"] == draft["id"]


def test_a_failed_section_keeps_the_rest(region: Region, model: ScriptedModel) -> None:
    draft = region.post("/drafts", request=REQUEST)
    script(model, draft)
    complete = model.complete

    def flaky(system: str, prompt: str, **options: Any) -> str:
        if "Section to write: Evidence" in prompt:
            raise RuntimeError("the model went away")
        return complete(system, prompt, **options)

    model.complete = flaky  # type: ignore[method-assign]
    done = region.post(f"/drafts/{draft['id']}/write", wait=True)
    evidence = next(s for s in done["sections"] if s["title"] == "Evidence")
    assert done["status"] == "ready" and evidence["blocks"], "it falls back to the passages"


def test_a_draft_is_not_saved_through_save_artifact(region: Region) -> None:
    refused = region.post("/artifacts", 422, kind="draft", markdown="# x")
    assert "create_draft" in str(refused)


def test_a_draft_keeps_to_the_sources_and_folder_it_was_started_in(
    region: Region, model: ScriptedModel
) -> None:
    notes = {"source_names": ["architecture-notes"]}
    wide = region.post("/drafts", request=REQUEST, **notes)
    assert {s["source"] for s in wide["sources"]} == {"architecture-notes"}
    narrow = region.post("/drafts", request=REQUEST, path_prefix="owners.md", **notes)
    assert {s["path"] for s in narrow["sources"]} == {"owners.md"}
    script(model, narrow | {"sources": wide["sources"]})
    unit = region.post(
        f"/drafts/{narrow['id']}/write", wait=True, sections=[narrow["sections"][0]["id"]]
    )
    assert {s["path"] for s in unit["sources"]} == {"owners.md"}
    elsewhere = region.post("/drafts", request=REQUEST, source_names=["product-documents"])
    assert "architecture-notes" not in {s["source"] for s in elsewhere["sources"]}
    asked = region.post(
        "/assistant/chat", question=f"@draft {REQUEST}", source_name="product-documents"
    )
    started = region.get(f"/drafts/{asked['draft']['id']}")
    assert "architecture-notes" not in {s["source"] for s in started["sources"]}
