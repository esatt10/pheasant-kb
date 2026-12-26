from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

from pheasant.assistant import draft_brief
from pheasant.assistant.artifact_files import served_names
from pheasant.drafts import document as doc
from pheasant.drafts import forms
from pheasant.drafts.view import export_view
from pheasant.security.authorization import require_permission
from pheasant.services import (
    ServiceContext,
    draft_checks,
    draft_exports,
    draft_outline,
    served_evidence,
)
from pheasant.services import draft_evidence as evidence
from pheasant.services import draft_fixes as fixes
from pheasant.services import draft_store as store
from pheasant.services import draft_writing as writing
from pheasant.services.draft_store import Caller
from pheasant.services.errors import InvalidRequest
from pheasant.services.size_guard import require_disk

logger = logging.getLogger(__name__)

MAX_REQUEST = 4000
SEED_CHARS = 12_000
FIRST_LOOK = 10
MAX_LISTED = 100


@dataclass(frozen=True)
class NewDraft:
    request: str = ""
    title: str | None = None
    answer_id: str | None = None
    text: str | None = None
    outline: list[Any] | None = None
    answers: dict[str, Any] = field(default_factory=dict)
    latitude: str | None = None
    skip_questions: bool = False
    wait: bool = False
    visibility: str = "org"
    conversation_id: str | None = None
    citations: list[dict[str, Any]] | None = None
    within: dict[str, Any] | None = None


def _who(principal: str | None) -> str | None:
    from pheasant.services.artifacts import owner

    return owner(principal)


def create(context: ServiceContext, new: NewDraft, caller: Caller) -> dict[str, Any]:
    require_disk(context)
    require_permission("artifacts.manage")
    who = _who(caller.principal)
    store.check_scope(context, new.visibility, who)
    request, seed, answer = _starting_point(context, new, caller)
    quoted = served_names(answer.get("citations"))
    new = replace(new, visibility=served_evidence.scope_for(context, quoted, new.visibility, who))
    first = evidence.from_answer(
        context,
        answer,
        principal=caller.principal,
        groups=caller.groups,
        scope=new.visibility,
    )
    given = dict(new.answers or {})
    if new.latitude:
        given["latitude"] = new.latitude
    llm = draft_checks.writer_model(context, caller.credential)
    draft_id = store.new_id()
    document = doc.new_document(
        draft_id=draft_id,
        title="Untitled draft",
        knowledge_base=store.kb_name(context),
        request=request,
        created_at=store.now(),
    )
    within = {key: value for key, value in (new.within or {}).items() if value}
    if within:
        document["within"] = within
    found, withheld = evidence.gather(
        context,
        draft_brief.topic_of(request) if request else "",
        knowledge_base=document["knowledge_base"],
        principal=caller.principal,
        groups=caller.groups,
        scope=new.visibility,
        limit=FIRST_LOOK,
        within=document.get("within"),
    )
    found = draft_outline.relevant(found, draft_brief.topic_of(request))
    evidence.add_sources(document, [*first, *found])
    try:
        title, brief, questions = draft_brief.compose_brief(
            request, document["sources"], llm, given
        )
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    document["title"] = " ".join(str(new.title or title).split())[:160] or "Untitled draft"
    document["brief"] = brief
    document["questions"] = [] if new.skip_questions else questions
    if seed:
        document["seed"] = seed
    if quoted:
        document["served"] = quoted
    if withheld:
        document["withheld"] = withheld
    document["sections"] = (
        draft_outline.from_request(document, new.outline)
        if new.outline
        else draft_outline.from_form(document)
    )
    draft_outline.fill(context, document, document["sections"], caller, scope=new.visibility)
    doc.refresh(document)
    store.insert(
        context,
        document,
        who,
        scope=new.visibility,
        conversation_id=new.conversation_id,
        channel=caller.channel,
    )
    started = {}
    if new.skip_questions:
        started = writing.begin(context, draft_id, caller, wait=new.wait)
    return {**get(context, draft_id, caller), **started}


