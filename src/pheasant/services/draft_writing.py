from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant import claim_check, draft_writer
from pheasant.drafts import document as doc
from pheasant.drafts import forms
from pheasant.services import ServiceContext, draft_checks
from pheasant.services import draft_store as store
from pheasant.services.draft_store import Caller
from pheasant.services.errors import InvalidRequest

logger = logging.getLogger(__name__)

STALLED = timedelta(minutes=12)
DEADLINE_SECONDS = 180.0
KEPT_REMOVALS = 30


def writing_now(document: dict[str, Any]) -> bool:
    started = (document.get("writing") or {}).get("started_at")
    if not started:
        return False
    return datetime.now(UTC) - datetime.fromisoformat(str(started)) < STALLED


def level_of(document: dict[str, Any]) -> str:
    entry = (document.get("brief") or {}).get("latitude") or {}
    return str(entry.get("value") or forms.default_level())


def begin(
    context: ServiceContext,
    draft_id: str,
    caller: Caller,
    *,
    sections: list[str] | None = None,
    additions_only: bool = False,
    expected: int | None = None,
    wait: bool = False,
) -> dict[str, Any]:
    def mark(document: dict[str, Any], _payload: dict[str, Any]) -> list[str]:
        if writing_now(document):
            raise InvalidRequest("this draft is being written now; wait for it to finish")
        chosen = _chosen(document, sections)
        document["status"] = "writing"
        document["questions"] = []
        document.pop("problem", None)
        document["writing"] = {"started_at": store.now(), "sections": chosen, "done": 0}
        return chosen

    label = "Write the draft" if not sections else "Write a section"
    _record, chosen = store.change(
        context, draft_id, caller.principal, mark, expected=expected, undo=label
    )
    job = None
    if caller.jobs is not None:
        title = store.document_of(_record)["title"]
        job = caller.jobs.create("draft", f"Writing: {title[:60]}", ["draft"])

    def run() -> None:
        from pheasant.request_budget import activate

        with activate(None):
            _write(context, draft_id, caller, chosen, additions_only, job)

    if wait:
        run()
    else:
        from pheasant.security.authorization import background_target
        from pheasant.telemetry.job_rows import job_child, observed_job

        child = job_child("draft:write", job_id=job.id if job else None)
        target = observed_job(run, child, jobs=caller.jobs, job_id=job.id) if job else run
        threading.Thread(
            target=background_target(target), name=f"pheasant-draft-{draft_id[:8]}", daemon=True
        ).start()
    return {"job_id": job.id if job else None}


def _chosen(document: dict[str, Any], sections: list[str] | None) -> list[str]:
    if sections:
        found = [(name, doc.find_section(document, name)) for name in sections]
        missing = [name for name, section in found if section is None]
        if missing:
            raise InvalidRequest(f"this draft has no section {', '.join(map(str, missing))}")
        return [section["id"] for _name, section in found if section]
    empty = [s["id"] for s in document["sections"] if not any(True for _ in doc.units(s))]
    chosen = empty or [s["id"] for s in document["sections"]]
    if not chosen:
        raise InvalidRequest("this draft has no outline yet; add a section first")
    return chosen


