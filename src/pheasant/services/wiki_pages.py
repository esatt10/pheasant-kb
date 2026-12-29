from __future__ import annotations

from typing import Any

from pheasant.assistant import wiki_writer
from pheasant.drafts import document as doc
from pheasant.persistence import wiki_tables as tables
from pheasant.services import ServiceContext, draft_checks, draft_evidence, draft_writing
from pheasant.services import draft_store as drafts
from pheasant.services import wiki_store as store
from pheasant.services.draft_recheck import _now_at
from pheasant.services.wiki_identity import OWNER
from pheasant.services.wiki_plan import Subject, open_documents
from pheasant.services.wiki_settings import current
from pheasant.telemetry import run_scope

STRICT = "strict"
PASSAGES = 12
LEAST_SENTENCES = 2
THIN = "The documents say too little about it for a page."
FELL = "Less than half of the section is still supported."
DISAGREE = "Its sources disagree."
EDITED = "A person wrote part of this section."
STEWARD = "Every rewrite waits for a steward here."


def _open(context: ServiceContext, passages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not passages:
        return []
    rows = context.state.rows(
        "SELECT a.source_id, a.relative_path FROM artifacts a JOIN unnest(?::text[], ?::text[]) "
        "AS p(source, path) ON a.source_id=p.source AND a.relative_path=p.path "
        f"WHERE {open_documents(context)}",
        ([p["source"] for p in passages], [p["path"] for p in passages]),
    )
    readable = {(str(row["source_id"]), str(row["relative_path"])) for row in rows}
    return [p for p in passages if (p["source"], p["path"]) in readable]


def _gather(context: ServiceContext, queries: list[str], limit: int) -> list[dict[str, Any]]:
    found = draft_evidence.gather_many(
        context,
        queries,
        knowledge_base=context.knowledge_base(),
        principal=None,
        limit=limit,
    )
    seen: set[str] = set()
    picked = []
    for passages, _withheld in found:
        for passage in passages:
            if passage["hash"] not in seen:
                seen.add(passage["hash"])
                picked.append(passage)
    return _open(context, picked)


def _extractive(title: str, passages: list[dict[str, Any]]) -> str:
    from pheasant.assistant import draft_writer

    section = {"title": title, "query": title, "shape": "list"}
    return f"## What it is\n{draft_writer.extractive_markdown(section, passages)}"


def _settle(document: dict[str, Any], llm: Any, only: set[str] | None = None) -> int:
    seen = draft_checks.fingerprints(document)
    draft_checks.record(document, draft_checks.judge(document, llm, only=only), seen)
    dropped = 0
    for section, unit in list(doc.sentences(document)):
        if (only is None or unit["id"] in only) and not unit.get("edited"):
            if doc.state_of(unit) != "backed":
                doc.drop_sentence(section, unit["id"])
                dropped += 1
    document["sections"] = [s for s in document["sections"] if any(True for _ in doc.units(s))]
    return dropped


def _trim(document: dict[str, Any]) -> None:
    cited = {n for _section, unit in doc.sentences(document) for n in unit["citations"]}
    document["sources"] = [s for s in document["sources"] if s["index"] in cited]
    for section in document["sections"]:
        section["passages"] = sorted({n for unit in doc.units(section) for n in unit["citations"]})


def write(context: ServiceContext, subject: Subject, llm: Any, notes: str = "") -> str:
    title = subject.title
    passages = _gather(
        context, [title, f"What is {title}?", f"{title} rules, dates and numbers"], 6
    )[:PASSAGES]
    row = {
        **subject.as_dict(),
        "kb_id": context.knowledge_base(),
        "source_id": store.source_of(context),
        "state": tables.SKIPPED,
        "reason": THIN,
        "sources": sorted([list(pair) for pair in {(p["source"], p["path"]) for p in passages}]),
    }
    if not passages:
        with context.state.conn:
            tables.put(context.state.conn, row)
        return tables.SKIPPED
    document = doc.new_document(
        draft_id=drafts.new_id(),
        title=title,
        knowledge_base=drafts.kb_name(context),
        request=title,
        created_at=tables.now(),
    )
    draft_evidence.add_sources(document, passages)
    text = (
        llm.complete(
            wiki_writer.PAGE_SYSTEM,
            wiki_writer.page_prompt(title, notes, document["sources"]),
            max_output_tokens=wiki_writer.PAGE_TOKENS,
        )
        if llm is not None
        else _extractive(title, document["sources"])
    )
    for heading, body in wiki_writer.sections_of(text)[:6]:
        section = doc.section_from(document, {"title": heading, "query": f"{title} {heading}"})
        document["sections"].append(section)
        draft_writing.place(document, section, body, STRICT)
        section["heading"] = heading
    _settle(document, llm)
    _go_on()
    _trim(document)
    if store.count(document) < LEAST_SENTENCES:
        with context.state.conn:
            tables.put(context.state.conn, row)
        return tables.SKIPPED
    document["conflicts"] = draft_checks.conflicts_between(context, document, llm)
    document["status"] = "ready"
    state, why = tables.PUBLISHED, ""
    if document["conflicts"]:
        state, why = tables.HELD, DISAGREE
    elif current(context).publishing == "ask":
        state, why = tables.HELD, STEWARD
    record = store.insert(context, subject.as_dict(), document, state, why)
    store.project(context, record)
    return state


def moved(
    context: ServiceContext, document: dict[str, Any], sources: set[str]
) -> dict[int, dict[str, Any]]:
    open_to = draft_evidence.shared_with_all(context, "org")
    asked = [s for s in document["sources"] if str(s["source"]) in sources]
    readable = {(p["source"], p["path"]) for p in _open(context, asked)}
    found: dict[int, dict[str, Any]] = {}
    for source in asked:
        news = _now_at(
            context,
            source,
            lambda one: open_to(one) and (one["source"], one["path"]) in readable,
        )
        if news is not None:
            found[int(source["index"])] = news
    return found


def mark(document: dict[str, Any], found: dict[int, dict[str, Any]]) -> set[str]:
    by_index = doc.source_by_index(document)
    gone = {index for index, news in found.items() if not news.get("intact")}
    for index, news in found.items():
        if index in by_index:
            by_index[index].update({k: v for k, v in news.items() if k not in {"note", "intact"}})
    touched = set()
    for section, unit in doc.sentences(document):
        hit = sorted(gone & set(unit["citations"]))
        if hit:
            unit["stale"], unit["stale_note"] = True, found[hit[0]]["note"]
            touched.add(section["id"])
    return touched


def _waiting(document: dict[str, Any], sources: set[str]) -> set[str]:
    named = {int(s["index"]) for s in document["sources"] if str(s["source"]) in sources}
    return {
        section["id"]
        for section, unit in doc.sentences(document)
        if unit.get("stale") and not unit.get("edited") and named & set(unit["citations"])
    }


def _superseded(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    kept = {unit["text"] for _section, unit in doc.sentences(after)}
    return [u["text"] for _s, u in doc.sentences(before) if u["text"] not in kept][:20]


def rewrite(
    context: ServiceContext, document: dict[str, Any], touched: set[str], llm: Any
) -> tuple[dict[str, Any], str]:
    fresh = drafts.unpack(drafts.pack(document))
    why = ""
    for section in list(fresh["sections"]):
        if section["id"] not in touched:
            continue
        units = list(doc.units(section))
        if any(unit.get("edited") for unit in units):
            why = why or EDITED
        before = len(units)
        own = [
            source
            for source in fresh["sources"]
            if source["index"] in section["passages"]
            and source.get("status") != "gone"
            and source.get("availability") != "withheld"
        ]
        numbers = draft_evidence.add_sources(fresh, _gather(context, [section["query"]], 6))
        by_index = doc.source_by_index(fresh)
        passages = list({s["index"]: s for s in [*own, *(by_index[n] for n in numbers)]}.values())
        if passages:
            text = (
                llm.complete(
                    wiki_writer.SECTION_SYSTEM,
                    wiki_writer.section_prompt(
                        fresh["title"], section["heading"], doc.markdown_of(section), passages
                    ),
                    max_output_tokens=wiki_writer.SECTION_TOKENS,
                )
                if llm is not None
                else _extractive(section["heading"], passages).split("\n", 1)[1]
            )
            heading = section["heading"]
            for unit in units:
                unit.pop("check", None)
            draft_writing.place(fresh, section, text, STRICT)
            section["heading"] = heading
        ids = {unit["id"] for unit in doc.units(section)}
        for unit in doc.units(section):
            unit.pop("stale_note", None)
            if not unit.get("edited"):
                unit.pop("stale", None)
        _settle(fresh, llm, only=ids)
        _go_on()
        left = sum(1 for _ in doc.units(section))
        if left * 2 < before:
            why = why or FELL
    for source in fresh["sources"]:
        if source.get("status") == "changed" and source.get("availability") != "withheld":
            source["status"] = "current"
    _trim(fresh)
    if store.count(fresh) and not why:
        fresh["conflicts"] = draft_checks.conflicts_between(context, fresh, llm)
        why = DISAGREE if fresh["conflicts"] else ""
    return fresh, why


def _go_on() -> None:
    scope = run_scope.current()
    if scope is not None:
        scope.check()


def compare(
    context: ServiceContext, page: dict[str, Any], sources: set[str]
) -> tuple[dict[str, Any], set[str], dict[int, dict[str, Any]], dict[str, Any]]:
    _row, record = store.load(context, page["slug"])
    payload = record["payload"]
    base = store.shown(payload) or payload["draft"]
    found = moved(context, base, sources)
    probe = drafts.unpack(drafts.pack(base))
    touched = mark(probe, found) | _waiting(probe, sources)
    if not found:
        if page["state"] == tables.RETIRED:
            store.change(context, page["slug"], lambda _document, _payload: None)
        return record, touched, found, probe

    def stamp(_document: dict[str, Any], held: dict[str, Any]) -> None:
        public = store.shown(held)
        if public is not None:
            mark(public, found)
            doc.refresh(public)
            if held["wiki"].get("published"):
                held["wiki"]["published"] = drafts.pack(public)
        if held["wiki"].get("published") or public is None:
            mark(held["draft"], found)

    record, _ = store.change(context, page["slug"], stamp)
    if touched:
        store.project(context, record)
    return record, touched, found, probe


def recheck(context: ServiceContext, page: dict[str, Any], sources: set[str], llm: Any) -> str:
    record, touched, found, probe = compare(context, page, sources)
    if not touched:
        return "unchanged"
    cited = [
        source
        for source in probe["sources"]
        if any(source["index"] in s["passages"] for s in probe["sections"])
    ]
    if all(source.get("status") == "gone" for source in cited):
        tables.set_state(
            context.state,
            context.knowledge_base(),
            page["slug"],
            tables.RETIRED,
            "Nothing in the knowledge base backs it any more.",
        )
        return tables.RETIRED
    before = store.shown(record["payload"]) or record["payload"]["draft"]
    fresh, why = rewrite(context, before, touched, llm)
    if not why and current(context).publishing == "ask":
        why = STEWARD
    if store.count(fresh) < LEAST_SENTENCES:
        why = why or FELL
    superseded = _superseded(before, fresh)
    names = sorted({f"{s['source']}/{s['path']}" for s in cited if s["index"] in found})[:20]

    def land(_document: dict[str, Any], held: dict[str, Any]) -> None:
        public = store.shown(held)
        fresh["revision"] = held["draft"]["revision"]
        held["draft"] = fresh
        wiki = held["wiki"]
        if why:
            wiki.update(state=tables.HELD, reason=why)
            wiki["published"] = drafts.pack(public) if public is not None else None
            store.note(held, "held", OWNER, why=why, sources=names)
        else:
            wiki.update(state=tables.PUBLISHED, reason="", published=None)
            store.note(
                held,
                "rewritten",
                OWNER,
                sections=len(touched),
                sources=names,
                superseded=superseded,
            )

    record, _ = store.change(
        context,
        page["slug"],
        land,
        undo=None if why else "Before the last rewrite",
        announce="held" if why else "rewritten",
    )
    if not why:
        store.project(context, record)
    return tables.HELD if why else "rewritten"