def _starting_point(
    context: ServiceContext, new: NewDraft, caller: Caller
) -> tuple[str, str, dict[str, Any]]:
    request = " ".join(str(new.request or "").split())[:MAX_REQUEST]
    seed = str(new.text or "").strip()[:SEED_CHARS]
    if not new.answer_id:
        return request, seed, {"citations": new.citations or []}
    from pheasant.services import answer_resume
    from pheasant.services.errors import AnswerNotFound

    try:
        kept = answer_resume.read(context, new.answer_id, _who(caller.principal))
    except AnswerNotFound:
        if request or seed:
            return request, seed, {}
        raise
    answer = kept.get("answer") or {}
    if not answer:
        raise InvalidRequest("that answer is not finished yet; open it once it is done")
    return (
        request or " ".join(str(answer.get("question") or "").split())[:MAX_REQUEST],
        str(answer.get("answer") or "")[:SEED_CHARS] or seed,
        answer,
    )


def get(context: ServiceContext, draft_id: str, caller: Caller) -> dict[str, Any]:
    return present(context, _checked(context, draft_id, caller), caller)


def _checked(
    context: ServiceContext, draft_id: str, caller: Caller, *, force: bool = False
) -> dict[str, Any]:
    record = store.load(context, draft_id, caller.principal)
    return served_evidence.refresh(context, record, force=force)


def present(context: ServiceContext, record: dict[str, Any], caller: Caller) -> dict[str, Any]:
    from pheasant.drafts.view import WITHHELD

    document = store.document_of(record)
    payload = record["payload"]
    readable = evidence.readable_by(context, caller.principal, caller.groups)
    sources = []
    for source in document["sources"]:
        shown = {key: value for key, value in source.items() if key not in {"document_sha"}}
        if source.get("availability") == "withheld" or not readable(source):
            shown |= {"text": WITHHELD, "availability": "withheld"}
        sources.append(shown)
    hidden = {source["index"] for source in sources if source["availability"] == "withheld"}
    sections = []
    for section in document["sections"]:
        blocks = [
            {**block, "sentences": [_shown(unit, hidden) for unit in block["sentences"]]}
            for block in section["blocks"]
        ]
        sections.append(
            {
                **section,
                "blocks": blocks,
                "support": draft_outline.support_of(document, section),
                "markdown": doc.markdown_of(section),
            }
        )
    status = document["status"]
    problem = document.get("problem")
    if status == "writing" and not writing.writing_now(document):
        status, problem = "ready", "Writing stopped part way. Write the empty sections again."
    form = forms.by_intent(str(document["brief"].get("intent") or "")) or {}
    history = payload.get("undo") or []
    saved = payload.get("saved")
    return {
        "id": document["id"],
        "kind": store.KIND,
        "title": document["title"],
        "revision": document["revision"],
        "status": status,
        **({"problem": problem} if problem else {}),
        **({"writing": document["writing"]} if status == "writing" else {}),
        "knowledge_base": document["knowledge_base"],
        "request": document.get("request") or "",
        "owner": record.get("owner"),
        "visibility": payload.get("scope", "org"),
        "created_at": document["created_at"],
        "updated_at": document["updated_at"],
        "form": {key: form.get(key) for key in ("id", "name", "label", "outcome")},
        "brief": document["brief"],
        "assumptions": draft_brief.assumptions(document["brief"]),
        "questions": document.get("questions") or [],
        "sections": sections,
        "sources": sources,
        "support": document.get("support"),
        "ready": document.get("ready") or [],
        "follow_ups": doc.follow_ups(document) if status == "ready" else [],
        "conflicts": document.get("conflicts") or [],
        "removed": document.get("removed") or [],
        "checked_by": document.get("checked_by"),
        "undo": str(history[-1]["label"]) if history else None,
        "saved": {key: value for key, value in saved.items() if key != "view"} if saved else None,
        **({"withheld": document["withheld"]} if document.get("withheld") else {}),
    }


def _shown(unit: dict[str, Any], hidden: set[int]) -> dict[str, Any]:
    check = unit.get("check")
    if not check or not hidden:
        return unit
    claims = [
        {key: value for key, value in claim.items() if key not in {"quote", "span"}}
        if claim.get("passage") in hidden
        else claim
        for claim in check.get("claims") or []
    ]
    return {**unit, "check": {**check, "claims": claims}}