def _write(
    context: ServiceContext,
    draft_id: str,
    caller: Caller,
    chosen: list[str],
    additions_only: bool,
    job: Any,
) -> None:
    from pheasant.assistant.longform import write_sections

    try:
        document = store.document_of(store.load(context, draft_id, caller.principal))
        llm = draft_checks.writer_model(context, caller.credential)
        level = level_of(document)
        planned = [doc.find_section(document, section_id) for section_id in chosen]
        planned = [section for section in planned if section is not None]

        def write(section: dict[str, Any], own: list[dict[str, Any]]) -> str:
            closed = level == "strict" or (section.get("critical") and level == "minimal")
            if not own and (closed or llm is None):
                return missing(section)
            if llm is None:
                return ""
            shown = "\n\n".join(
                f"[{s['index']}] {s['path']}"
                + (f" › {s['section']}" if s.get("section") else "")
                + f"\n{s['text']}"
                for s in own
            )
            return llm.complete(
                draft_writer.section_system(section, level),
                f"{draft_writer.section_question(document, section)}\n\n"
                f"Passages:\n{shown or 'None. The knowledge base holds nothing on this.'}",
                max_output_tokens=draft_writer.SECTION_TOKENS,
            )

        used: set[str] = set()

        def landed(place: int, text: str, reason: str | None) -> None:
            section = planned[place]
            if not text:
                by_index = doc.source_by_index(document)
                own = [by_index[n] for n in section["passages"] if n in by_index]
                text = draft_writer.extractive_markdown(section, own, used)
            _land(context, draft_id, caller, section["id"], text, level, additions_only)
            if job is not None:
                caller.jobs.progress(
                    job.id,
                    phase="writing",
                    current=place + 1,
                    total=len(planned),
                    detail=f"{section['title']}{f' ({reason})' if reason and llm else ''}",
                )

        write_sections(
            outline={"sections": [{**s, "heading": s["title"]} for s in planned]},
            citations=document["sources"],
            write=write,
            fallback=lambda own: "",
            concurrency=4,
            deadline_seconds=DEADLINE_SECONDS,
            on_section=landed,
        )
        record = finish(context, draft_id, caller, llm)
    except Exception as exc:
        logger.warning("draft %s was not finished", draft_id, exc_info=True)
        _stopped(context, draft_id, caller, exc)
        if job is not None:
            caller.jobs.finish(job.id, "failed", error=str(exc)[:300])
        return
    if job is not None:
        done = store.document_of(record)
        caller.jobs.finish(job.id, result={"draft_id": draft_id, "support": done.get("support")})


def missing(section: dict[str, Any]) -> str:
    return f"GAP: The sources don't cover {section['title'][:1].lower()}{section['title'][1:]}."


