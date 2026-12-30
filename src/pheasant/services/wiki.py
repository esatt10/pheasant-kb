from __future__ import annotations

import base64
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.drafts import document as doc
from pheasant.persistence import wiki_tables as tables
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import (
    ServiceContext,
    audit,
    draft_checks,
    draft_evidence,
    kb_scope,
    wiki_bundle,
    wiki_plan,
    wiki_settings,
    wiki_upkeep,
)
from pheasant.services import draft_store as drafts
from pheasant.services import wiki_store as store
from pheasant.services.artifact_scope import source_of
from pheasant.services.errors import (
    InvalidRequest,
    UnknownKnowledgeBase,
    WikiOff,
    WikiPageNotFound,
)
from pheasant.services.private_visibility import owns_private_kb, require_open
from pheasant.services.wiki_identity import described

SECURITY = "security.manage"
MAX_MCP_BYTES = 4_000_000
MAX_LISTED = 500
READY, NOTHING = "ready", "nothing"
ALL_WRITTEN = "The most relevant topics already have their pages."


def _open(context: ServiceContext) -> str:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base()
    require_open(context, kb_id)
    return kb_id


def _owner_right(context: ServiceContext, kb_id: str) -> None:
    if not owns_private_kb(context, kb_id):
        require_permission(SECURITY)


def _shown(context: ServiceContext) -> str:
    kb_id = _open(context)
    if not wiki_upkeep.visible(context, kb_id):
        raise WikiOff()
    return kb_id


def _reader(context: ServiceContext, principal: str | None, groups: list[str] | None) -> Any:
    return draft_evidence.readable_by(context, principal, groups)


def _seen(document: dict[str, Any], readable: Any) -> tuple[dict[str, Any], int]:
    closed = {int(s["index"]) for s in document["sources"] if not readable(s)}
    if not closed:
        return document, 0
    held = drafts.unpack(drafts.pack(document))
    hidden = 0
    for section, unit in list(doc.sentences(held)):
        if closed & set(unit["citations"]):
            doc.drop_sentence(section, unit["id"])
            hidden += 1
    held["sections"] = [s for s in held["sections"] if any(True for _ in doc.units(s))]
    held["sources"] = [s for s in held["sources"] if s["index"] not in closed]
    return doc.refresh(held), hidden


def _entry(page: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": page["slug"],
        "title": page["title"],
        "kind": page["kind"],
        "state": page["state"],
        "documents": page["documents"],
        "revision": page["revision"],
        "updated_at": page["updated_at"],
    }


def status(context: ServiceContext) -> dict[str, Any]:
    kb_id = _open(context)
    work = tables.work(context.state, kb_id)
    settings = wiki_settings.current(context)
    counts: dict[str, int] = {}
    for page in tables.pages(context.state, kb_id):
        counts[page["state"]] = counts.get(page["state"], 0) + 1
    progress = {key: held for key, held in work["progress"].items() if key != "recent"}
    if work["state"] != tables.RUNNING:
        progress.pop("now", None)
    return {
        "enabled": settings.enabled,
        "state": work["state"] if settings.enabled else "off",
        "waiting": bool(work["changed"] or work["build"]) and settings.enabled,
        "first_built_at": work["first_built_at"],
        "pages": counts.get(tables.PUBLISHED, 0),
        "held": counts.get(tables.HELD, 0),
        "set_aside": counts.get(tables.SET_ASIDE, 0),
        "progress": progress,
        "publishing": settings.publishing,
        "can_edit": allowed("artifacts.manage"),
        "can_manage": allowed(SECURITY) or owns_private_kb(context, kb_id),
    }


def has_pages(context: ServiceContext, kb_id: str) -> bool:
    with kb_scope.bound_owner(context.state, kb_id):
        return wiki_upkeep.visible(context, kb_id) and bool(
            tables.pages(context.state, kb_id, tables.PUBLISHED)
        )