def listing(context: ServiceContext, caller: Caller, *, limit: int = 20) -> dict[str, Any]:
    from pheasant.services.artifacts import COLUMNS, _record

    limit = max(1, min(int(limit or 20), MAX_LISTED))
    who = _who(caller.principal)
    drafts: list[dict[str, Any]] = []
    read = 0
    while len(drafts) < limit:
        rows = context.state.rows(
            f"SELECT {COLUMNS} FROM saved_artifacts WHERE kb_id=? AND kind=? "
            "AND archived_at IS NULL ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
            (context.knowledge_base(), store.KIND, MAX_LISTED, read),
        )
        drafts += [
            summary_of(record)
            for record in map(_record, rows)
            if record["payload"].get("scope", "org") == "org" or record.get("owner") == who
        ]
        read += len(rows)
        if len(rows) < MAX_LISTED:
            break
    return {"knowledge_base": store.kb_name(context), "drafts": drafts[:limit]}


def summary_of(record: dict[str, Any]) -> dict[str, Any]:
    document = store.document_of(record)
    saved = record["payload"].get("saved") or {}
    form = forms.by_intent(str(document["brief"].get("intent") or "")) or {}
    return {
        "id": document["id"],
        "title": document["title"],
        "form": form.get("name"),
        "status": document["status"],
        "revision": document["revision"],
        "saved_revision": saved.get("revision"),
        "updated_at": document["updated_at"],
        "owner": record.get("owner"),
        "support": document.get("support"),
    }


def answer(
    context: ServiceContext,
    draft_id: str,
    answers: dict[str, Any],
    caller: Caller,
    *,
    confirm: bool = False,
    expected: int | None = None,
) -> dict[str, Any]:
    if not isinstance(answers, dict) or not answers:
        raise InvalidRequest("send at least one answer: intent, reader, scope, latitude")
    record = store.load(context, draft_id, caller.principal)
    before = store.document_of(record)
    written = any(True for _ in doc.sentences(before))
    preview = _stricter_preview(before, answers.get("latitude"))
    if preview and not confirm:
        return {**present(context, record, caller), "would_remove": preview, "applied": False}

    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> tuple[list[str], list]:
        try:
            changed = draft_brief.apply_answers(document["brief"], answers)
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc
        document["questions"] = [
            {**q, "selected": document["brief"]["latitude"]["value"]}
            if q["id"] == "latitude"
            else q
            for q in document.get("questions") or []
            if q.get("setting") or q["id"] not in answers
        ]
        bare: list[dict[str, Any]] = []
        if "intent" in changed:
            if written:
                bare = draft_outline.reshape(document)
            else:
                document["sections"] = bare = draft_outline.from_form(document)
        elif "scope" in changed and not written:
            bare = document["sections"]
        if preview:
            for item in preview:
                section = doc.find_section(document, item["section"])
                if section is not None:
                    doc.drop_sentence(section, item["id"])
            writing.note_removed(document, [{**item, "reason": "stricter"} for item in preview])
        return changed, [section["id"] for section in bare]

    record, (changed, bare) = store.change(
        context,
        draft_id,
        caller.principal,
        apply,
        expected=expected,
        undo="Change what the draft is for",
    )
    if bare:
        record = refill(context, draft_id, bare, caller)
    result = {**present(context, record, caller), "applied": True, "changed": changed}
    if "latitude" in changed and written and not preview:
        result["proposals"] = [
            {"section": s["id"], "title": s["title"]}
            for s in store.document_of(record)["sections"]
            if s.get("gap") or draft_outline.support_of(store.document_of(record), s) != "good"
        ]
    return result


