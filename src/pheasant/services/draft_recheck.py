from __future__ import annotations

import json
import logging
from typing import Any

from pheasant.assistant.claim_check import best_window
from pheasant.drafts import document as doc
from pheasant.persistence import change_events
from pheasant.registry.kb_names import local_name
from pheasant.services import ServiceContext, draft_checks, kb_scope
from pheasant.services import draft_store as store
from pheasant.services.draft_evidence import PASSAGE_CHARS, shared_with_all

logger = logging.getLogger(__name__)

CONSUMER = "drafts"
CHANGED = "Its source has changed since this was checked."
GONE = "Its source is no longer in the knowledge base."
CLOSED = "Its source is no longer open to everyone who can read this draft."


def register(feed: Any, context: ServiceContext, jobs: Any = None) -> None:
    feed.register(CONSUMER, lambda changes: consume(context, changes, jobs))


def consume(context: ServiceContext, changes: list[Any], jobs: Any = None) -> int:
    sources = {
        str(change.source_id)
        for change in changes
        if change.changed_content
        and change.source_id
        and local_name(str(change.source_id)) != "artifacts"
    }
    if not sources:
        return 0
    rows = context.state.rows(
        "SELECT id, kb_id, payload_json FROM saved_artifacts "
        "WHERE kind=? AND archived_at IS NULL ORDER BY id",
        (store.KIND,),
    )
    touched = 0
    for row in rows:
        document = json.loads(row["payload_json"])["draft"]
        if not sources & {str(source["source"]) for source in document["sources"]}:
            continue
        try:
            with kb_scope.bound_owner(context.state, str(row["kb_id"])):
                touched += bool(recheck(context, str(row["id"]), row, sources, jobs))
        except Exception:
            logger.warning("could not check draft %s again", row["id"], exc_info=True)
    return touched


def _now_at(context: ServiceContext, source: dict[str, Any], open_to: Any) -> dict[str, Any] | None:
    held = context.state.rows(
        "SELECT id, sha256 FROM artifacts WHERE source_id=? AND relative_path=? LIMIT 1",
        (source["source"], source["path"]),
    )
    if not held:
        return {"status": "gone", "note": GONE}
    if not open_to(source):
        return {"status": "changed", "availability": "withheld", "note": CLOSED}
    if held[0]["sha256"] == source.get("document_sha") and source.get("status") == "current":
        return None
    chunks = context.state.rows(
        "SELECT id, text, heading_path, start_line, end_line FROM chunks "
        "WHERE artifact_id=? ORDER BY chunk_index",
        (held[0]["id"],),
    )
    sha = held[0]["sha256"]
    wanted = " ".join(str(source["text"]).split())
    for chunk in chunks:
        if wanted in " ".join(str(chunk["text"]).split()):
            return {
                "status": "current",
                "document_sha": sha,
                "chunk_id": str(chunk["id"]),
                "intact": True,
            }
    if not chunks:
        return {"status": "gone", "note": GONE}
    best = max(chunks, key=lambda chunk: best_window(wanted[:1200], str(chunk["text"]))[0])
    text = str(best["text"]).strip()[:PASSAGE_CHARS]
    return {
        "status": "changed",
        "document_sha": sha,
        "chunk_id": str(best["id"]),
        "section": best["heading_path"] or source.get("section"),
        "text": text,
        "hash": doc.passage_hash(text),
        "note": CHANGED,
    }


def recheck(
    context: ServiceContext, draft_id: str, row: Any, sources: set[str], jobs: Any
) -> dict[str, Any] | None:
    payload = json.loads(row["payload_json"])
    document = payload["draft"]
    open_to = shared_with_all(context, str(payload.get("scope") or "org"))
    found: dict[int, dict[str, Any]] = {}
    for source in document["sources"]:
        if str(source["source"]) in sources:
            news = _now_at(context, source, open_to)
            if news is not None:
                found[int(source["index"])] = news
    if not found:
        return None
    moved = {index for index, news in found.items() if not news.get("intact")}
    citing = {
        unit["id"] for _section, unit in doc.sentences(document) if moved & set(unit["citations"])
    }

    def land(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        by_index = doc.source_by_index(document)
        for index, news in found.items():
            if index in by_index:
                by_index[index].update(
                    {key: value for key, value in news.items() if key not in {"note", "intact"}}
                )
        for _section, unit in doc.sentences(document):
            hit = sorted(moved & set(unit["citations"]))
            if hit:
                unit["stale"] = True
                unit["stale_note"] = found[hit[0]]["note"]

    system = _owner(context, draft_id)
    record = _unattended(context, draft_id, system, land, quiet=not citing)
    if not citing:
        return None
    llm = draft_checks.writer_model(context)
    document = store.document_of(record)
    seen = draft_checks.fingerprints(document)
    judged = draft_checks.judge(document, llm, only=citing)

    def settle(document: dict[str, Any], _payload: dict[str, Any]) -> None:
        draft_checks.record(document, judged, seen)
        for source in document["sources"]:
            if source["index"] in moved and source.get("status") == "changed":
                cited = [
                    unit
                    for _section, unit in doc.sentences(document)
                    if source["index"] in unit["citations"]
                ]
                if source.get("availability") != "withheld" and not any(
                    unit.get("stale") for unit in cited
                ):
                    source["status"] = "current"
        left = []
        for _section, unit in doc.sentences(document):
            if unit["id"] not in citing:
                continue
            if unit.get("stale"):
                left.append(unit["id"])
            else:
                unit.pop("stale_note", None)
        if left:
            change_events.record(
                context.state,
                change_events.DRAFT,
                draft_id,
                version=str(document["revision"]),
                kb_id=context.knowledge_base(),
                payload={"sentences": left, "owner": system},
            )

    record = _unattended(context, draft_id, system, settle, quiet=True)
    document = store.document_of(record)
    stale = sum(
        1
        for _section, unit in doc.sentences(document)
        if unit["id"] in citing and unit.get("stale")
    )
    outcome = {
        "draft_id": draft_id,
        "title": document["title"],
        "checked": len(citing),
        "no_longer_backed": stale,
    }
    if jobs is not None:
        job = jobs.create("draft", f"Checked again: {document['title'][:60]}", ["draft"])
        jobs.progress(
            job.id,
            phase="checking",
            detail=f"{len(citing)} sentences checked after a source changed, "
            f"{stale} no longer backed",
        )
        jobs.finish(job.id, result=outcome)
    return outcome


def _owner(context: ServiceContext, draft_id: str) -> str | None:
    rows = context.state.rows("SELECT owner FROM saved_artifacts WHERE id=?", (draft_id,))
    return str(rows[0]["owner"]) if rows and rows[0]["owner"] else None


def _unattended(
    context: ServiceContext, draft_id: str, owner: str | None, apply: Any, *, quiet: bool
) -> dict[str, Any]:
    return store.change(context, draft_id, owner, apply, quiet=quiet)[0]