def _stopped(context: ServiceContext, draft_id: str, caller: Caller, exc: Exception) -> None:
    def note(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        document.pop("writing", None)
        document["status"] = "ready" if any(True for _ in doc.sentences(document)) else "shaping"
        document["problem"] = f"Writing stopped: {str(exc)[:200]}"

    try:
        store.change(context, draft_id, caller.principal, note)
    except Exception:
        logger.warning("could not note why draft %s stopped", draft_id, exc_info=True)


def held_text(document: dict[str, Any]) -> str:
    parts = [str(document.get("request") or ""), document["title"]]
    parts += [str(e.get("value")) for e in document["brief"].values() if isinstance(e, dict)]
    parts += [str(source.get("text") or "") for source in document["sources"]]
    return "\n".join(parts)


def refuse_additions(
    document: dict[str, Any], section: dict[str, Any], blocks: list[dict[str, Any]], level: str
) -> list[dict[str, Any]]:
    held = held_text(document)
    refused: list[dict[str, Any]] = []
    draft = {"blocks": blocks}
    for unit in list(doc.units(draft)):
        if unit["origin"] != "added":
            continue
        if level == "strict":
            reason = "Strict adds nothing the sources don't say"
        elif level == "minimal" and section.get("critical"):
            reason = "Minimal adds nothing to a decision or a step"
        else:
            reason = draft_writer.invented(unit["text"], held) or ""
        if reason:
            doc.drop_sentence(draft, unit["id"])
            refused.append({"section": section["id"], "text": unit["text"], "reason": reason})
    blocks[:] = draft["blocks"]
    return refused


def note_removed(document: dict[str, Any], removed: list[dict[str, Any]]) -> None:
    document["removed"] = [*(document.get("removed") or []), *removed][-KEPT_REMOVALS:]


def place(
    document: dict[str, Any],
    section: dict[str, Any],
    markdown: str,
    level: str,
    *,
    written_by: str = "pheasant",
    additions_only: bool = False,
) -> list[dict[str, Any]]:
    heading, blocks, gaps = doc.blocks_from_markdown(document, markdown, written_by=written_by)
    refused = [] if written_by == "person" else refuse_additions(document, section, blocks, level)
    if additions_only:
        before = {unit["text"] for unit in doc.units(section)}
        for block in blocks:
            block["sentences"] = [
                unit
                for unit in block["sentences"]
                if unit["origin"] == "added" and unit["text"] not in before
            ]
        blocks = section["blocks"] + [block for block in blocks if block["sentences"]]
    else:
        doc.carry_over(section, blocks)
        if written_by != "person":
            texts = {unit["text"] for block in blocks for unit in block["sentences"]}
            for block in section["blocks"]:
                own = [u for u in block["sentences"] if u.get("edited") and u["text"] not in texts]
                if own:
                    blocks.append({**block, "sentences": own})
    section["blocks"] = blocks
    if heading and section.get("titled_by") != "person" and not additions_only:
        section["heading"] = heading
    if not additions_only:
        section["gap"] = " ".join(gaps) or None
    if not blocks and not section.get("gap"):
        section["gap"] = missing(section).removeprefix("GAP: ")
    section["status"] = "written"
    note_removed(document, refused)
    return refused


def _land(
    context: ServiceContext,
    draft_id: str,
    caller: Caller,
    section_id: str,
    markdown: str,
    level: str,
    additions_only: bool,
) -> None:
    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        section = doc.find_section(document, section_id)
        if section is not None:
            place(document, section, markdown, level, additions_only=additions_only)
        if document.get("writing"):
            document["writing"]["done"] = int(document["writing"].get("done") or 0) + 1

    store.change(context, draft_id, caller.principal, apply)


def finish(
    context: ServiceContext, draft_id: str, caller: Caller, llm: Any, *, only: set | None = None
) -> dict[str, Any]:
    document = store.document_of(store.load(context, draft_id, caller.principal))
    seen = draft_checks.fingerprints(document)
    found = draft_checks.judge(document, llm, only=only)
    opposed = draft_checks.oppositions(document, llm)
    rewritten = _soften(document, opposed, llm)
    between = draft_checks.conflicts_between(context, document, llm)

    def apply(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        draft_checks.record(document, found, seen)
        _settle_added(document, opposed, rewritten, seen)
        level = forms.level(level_of(document)) or {}
        note_removed(document, doc.cap_added(document, float(level.get("cap") or 0)))
        for section in document["sections"]:
            if not section["blocks"] and not section.get("gap"):
                section["gap"] = missing(section).removeprefix("GAP: ")
        document["conflicts"] = between
        document["checked_by"] = claim_check.model_name(llm)
        document["written_for"] = ((document["brief"].get("reader") or {}).get("value")) or None
        document["status"] = "ready"
        document.pop("writing", None)

    return store.change(context, draft_id, caller.principal, apply)[0]


def _soften(document: dict[str, Any], opposed: dict[str, str], llm: Any) -> dict[str, str]:
    if not opposed or llm is None:
        return {}
    sources = document["sources"]
    held = held_text(document)
    drafted: dict[str, str] = {}
    for sentence_id, why in opposed.items():
        found = doc.find_sentence(document, sentence_id)
        if found is None or found[2].get("edited"):
            continue
        text = draft_writer.softened(found[2]["text"], why, sources, llm)
        if text and not draft_writer.invented(text, held):
            drafted[sentence_id] = text
    items = [{"id": key, "text": text} for key, text in drafted.items()]
    again = claim_check.contradictions(items, sources[:16], llm)
    return {key: text for key, text in drafted.items() if key not in again}


def _settle_added(
    document: dict[str, Any],
    opposed: dict[str, str],
    rewritten: dict[str, str],
    seen: dict[str, str],
) -> None:
    removed = []
    for section, unit in list(doc.sentences(document)):
        if unit["origin"] != "added" or seen.get(unit["id"]) != draft_checks.fingerprint(unit):
            continue
        why = opposed.get(unit["id"])
        if why is None:
            unit["uncontested"] = True
        elif unit["id"] in rewritten and "cells" not in unit:
            unit["text"] = rewritten[unit["id"]]
            unit["uncontested"] = True
        else:
            doc.drop_sentence(section, unit["id"])
            removed.append(
                {
                    "section": section["id"],
                    "text": unit["text"],
                    "reason": "It contradicts a passage in your sources",
                }
            )
    note_removed(document, removed)