def _stricter_preview(document: dict[str, Any], level: Any) -> list[dict[str, Any]]:
    wanted = forms.level(str(level or ""))
    if wanted is None or not forms.stricter(wanted["id"], writing.level_of(document)):
        return []
    import copy

    trial = copy.deepcopy(document)
    dropped: list[dict[str, Any]] = []
    if wanted["id"] in {"strict", "minimal"}:
        for section, unit in list(doc.sentences(trial)):
            if unit["origin"] == "added" and not unit.get("edited"):
                if wanted["id"] == "strict" or section.get("critical"):
                    doc.drop_sentence(section, unit["id"])
    doc.cap_added(trial, float(wanted["cap"]))
    left = {unit["id"] for _section, unit in doc.sentences(trial)}
    for section, unit in doc.sentences(document):
        if unit["id"] not in left:
            dropped.append({"id": unit["id"], "section": section["id"], "text": unit["text"]})
    return dropped


def refill(
    context: ServiceContext, draft_id: str, section_ids: list[str], caller: Caller
) -> dict[str, Any]:
    record = store.load(context, draft_id, caller.principal)
    draft = store.document_of(record)
    chosen = [s for s in draft["sections"] if s["id"] in section_ids]
    scope = str(record["payload"].get("scope") or "org")
    draft_outline.fill(context, draft, chosen, caller, scope=scope)
    by_index = doc.source_by_index(draft)

    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        for section in chosen:
            held = doc.find_section(document, section["id"])
            if held is None:
                continue
            passages = [
                {key: value for key, value in by_index[n].items() if key != "index"}
                for n in section["passages"]
            ]
            held["passages"] = evidence.add_sources(document, passages)

    return store.change(context, draft_id, caller.principal, apply, quiet=True)[0]


def outline(
    context: ServiceContext,
    draft_id: str,
    sections: list[Any],
    caller: Caller,
    *,
    expected: int | None = None,
) -> dict[str, Any]:
    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> list[str]:
        arranged, fresh = draft_outline.arrange(document, sections)
        document["sections"] = arranged
        return [section["id"] for section in fresh]

    record, fresh = store.change(
        context,
        draft_id,
        caller.principal,
        apply,
        expected=expected,
        undo="Change the outline",
    )
    if fresh:
        record = refill(context, draft_id, fresh, caller)
    return present(context, record, caller)


def write(
    context: ServiceContext,
    draft_id: str,
    caller: Caller,
    *,
    sections: list[str] | None = None,
    additions_only: bool = False,
    wait: bool = False,
    expected: int | None = None,
) -> dict[str, Any]:
    if additions_only and not sections:
        raise InvalidRequest("name the sections to add ideas to")
    started = writing.begin(
        context,
        draft_id,
        caller,
        sections=sections,
        additions_only=additions_only,
        expected=expected,
        wait=wait,
    )
    return {**get(context, draft_id, caller), **started}


def put_section(
    context: ServiceContext,
    draft_id: str,
    section_id: str,
    markdown: str,
    caller: Caller,
    *,
    heading: str | None = None,
    written_by: str = "person",
    expected: int | None = None,
) -> dict[str, Any]:
    if written_by not in {"person", "pheasant"}:
        raise InvalidRequest("written_by must be person or pheasant")

    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> tuple[str, set[str]]:
        section = doc.find_section(document, section_id)
        if section is None:
            raise InvalidRequest(f"this draft has no section {section_id}")
        before = {unit["id"] for unit in doc.units(section)}
        level = writing.level_of(document)
        refused = writing.place(document, section, markdown, level, written_by=written_by)
        if heading:
            section["heading"] = " ".join(heading.split())[:160]
            section["titled_by"] = "person"
        if document["status"] == "shaping":
            document["status"] = "ready"
        return refused, {unit["id"] for unit in doc.units(section)} - before

    record, (refused, fresh) = store.change(
        context,
        draft_id,
        caller.principal,
        apply,
        expected=expected,
        undo="Edit a section",
    )
    if fresh:
        llm = draft_checks.writer_model(context, caller.credential)
        if written_by == "person":
            fixes.recheck(context, draft_id, caller, llm, fresh)
        else:
            writing.finish(context, draft_id, caller, llm, only=fresh)
    return {**get(context, draft_id, caller), "refused": refused}


def retitle(
    context: ServiceContext,
    draft_id: str,
    title: str,
    caller: Caller,
    *,
    expected: int | None = None,
) -> dict[str, Any]:
    title = " ".join(str(title or "").split())[:160]
    if not title:
        raise InvalidRequest("a draft needs a title")

    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        document["title"] = title

    record, _ = store.change(
        context, draft_id, caller.principal, apply, expected=expected, undo="Rename the draft"
    )
    return present(context, record, caller)