def index(
    context: ServiceContext,
    *,
    query: str = "",
    principal: str | None = None,
    groups: list[str] | None = None,
) -> dict[str, Any]:
    kb_id = _open(context)
    told = {"knowledge_base": kb_id, "wiki": status(context), "pages": []}
    if not wiki_upkeep.visible(context, kb_id):
        return told
    readable = _reader(context, principal, groups)
    words = str(query or "").lower().split()
    summaries = {
        str(row["id"]): str(row["summary"] or "")
        for row in context.state.rows(
            "SELECT id, payload_json::jsonb ->> 'summary' AS summary FROM saved_artifacts "
            "WHERE kb_id=? AND kind=?",
            (kb_id, store.KIND),
        )
    }
    found = []
    for page in tables.pages(context.state, kb_id, tables.PUBLISHED, tables.HELD):
        if page["state"] == tables.HELD and not page["documents"]:
            continue
        open_all = all(readable({"source": s, "path": p}) for s, p in page["sources"])
        if not open_all and not any(readable({"source": s, "path": p}) for s, p in page["sources"]):
            continue
        entry = _entry(page)
        entry["summary"] = summaries.get(str(page["artifact_id"]), "") if open_all else ""
        text = f"{page['title']} {page['kind']} {entry['summary']}".lower()
        if all(word in text for word in words):
            found.append(entry)
    if allowed("artifacts.manage"):
        told["set_aside"] = [
            {"slug": page["slug"], "title": page["title"]}
            for page in tables.pages(context.state, kb_id, tables.SET_ASIDE)
            if all(readable({"source": s, "path": p}) for s, p in page["sources"])
        ][:MAX_LISTED]
    told["pages"] = found[:MAX_LISTED]
    told["total"] = len(found)
    return told


def _links(
    context: ServiceContext, kb_id: str, page: dict[str, Any], text: str
) -> list[dict[str, Any]]:
    from pheasant.extensions import wiki_subjects

    low, mine = f" {text.lower()} ", {tuple(pair) for pair in page["sources"]}
    found = []
    for other in tables.pages(context.state, kb_id, tables.PUBLISHED, tables.HELD):
        if other["slug"] == page["slug"]:
            continue
        named = f"{other['title'].lower()}" in low
        shared = len(mine & {tuple(pair) for pair in other["sources"]})
        if named or shared >= 2:
            found.append((not named, -shared, other["title"], other["slug"]))
    links = [{"title": title, "slug": slug} for _n, _s, title, slug in sorted(found)[:12]]
    for name, node in sorted(wiki_subjects(context.state, kb_id).items()):
        if len(name) > 2 and name.lower() in low and node.startswith("gtm:"):
            links.append({"title": name, "company": node.removeprefix("gtm:")})
    return links[:16]


def _view(
    context: ServiceContext,
    page: dict[str, Any],
    record: dict[str, Any],
    document: dict[str, Any],
    readable: Any,
) -> dict[str, Any]:
    kb_id = context.knowledge_base()
    seen, hidden = _seen(document, readable)
    if not store.count(seen):
        raise WikiPageNotFound(page["slug"])
    cited = {n for _section, unit in doc.sentences(seen) for n in unit["citations"]}
    text = " ".join(unit["text"] for _section, unit in doc.sentences(seen))
    held = record["payload"]["wiki"]
    return {
        **_entry(page),
        "id": record["id"],
        "knowledge_base": kb_id,
        "written_by": described(record),
        "revision": int(record["payload"]["draft"]["revision"]),
        "public_revision": int(document["revision"]),
        "support": seen.get("support") or doc.refresh(seen)["support"],
        "sections": [
            {
                "id": section["id"],
                "heading": section["heading"],
                "blocks": [
                    {
                        **{k: v for k, v in block.items() if k != "sentences"},
                        "sentences": [
                            {
                                "id": unit["id"],
                                "text": unit["text"],
                                "citations": unit["citations"],
                                "state": doc.state_of(unit),
                                **({"cells": unit["cells"]} if "cells" in unit else {}),
                                **({"edited": True} if unit.get("edited") else {}),
                                **(
                                    {"note": unit["stale_note"]}
                                    if unit.get("stale") and unit.get("stale_note")
                                    else {}
                                ),
                            }
                            for unit in block["sentences"]
                        ],
                    }
                    for block in section["blocks"]
                ],
            }
            for section in seen["sections"]
        ],
        "sources": [
            {
                key: source.get(key)
                for key in ("index", "source", "path", "section", "url", "chunk_id", "text")
                if source.get(key) is not None
            }
            for source in seen["sources"]
            if source["index"] in cited
        ],
        "withheld": hidden,
        "related": _links(context, kb_id, page, text),
        "log": _log(held["log"], hidden),
        "can_undo": bool(record["payload"].get("undo")),
    }


