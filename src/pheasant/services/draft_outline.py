from __future__ import annotations

from typing import Any

from pheasant.assistant import draft_brief
from pheasant.drafts import document as doc
from pheasant.drafts import forms
from pheasant.drafts.words import content_words
from pheasant.services import ServiceContext
from pheasant.services import draft_evidence as evidence
from pheasant.services.draft_store import Caller
from pheasant.services.errors import InvalidRequest

MAX_SECTIONS = 12


def relevant(passages: list[dict[str, Any]], topic: str) -> list[dict[str, Any]]:
    wanted = content_words(topic)
    if not wanted:
        return passages
    return [
        passage
        for passage in passages
        if wanted
        & content_words(f"{passage['path']} {passage.get('section') or ''} {passage['text']}")
    ]


def support_of(document: dict[str, Any], section: dict[str, Any]) -> str:
    by_index = doc.source_by_index(document)
    held = [by_index[n] for n in section["passages"] if n in by_index]
    if not held:
        return "none"
    wanted = content_words(f"{section['title']} {section['query']}")
    about = [
        source
        for source in held
        if wanted & content_words(f"{source.get('section') or ''} {source['text']}")
    ]
    return "good" if len(held) > 1 and about else "thin"


def fill(
    context: ServiceContext,
    document: dict[str, Any],
    sections: list[dict[str, Any]],
    caller: Caller,
    *,
    scope: str,
) -> None:
    topic = draft_brief.topic_of(document.get("request") or document["title"])
    brief_scope = (document.get("brief") or {}).get("scope") or {}
    focus = str(brief_scope.get("value") or "") if brief_scope.get("by") != "assumed" else ""
    if not topic or topic == "Untitled draft":
        return
    queries = [f"{topic} {focus} {section['query']}".strip() for section in sections]
    found = evidence.gather_many(
        context,
        queries,
        knowledge_base=document["knowledge_base"],
        principal=caller.principal,
        groups=caller.groups,
        scope=scope,
        within=document.get("within"),
    )
    for section, (passages, withheld) in zip(sections, found, strict=True):
        section["passages"] = evidence.add_sources(document, relevant(passages, f"{topic} {focus}"))
        if withheld:
            section["withheld"] = withheld


def from_form(document: dict[str, Any]) -> list[dict[str, Any]]:
    form = forms.by_intent(str(document["brief"]["intent"]))
    return [doc.section_from(document, spec) for spec in (form or {}).get("sections") or []]


def from_request(document: dict[str, Any], outline: list[Any]) -> list[dict[str, Any]]:
    if len(outline) > MAX_SECTIONS:
        raise InvalidRequest(f"an outline holds at most {MAX_SECTIONS} sections")
    form = forms.by_intent(str(document["brief"]["intent"])) or {}
    by_role = {spec["role"]: spec for spec in form.get("sections") or []}
    sections = []
    for entry in outline:
        spec = {"title": entry} if isinstance(entry, str) else dict(entry or {})
        known = by_role.get(str(spec.get("role") or "")) or next(
            (
                item
                for item in by_role.values()
                if item["title"].lower() == str(spec.get("title") or "").strip().lower()
            ),
            {},
        )
        title = str(spec.get("title") or known.get("title") or "").strip()
        if not title:
            raise InvalidRequest("every section of an outline needs a title")
        given = {key: value for key, value in spec.items() if value and key != "id"}
        sections.append(doc.section_from(document, {**known, **given, "titled_by": "person"}))
    return sections


def arrange(
    document: dict[str, Any], entries: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not entries:
        raise InvalidRequest("an outline needs at least one section")
    if len(entries) > MAX_SECTIONS:
        raise InvalidRequest(f"an outline holds at most {MAX_SECTIONS} sections")
    held = {section["id"]: section for section in document["sections"]}
    arranged: list[dict[str, Any]] = []
    fresh: list[dict[str, Any]] = []
    for entry in entries:
        entry = {"title": entry} if isinstance(entry, str) else dict(entry or {})
        section = held.pop(str(entry.get("id") or ""), None)
        if section is None:
            if entry.get("id"):
                raise InvalidRequest(f"this draft has no section {entry['id']}")
            section = from_request(document, [entry])[0]
            fresh.append(section)
        title = " ".join(str(entry.get("title") or "").split())[:120]
        if title and title != section["title"]:
            section["title"] = section["heading"] = title
            section["titled_by"] = "person"
        if entry.get("job"):
            section["job"] = " ".join(str(entry["job"]).split())[:300]
        if entry.get("shape") in forms.SHAPES:
            section["shape"] = entry["shape"]
        arranged.append(section)
    return arranged, fresh


KINSHIP = 2


def reshape(document: dict[str, Any]) -> list[dict[str, Any]]:
    before = document["sections"]
    fresh = from_form(document)
    homes = {section["role"]: section for section in fresh}
    left: list[dict[str, Any]] = []
    for old in before:
        if not any(True for _ in doc.units(old)):
            continue
        near = (old["role"], *forms.kin(old["role"]))
        home = next((homes[role] for role in near if role in homes), None)
        if home is None:
            words = content_words(
                f"{old['title']} {old['job']} " + " ".join(u["text"] for u in doc.units(old))
            )
            scored = [
                (len(words & content_words(f"{s['title']} {s['job']} {s['query']}")), -n, s)
                for n, s in enumerate(fresh)
            ]
            score, _place, best = max(scored, key=lambda item: item[:2])
            home = best if score >= KINSHIP else None
        if home is None:
            left.append(old)
            continue
        home["blocks"] += old["blocks"]
        home["passages"] = list(dict.fromkeys([*home["passages"], *old["passages"]]))
        home["status"] = "written"
        if home["role"] == old["role"] or old.get("titled_by") == "person":
            home["heading"] = old["heading"]
        if old.get("gap") and not home.get("gap"):
            home["gap"] = old["gap"]
    if left:
        kept = doc.section_from(
            document,
            {
                "role": "kept",
                "title": "Kept from the previous outline",
                "job": "Hold what had no place in the new outline.",
                "titled_by": "person",
            },
        )
        for old in left:
            kept["blocks"] += old["blocks"]
            kept["passages"] = list(dict.fromkeys([*kept["passages"], *old["passages"]]))
        kept["status"] = "written"
        fresh.append(kept)
    document["sections"] = fresh
    return [section for section in fresh if not section["passages"]]
