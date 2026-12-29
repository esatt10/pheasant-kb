from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from pheasant.drafts import document as doc
from pheasant.persistence import change_events, reliance
from pheasant.persistence import wiki_tables as tables
from pheasant.services import ServiceContext, draft_store
from pheasant.services.artifact_scope import source_of
from pheasant.services.errors import DraftChanged, InvalidRequest, WikiPageNotFound
from pheasant.services.wiki_identity import OWNER, require_writer

KIND = "wiki"
FOLDER = "wiki"
KEPT_LOG = 60


def folder_of(slug: str) -> str:
    return f"{FOLDER}/{slug}"


def slug_for(context: ServiceContext, title: str) -> str:
    from pheasant.services.artifact_render import slug

    return (slug(title)[:60] or "page").strip("-") or "page"


def record_of(context: ServiceContext, artifact_id: str | None) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT id, owner, kind, title, payload_json, created_at, updated_at, archived_at "
        "FROM saved_artifacts WHERE id=? AND kb_id=? AND kind=?",
        (str(artifact_id or ""), context.knowledge_base(), KIND),
    )
    if not rows:
        return None
    held = dict(rows[0])
    return {**held, "payload": json.loads(held.pop("payload_json"))}


def load(context: ServiceContext, slug: str) -> tuple[dict[str, Any], dict[str, Any]]:
    row = tables.page(context.state, context.knowledge_base(), str(slug or "").strip().lower())
    record = record_of(context, row["artifact_id"]) if row else None
    if row is None or record is None:
        raise WikiPageNotFound(slug)
    return row, record


def shown(payload: dict[str, Any]) -> dict[str, Any] | None:
    held = payload["wiki"]
    if held.get("published"):
        return draft_store.unpack(held["published"])
    return payload["draft"] if held["state"] == tables.PUBLISHED else None


def _pages_cited(document: dict[str, Any] | None) -> list[list[str]]:
    if document is None:
        return []
    cited = {n for _section, unit in doc.sentences(document) for n in unit["citations"]}
    found = {
        (str(source["source"]), str(source["path"]))
        for source in document["sources"]
        if source["index"] in cited
    }
    return [list(pair) for pair in sorted(found)]


def _write(
    context: ServiceContext, record: dict[str, Any], payload: dict[str, Any], *, new: bool
) -> dict[str, Any]:
    state, kb_id = context.state, context.knowledge_base()
    held, document = payload["wiki"], payload["draft"]
    doc.refresh(document)
    held["log"] = held["log"][-KEPT_LOG:]
    public = shown(payload)
    payload["citations"] = draft_store.citations_of(public or document)
    payload["summary"] = summary_of(public or document)
    encoded = draft_store._encoded(payload)
    now = tables.now()
    if new:
        state.conn.execute(
            "INSERT INTO saved_artifacts(id, kb_id, owner, kind, title, payload_json, created_at, "
            "updated_at, session_id, channel, publication_state) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                *(record["id"], kb_id, record["owner"], KIND, held["title"], encoded),
                *(now, now, None, KIND, "published" if public else "draft"),
            ),
        )
    else:
        state.conn.execute(
            "UPDATE saved_artifacts SET payload_json=?, title=?, updated_at=?, "
            "publication_state=? WHERE id=? AND kb_id=?",
            (encoded, held["title"], now, "published" if public else "draft", record["id"], kb_id),
        )
    reliance.of_saved(state, kb_id, record["id"], KIND, record["owner"], held["title"], payload)
    both = _pages_cited(public) + _pages_cited(document)
    row = {
        "kb_id": kb_id,
        "source_id": source_of(context),
        "slug": held["slug"],
        "artifact_id": record["id"],
        "subject": held["subject"],
        "title": held["title"],
        "kind": held["kind"],
        "state": held["state"],
        "reason": held.get("reason") or "",
        "sources": [list(pair) for pair in sorted({tuple(pair) for pair in both})],
        "documents": len(_pages_cited(public or document)),
        "revision": int(document["revision"]),
    }
    tables.put(state.conn, row)
    return row


def summary_of(document: dict[str, Any] | None) -> str:
    if document is None:
        return ""
    for _section, unit in doc.sentences(document):
        if not unit.get("stale") and "cells" not in unit:
            return str(unit["text"])[:300]
    return ""