def _log(entries: list[dict[str, Any]], hidden: int) -> list[dict[str, Any]]:
    kept = ("at", "did", "by", "why", "sections", "sentences")
    names = kept if hidden else (*kept, "sources", "superseded")
    return [{k: entry[k] for k in names if k in entry} for entry in reversed(entries)]


def read(
    context: ServiceContext,
    slug: str,
    *,
    principal: str | None = None,
    groups: list[str] | None = None,
) -> dict[str, Any]:
    _shown(context)
    page, record = store.load(context, slug)
    document = store.shown(record["payload"])
    if page["state"] not in (tables.PUBLISHED, tables.HELD) or document is None:
        raise WikiPageNotFound(slug)
    return _view(context, page, record, document, _reader(context, principal, groups))


def held(
    context: ServiceContext, principal: str | None = None, groups: list[str] | None = None
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    kb_id = _shown(context)
    readable = _reader(context, principal, groups)
    found = []
    for page in tables.pages(context.state, kb_id, tables.HELD):
        _row, record = store.load(context, page["slug"])
        payload = record["payload"]
        try:
            proposed = _view(context, page, record, payload["draft"], readable)
        except WikiPageNotFound:
            continue
        public = store.shown(payload)
        before = {u["text"] for _s, u in doc.sentences(public)} if public else set()
        now = {
            unit["text"]
            for section in proposed["sections"]
            for block in section["blocks"]
            for unit in block["sentences"]
        }
        found.append(
            {
                "slug": page["slug"],
                "title": page["title"],
                "why": page["reason"],
                "revision": proposed["revision"],
                "new_page": public is None,
                "added": sorted(now - before)[:40],
                "removed": [] if proposed["withheld"] else sorted(before - now)[:40],
                "proposed": proposed,
            }
        )
    return {"knowledge_base": kb_id, "held": found}


def _actor(principal: str | None = None) -> str:
    return effective_principal(principal) or "local"


def _said(context: ServiceContext, did: str, slug: str, **more: Any) -> None:
    audit.record(
        context.state,
        f"wiki.{did}",
        "wiki_page",
        slug,
        knowledge_base=context.knowledge_base(),
        details=more or None,
    )


def decide(
    context: ServiceContext, slug: str, publish: bool, *, revision: int | None = None
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    _shown(context)
    page, _record = store.load(context, slug)
    if page["state"] != tables.HELD:
        raise InvalidRequest(f"the page {slug} is not waiting for a steward")
    who = _actor()

    def settle(document: dict[str, Any], payload: dict[str, Any]) -> bool:
        wiki, public = payload["wiki"], store.shown(payload)
        if publish:
            wiki.update(state=tables.PUBLISHED, reason="", published=None)
            store.note(payload, "published", who)
        elif public is None:
            wiki.update(state=tables.DROPPED, reason="A steward turned it down.")
            store.note(payload, "turned down", who)
        else:
            public["revision"] = document["revision"]
            payload["draft"] = public
            wiki.update(state=tables.PUBLISHED, reason="", published=None)
            store.note(payload, "kept as it was", who)
        return public is None and not publish

    record, _gone = store.change(
        context,
        slug,
        settle,
        expected=revision,
        undo="Before it was published" if publish else None,
        announce="published" if publish else None,
    )
    if publish:
        store.project(context, record)
    _said(context, "published" if publish else "turned_down", slug)
    return {"slug": slug, "state": record["payload"]["wiki"]["state"]}


def edit(
    context: ServiceContext,
    slug: str,
    sentence: str,
    text: str,
    *,
    revision: int | None = None,
    principal: str | None = None,
    groups: list[str] | None = None,
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    _shown(context)
    words = " ".join(str(text or "").split())
    if len(words) > 1000:
        raise InvalidRequest("a sentence holds at most 1,000 characters")
    page, _record = store.load(context, slug)
    if page["state"] == tables.HELD:
        raise InvalidRequest("publish or turn down the waiting version of this page first")
    read(context, slug, principal=principal, groups=groups)
    llm, who = draft_checks.writer_model(context), _actor(principal)

    def apply(document: dict[str, Any], payload: dict[str, Any]) -> str:
        found = doc.find_sentence(document, sentence)
        if found is None:
            raise InvalidRequest(f"this page has no sentence {sentence}")
        section, _block, unit = found
        if not words:
            doc.drop_sentence(section, unit["id"])
            store.note(payload, "sentence removed", who)
            return "removed"
        clean, cited, _marked = doc.read_marks(words)
        known = set(doc.source_by_index(document))
        unit["text"] = clean
        unit["citations"] = [n for n in cited if n in known] or unit["citations"]
        unit["edited"], unit["origin"] = True, "source" if unit["citations"] else "person"
        for key in ("check", "stale", "stale_note", "cells"):
            unit.pop(key, None)
        store.note(payload, "edited", who)
        return "edited"

    record, did = store.change(context, slug, apply, expected=revision, undo="Before the edit")
    if did == "edited":
        document = record["payload"]["draft"]
        seen = draft_checks.fingerprints(document)
        found = draft_checks.judge(document, llm, only={sentence})
        record, _ = store.change(
            context, slug, lambda held, _payload: draft_checks.record(held, found, seen)
        )
    store.project(context, record)
    _said(context, "edited", slug, sentence=sentence)
    return read(context, slug, principal=principal, groups=groups)


def undo(context: ServiceContext, slug: str, *, revision: int | None = None) -> dict[str, Any]:
    require_permission("artifacts.manage")
    _shown(context)

    def back(document: dict[str, Any], payload: dict[str, Any]) -> str:
        label = store.step_back(document, payload)
        payload["wiki"].update(state=tables.PUBLISHED, reason="", published=None)
        store.note(payload, "taken back", _actor())
        return label

    record, label = store.change(context, slug, back, expected=revision, announce="taken back")
    store.project(context, record)
    _said(context, "undone", slug)
    return {"slug": slug, "state": tables.PUBLISHED, "undone": label}


def plan(context: ServiceContext, action: str, subject: str, note: str = "") -> dict[str, Any]:
    require_permission("artifacts.manage")
    kb_id = _shown(context)
    named = " ".join(str(subject or "").split())[:80]
    if action not in ("pin", "unpin", "drop", "keep", "note"):
        raise InvalidRequest("a page plan can pin, unpin, drop, keep or note a subject")
    if not named:
        raise InvalidRequest("name the subject or page")
    page = tables.page(context.state, kb_id, named.lower())
    title, slug = (page["title"], page["slug"]) if page else (named, store.slug_for(context, named))
    page = page or tables.page(context.state, kb_id, slug)
    chosen = tables.work(context.state, kb_id)["plan"]
    lists = {
        name: [t for t in chosen.get(name) or [] if t != title] for name in ("pinned", "dropped")
    }
    notes = dict(chosen.get("notes") or {})
    if action == "pin":
        lists["pinned"].append(title)
    if action == "drop":
        lists["dropped"].append(title)
    if action == "note":
        lists = {name: chosen.get(name) or [] for name in lists}
        notes[slug] = str(note or "")[:600]
        if not notes[slug]:
            notes.pop(slug)
    tables.change(context.state, kb_id, source_of(context), plan={**lists, "notes": notes})
    if page and action == "drop" and page["state"] != tables.DROPPED:
        tables.set_state(
            context.state, kb_id, page["slug"], tables.DROPPED, "A steward dropped it."
        )
    if page and action in ("keep", "pin") and page["state"] in (tables.DROPPED, tables.SKIPPED):
        record = store.record_of(context, page["artifact_id"])
        back = record["payload"]["wiki"]["state"] if record else tables.RETIRED
        back = back if back != tables.DROPPED else tables.HELD
        tables.set_state(context.state, kb_id, page["slug"], back)
    if page and action == "pin" and page["state"] == tables.SET_ASIDE:
        wiki_upkeep.bring_back(context, page)
    _said(context, f"plan_{action}", slug)
    return {"slug": slug, "title": title, "action": action, "plan": {**lists, "notes": notes}}


def estimate(context: ServiceContext, subjects: list[str] | None = None) -> dict[str, Any]:
    kb_id = _shown(context)
    require_permission("artifacts.manage")
    settings = wiki_settings.current(context)
    plan = tables.work(context.state, kb_id)["plan"]
    line = wiki_plan.ranked(context, settings.min_documents, plan)
    waiting = wiki_plan.missing(line, settings.max_pages)
    asked = set(subjects or [])
    if asked:
        waiting = [one for one in waiting if one.slug in asked or one.title in asked]
    each, model = wiki_upkeep.page_cost(context)
    return {
        "knowledge_base": kb_id,
        "pages": len(waiting),
        "subjects": [one.as_dict() for one in waiting[:100]],
        "model": model,
        "each": each,
        "cost": None if each is None else round(each * len(waiting), 4),
        "first_build_limit": settings.first_build_limit,
    }


def build(
    context: ServiceContext, *, limit: float | None = None, subjects: list[str] | None = None
) -> dict[str, Any]:
    kb_id = _shown(context)
    _owner_right(context, kb_id)
    told = estimate(context, subjects)
    if limit is None:
        return {**told, "status": "estimate", "says": "Send limit with the most it may cost."}
    if isinstance(limit, bool) or not 0 <= float(limit) <= 1000:
        raise InvalidRequest("limit is the most this build may cost, in dollars, up to 1000")
    if not told["pages"]:
        least = wiki_settings.current(context).min_documents
        written = tables.pages(context.state, kb_id, tables.PUBLISHED, tables.HELD)
        says = (
            ALL_WRITTEN
            if written
            else f"No subject is named in {least} documents yet, so there is no page to write."
        )
        return {**told, "status": NOTHING, "says": says}
    if told["each"] is None:
        raise InvalidRequest("the model has no stated price, so a limit cannot be held")
    wanted = {one["slug"] for one in told["subjects"]} if subjects else set()
    tables.ask(
        context.state,
        kb_id,
        source_of(context),
        {"id": secrets.token_hex(6), "limit": float(limit), "subjects": sorted(wanted)},
    )
    _said(context, "build_asked", kb_id, limit=float(limit), pages=told["pages"])
    return {**told, "status": "queued", "limit": float(limit)}


def pause(context: ServiceContext, paused: bool) -> dict[str, Any]:
    kb_id = _shown(context)
    _owner_right(context, kb_id)
    tables.change(
        context.state,
        kb_id,
        source_of(context),
        state=tables.PAUSED if paused else tables.IDLE,
    )
    _said(context, "paused" if paused else "resumed", kb_id)
    return status(context)


def remove(context: ServiceContext, slugs: list[str]) -> dict[str, Any]:
    kb_id = _open(context)
    _owner_right(context, kb_id)
    if not slugs or len(slugs) > MAX_LISTED:
        raise InvalidRequest(f"name 1 to {MAX_LISTED} pages")
    from pheasant.services import agent_settings

    until = datetime.now(UTC) + timedelta(days=agent_settings.rules(context).hold_days)
    gone = []
    for slug in dict.fromkeys(slugs):
        page = tables.page(context.state, kb_id, slug)
        if page is None or page["state"] == tables.REMOVED:
            continue
        tables.set_state(
            context.state, kb_id, slug, tables.REMOVED, until.isoformat(timespec="seconds")
        )
        gone.append(slug)
    store.take_down(context, gone)
    for slug in gone:
        _said(context, "removed", slug)
    return {"removed": gone, "until": until.isoformat(timespec="seconds")}


def removed(context: ServiceContext, names: list[str]) -> list[str]:
    kb_id = _open(context)
    held = tables.pages(context.state, kb_id, tables.REMOVED)
    said = {str(name).lower() for name in names}
    found = [one["slug"] for one in held if {one["slug"], one["title"].lower()} & said]
    if len(found) != len(said) or not found:
        raise InvalidRequest("Name wiki pages that were deleted less than the hold ago.")
    return sorted(found)


def restore(context: ServiceContext, slugs: list[str]) -> dict[str, Any]:
    kb_id = _open(context)
    _owner_right(context, kb_id)
    back = []
    for slug in dict.fromkeys(slugs or []):
        page = tables.page(context.state, kb_id, slug)
        if page is None or page["state"] != tables.REMOVED:
            continue
        record = store.record_of(context, page["artifact_id"])
        if record is None:
            tables.set_state(context.state, kb_id, slug, tables.RETIRED)
        else:
            tables.set_state(context.state, kb_id, slug, record["payload"]["wiki"]["state"])
        back.append(slug)
    store.put_back(context, back)
    return {"restored": back}


def purge(context: ServiceContext, now: str) -> int:
    rows = context.state.rows(
        "SELECT kb_id, slug, artifact_id FROM wiki_pages WHERE state=? AND reason<? LIMIT 500",
        (tables.REMOVED, now),
    )
    for row in rows:
        with context.state.conn:
            context.state.conn.execute(
                "DELETE FROM saved_artifacts WHERE id=? AND kb_id=? AND kind=?",
                (row["artifact_id"], row["kb_id"], store.KIND),
            )
            context.state.conn.execute(
                "UPDATE wiki_pages SET artifact_id=NULL, state=?, reason='', sources_json='[]' "
                "WHERE kb_id=? AND slug=?",
                (tables.DROPPED, row["kb_id"], row["slug"]),
            )
    return len(rows)


def bundle(
    context: ServiceContext, principal: str | None = None, groups: list[str] | None = None
) -> tuple[str, list[tuple[str, str]]]:
    kb_id = _shown(context)
    readable = _reader(context, principal, groups)
    pages = []
    for page in tables.pages(context.state, kb_id, tables.PUBLISHED, tables.HELD):
        _row, record = store.load(context, page["slug"])
        document = store.shown(record["payload"])
        if document is None:
            continue
        seen, hidden = _seen(document, readable)
        if store.count(seen):
            log = _log(record["payload"]["wiki"]["log"], hidden)
            pages.append({**page, "document": seen, "log": log})
    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    name = str(row.get("name") or kb_id)
    return f"{kb_id}-wiki.zip", wiki_bundle.files(
        f"{name} wiki", pages, tables.work(context.state, kb_id)["plan"]
    )


def export(
    context: ServiceContext, principal: str | None = None, groups: list[str] | None = None
) -> dict[str, Any]:
    name, files = bundle(context, principal, groups)
    data = wiki_bundle.packed(files)
    if len(data) > MAX_MCP_BYTES:
        raise InvalidRequest("this wiki is too large to send here; download it from the app")
    return {
        "name": name,
        "files": [path for path, _text in files],
        "content_base64": base64.b64encode(data).decode("ascii"),
    }


def page_about(
    context: ServiceContext,
    label: str,
    *,
    principal: str | None = None,
    groups: list[str] | None = None,
) -> dict[str, Any] | None:
    from pheasant.graph.entity_registry import name_key

    kb_id = context.knowledge_base()
    if not label or not wiki_upkeep.visible(context, kb_id):
        return None
    wanted = name_key(label) or label.lower()
    rows = context.state.rows(
        "SELECT slug FROM wiki_pages WHERE kb_id=? AND subject=? AND state IN (?,?) LIMIT 1",
        (kb_id, wanted, tables.PUBLISHED, tables.HELD),
    )
    if not rows:
        return None
    try:
        page = read(context, str(rows[0]["slug"]), principal=principal, groups=groups)
    except (WikiPageNotFound, UnknownKnowledgeBase, WikiOff):
        return None
    first = [unit for s in page["sections"][:1] for b in s["blocks"] for unit in b["sentences"]][:4]
    cited = {n for unit in first for n in unit["citations"]}
    return {
        "slug": page["slug"],
        "title": page["title"],
        "summary": " ".join(unit["text"] for unit in first),
        "citations": [s for s in page["sources"] if s["index"] in cited],
        "updated_at": page["updated_at"],
    }


def steward(
    context: ServiceContext,
    slug: str,
    *,
    sentence: str | None = None,
    text: str | None = None,
    publish: bool | None = None,
    undo_last: bool = False,
    plan_action: str | None = None,
    note: str = "",
    revision: int | None = None,
    principal: str | None = None,
    groups: list[str] | None = None,
) -> dict[str, Any]:
    asked = [sentence is not None, publish is not None, bool(undo_last), bool(plan_action)]
    if sum(asked) != 1:
        raise InvalidRequest("change one thing at a time: a sentence, publish, undo or plan")
    if sentence is not None:
        return edit(
            context,
            slug,
            sentence,
            text or "",
            revision=revision,
            principal=principal,
            groups=groups,
        )
    if publish is not None:
        return decide(context, slug, publish, revision=revision)
    if undo_last:
        return undo(context, slug, revision=revision)
    return plan(context, str(plan_action), slug, note)