def check(
    context: ServiceContext, draft_id: str, caller: Caller, *, force: bool = False
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    llm = draft_checks.writer_model(context, caller.credential)
    record = _checked(context, draft_id, caller, force=True)
    if writing.writing_now(store.document_of(record)):
        raise InvalidRequest("this draft is being written now; check it once it is done")
    if force:

        def forget(document: dict[str, Any], _payload: dict[str, Any]) -> None:
            document["checks"] = {}

        store.change(context, draft_id, caller.principal, forget, quiet=True)
    status = store.document_of(record)["status"]
    record = writing.finish(context, draft_id, caller, llm)
    if status == "shaping":

        def keep(document: dict[str, Any], _payload: dict[str, Any]) -> None:
            document["status"] = "shaping"

        record, _ = store.change(context, draft_id, caller.principal, keep, quiet=True)
    return draft_checks.compact(store.document_of(record))


def undo(
    context: ServiceContext, draft_id: str, caller: Caller, *, expected: int | None = None
) -> dict[str, Any]:
    record, label = store.change(
        context, draft_id, caller.principal, store.step_back, expected=expected
    )
    return {**present(context, record, caller), "undone": label}


def save_version(
    context: ServiceContext, draft_id: str, caller: Caller, *, expected: int | None = None
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    record = _checked(context, draft_id, caller)
    document = store.document_of(record)
    if expected is not None and int(expected) != int(document["revision"]):
        from pheasant.services.errors import DraftChanged

        raise DraftChanged(int(document["revision"]))
    if not any(True for _ in doc.sentences(document)):
        raise InvalidRequest("there is nothing written to save yet")
    if writing.writing_now(document):
        raise InvalidRequest("this draft is being written now; save it once it is done")
    scope = str(record["payload"].get("scope") or "org")
    view = export_view(document, readable=evidence.shared_with_all(context, scope))
    files = draft_exports.describe(view)
    revision = int(document["revision"])

    def apply(document: dict[str, Any], payload: dict[str, Any]) -> None:
        earlier = payload.get("saved") or {}
        payload["saved"] = {
            "revision": revision,
            "at": store.now(),
            "by": _who(caller.principal),
            "files": files,
            "view": store.pack(view),
            "earlier": [
                *(earlier.get("earlier") or []),
                *([{"revision": earlier["revision"], "at": earlier["at"]}] if earlier else []),
            ][-20:],
        }

    record, _ = store.change(context, draft_id, caller.principal, apply, quiet=True)
    _publish(context, record)
    return present(context, store.load(context, draft_id, caller.principal), caller)


def _publish(context: ServiceContext, record: dict[str, Any]) -> None:
    from pheasant.artifacts import publications
    from pheasant.services import artifacts

    kb_id = context.knowledge_base()
    saved = record["payload"]["saved"]
    kept = {
        "id": record["id"],
        "kind": store.KIND,
        "title": record["title"],
        "payload": {"saved": saved, "citations": record["payload"]["citations"]},
    }
    publications.publish(context.state, kb_id, record["id"], kept)
    context.state.execute(
        "UPDATE saved_artifacts SET publication_state='published' WHERE id=? AND kb_id=?",
        (record["id"], kb_id),
    )
    artifacts._publish(context, record)


def export(
    context: ServiceContext,
    draft_id: str,
    caller: Caller,
    format: str = "html",  # noqa: A002 - the public parameter's name
) -> Any:
    record = _checked(context, draft_id, caller)
    return draft_exports.export(context, record, caller.principal, format)


def catalog() -> dict[str, Any]:
    from pheasant.drafts import FORMATS

    return {**forms.public_catalog(), "formats": list(FORMATS), "fixes": list(fixes.ACTIONS)}


def schema() -> dict[str, Any]:
    import json
    from importlib.resources import files

    return json.loads(files("pheasant.drafts").joinpath("schema.json").read_text("utf-8"))