def insert(
    context: ServiceContext, subject: dict[str, Any], document: dict[str, Any], state: str, why: str
) -> dict[str, Any]:
    require_writer(context)
    payload = {
        "scope": "org",
        "folder": folder_of(subject["slug"]),
        "evidence_numbering": "artifact-v1",
        "undo": [],
        "draft": document,
        "wiki": {
            "slug": subject["slug"],
            "subject": subject["subject"],
            "title": subject["title"],
            "kind": subject["kind"],
            "state": state,
            "reason": why,
            "published": None,
            "log": [
                {"at": tables.now(), "did": "written", "by": OWNER, "sentences": count(document)}
            ],
        },
    }
    record = {"id": document["id"], "owner": OWNER}
    with context.state.conn:
        _write(context, record, payload, new=True)
        if state == tables.PUBLISHED:
            _announce(context, record["id"], document, "written")
    return load(context, subject["slug"])[1]


def count(document: dict[str, Any]) -> int:
    return sum(1 for _ in doc.sentences(document))


def _announce(context: ServiceContext, page_id: str, document: dict[str, Any], did: str) -> None:
    change_events.record(
        context.state,
        change_events.WIKI,
        page_id,
        version=str(document["revision"]),
        kb_id=context.knowledge_base(),
        source_id=source_of(context),
        payload={"title": document["title"], "did": did},
    )


def change(
    context: ServiceContext,
    slug: str,
    apply: Callable[[dict[str, Any], dict[str, Any]], Any],
    *,
    expected: int | None = None,
    undo: str | None = None,
    announce: str | None = None,
) -> tuple[dict[str, Any], Any]:
    require_writer(context)
    _row, record = load(context, slug)
    with context.state.conn:
        rows = context.state.conn.execute(
            "SELECT payload_json FROM saved_artifacts WHERE id=? AND kb_id=? FOR UPDATE",
            (record["id"], context.knowledge_base()),
        ).fetchall()
        if not rows:
            raise WikiPageNotFound(slug)
        payload = json.loads(rows[0]["payload_json"])
        document = payload["draft"]
        if expected is not None and int(expected) != int(document["revision"]):
            raise DraftChanged(int(document["revision"]))
        if undo:
            base = shown(payload)
            if base is not None:
                draft_store._remember(payload, base, undo, cited=base["sources"])
        outcome = apply(document, payload)
        document = payload["draft"]
        document["revision"] = int(document["revision"]) + 1
        document["updated_at"] = tables.now()
        _write(context, record, payload, new=False)
        if announce:
            _announce(context, record["id"], document, announce)
    return load(context, slug)[1], outcome


def step_back(document: dict[str, Any], payload: dict[str, Any]) -> str:
    if not payload.get("undo"):
        raise InvalidRequest("this page has no earlier version")
    label = draft_store.step_back(document, payload)
    held = {int(source["index"]) for source in document["sources"]}
    gone = [s for s in document.pop("cited", []) if int(s["index"]) not in held]
    document["sources"] += [{**source, "status": "changed"} for source in gone]
    back = {int(source["index"]) for source in gone}
    for _section, unit in doc.sentences(document):
        if back & set(unit["citations"]):
            unit["stale"] = True
    return label


def note(payload: dict[str, Any], did: str, by: str, **more: Any) -> None:
    payload["wiki"]["log"].append({"at": tables.now(), "did": did, "by": by, **more})


def project(context: ServiceContext, record: dict[str, Any]) -> None:
    from pheasant.security import workers
    from pheasant.services import artifacts

    if shown(record["payload"]) is None:
        return
    record = {**record, "index_status": "pending"}
    record["payload"].setdefault("saved", {})["revision"] = record["payload"]["draft"]["revision"]
    with workers.act_as(workers.SYNCS):
        artifacts._publish(context, record)


def take_down(context: ServiceContext, slugs: list[str]) -> None:
    from pheasant.security import workers
    from pheasant.services import artifacts
    from pheasant.services.artifact_files import INDEX_FILE

    with workers.act_as(workers.SYNCS):
        for slug in slugs:
            artifacts._remove(context, folder_of(slug), [INDEX_FILE], OWNER)


def put_back(context: ServiceContext, slugs: list[str]) -> None:
    from pheasant.persistence import archive
    from pheasant.services.artifact_files import INDEX_FILE

    paths = [f"{folder_of(slug)}/{INDEX_FILE}" for slug in slugs]
    if not paths:
        return
    archive.remove(context.state, source_of(context), paths)
    for slug in slugs:
        project(context, load(context, slug)[1])


def undo_labels(payload: dict[str, Any]) -> list[dict[str, str]]:
    return [{"label": s["label"], "at": s["at"]} for s in reversed(payload.get("undo") or [])]
