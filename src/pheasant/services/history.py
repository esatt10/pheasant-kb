from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from pheasant.persistence import document_history, time_travel
from pheasant.services import ServiceContext
from pheasant.services.errors import DocumentNotFound, HistoryOff, InvalidRequest

logger = logging.getLogger(__name__)

GRAPH_NOTE = "the knowledge graph has no past versions, so it was left out"
MEANING_NOTE = (
    "text that has since been replaced is found by its words; semantic search reaches only "
    "passages that are still current"
)
MAX_VERSIONS = 200


def settings(context: ServiceContext) -> Any:
    return getattr(context.config.storage, "history", None)


def enabled(context: ServiceContext) -> bool:
    return bool(getattr(settings(context), "enabled", True))


def instant_of(context: ServiceContext, as_of: Any) -> str | None:
    if as_of is not None and not isinstance(as_of, str):
        raise InvalidRequest("as_of must be a date or an ISO 8601 time, as text")
    try:
        instant = time_travel.parse(as_of)
    except time_travel.InvalidInstant as exc:
        raise InvalidRequest(str(exc)) from exc
    if instant is not None and not enabled(context):
        raise HistoryOff()
    return instant


def complete_from(context: ServiceContext) -> str | None:
    started = document_history.started_at(context.state)
    keep_days = getattr(settings(context), "keep_days", None)
    if not keep_days:
        return started
    from pheasant.sync.history_pass import cutoff

    oldest = cutoff(int(keep_days))
    return max(started, oldest) if started else oldest


def describe(context: ServiceContext, instant: str) -> dict[str, Any]:
    since = complete_from(context)
    block: dict[str, Any] = {
        "instant": instant,
        "complete_from": since,
        "complete": bool(since and instant >= since),
        "notes": [GRAPH_NOTE, MEANING_NOTE],
    }
    if not block["complete"]:
        block["notes"].insert(
            0,
            f"past versions are kept from {since}; before that, only documents that have not "
            "changed since are found",
        )
    return block


@contextmanager
def reading(context: ServiceContext, as_of: Any) -> Iterator[str | None]:
    instant = instant_of(context, as_of)
    if instant is None:
        yield None
        return
    with time_travel.bind(instant):
        yield instant


def refuse_with(instant: str | None, **asked: Any) -> None:
    if instant is None:
        return
    for name, value in asked.items():
        if value:
            raise InvalidRequest(
                f"as_of cannot be combined with {name.replace('_', ' ')}: only the present is "
                "held there"
            )


def _artifact_of(item: dict[str, Any]) -> str:
    from pheasant.security.acl import acl_subject

    return acl_subject(
        str(item.get("node_id") or item.get("id") or ""), item.get("type"), item.get("artifact_id")
    )


def annotate(context: ServiceContext, items: list[dict[str, Any]]) -> None:
    if time_travel.bound() is None:
        return
    wanted: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        artifact_id = _artifact_of(item)
        if artifact_id.startswith("file:"):
            wanted.setdefault(artifact_id, []).append(item)
    if not wanted:
        return
    clause, params = context.state.dialect.in_clause("a.id", list(wanted))
    for row in _versions(context, clause, params):
        for item in wanted[str(row["id"])]:
            item["version"] = _version(row)


def cite(context: ServiceContext, citations: list[dict[str, Any]], instant: str) -> None:
    wanted: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for citation in citations:
        if citation.get("origin") == "web" or citation.get("memory"):
            continue
        citation["as_of"] = instant
        key = (str(citation.get("source_id") or ""), str(citation.get("relative_path") or ""))
        if all(key):
            wanted.setdefault(key, []).append(citation)
    if not wanted:
        return
    clause = " OR ".join("(a.source_id=? AND a.relative_path=?)" for _ in wanted)
    params = [value for key in wanted for value in key]
    for row in _versions(context, f"({clause})", params):
        for citation in wanted.get((str(row["source_id"]), str(row["relative_path"])), []):
            citation["version"] = _version(row)


def _version(row: Any) -> dict[str, Any]:
    return {
        "from": row["since"],
        "current": not row["changed"],
        "removed_since": bool(row["removed"]),
    }


def _versions(context: ServiceContext, clause: str, params: Any) -> list[Any]:
    return context.state.rows(
        "SELECT a.id, a.source_id, a.relative_path, "
        "coalesce(a.version_from, a.last_indexed_at) AS since, "
        "n.id IS NULL AS removed, n.sha256 IS DISTINCT FROM a.sha256 AS changed "
        f"FROM artifacts a LEFT JOIN public.artifacts n ON n.id = a.id WHERE {clause}",
        tuple(params),
    )


@dataclass
class Moment:
    instant: str | None
    token: Any = None

    def close(self) -> None:
        if self.token is not None:
            self.token.__exit__(None, None, None)
            self.token = None


def open_answer(context: ServiceContext, request: Any) -> tuple[Any, Moment]:
    from pheasant.assistant.keywords import take_as_of

    question, named = take_as_of(request.question or "")
    if named is not None:
        request = replace(request, question=question, as_of=named)
    instant = instant_of(context, request.as_of)
    if instant is None:
        return request, Moment(None)
    refuse_with(
        instant,
        attachments=request.attachments,
        a_composition=_composed(context, request.knowledge_base, request.knowledge_bases),
    )
    held = time_travel.bind(instant)
    held.__enter__()
    return replace(request, as_of=instant), Moment(instant, held)


def _composed(context: ServiceContext, kb: str | None, kbs: list[str] | None) -> bool:
    from pheasant.services import fluid_cut

    return fluid_cut.involves_virtual(context, kb, kbs)


@dataclass(frozen=True)
class VersionsRequest:
    path: str
    knowledge_base: str | None = None
    source_name: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


def document_versions(context: ServiceContext, request: VersionsRequest) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views

    kb_id, cut = fluid_cut_views.scope_of(context, request.knowledge_base)
    if cut is not None:
        raise InvalidRequest("a composition has no versions of its own; ask its knowledge base")
    row, present = _locate(context, request)
    fluid_cut_views.require_source(context, kb_id, cut, str(row["source_id"]))
    artifact_id = str(row["id"])
    versions: list[dict[str, Any]] = []
    if present:
        held = context.state.rows(
            "SELECT sha256, size_bytes, coalesce(version_from, last_indexed_at) AS since "
            "FROM artifacts WHERE id=?",
            (artifact_id,),
        )
        versions.append(
            {
                "as_of": None,
                "from": held[0]["since"],
                "to": None,
                "current": True,
                "sha256": held[0]["sha256"],
                "size_bytes": held[0]["size_bytes"],
                "ended_because": None,
                "origin": "indexed",
            }
        )
    past = document_history.versions_of(context.state, artifact_id)
    for version in past[:MAX_VERSIONS]:
        snapshot = version["reason"] == document_history.EXA_SNAPSHOT
        versions.append(
            {
                "as_of": version["valid_from"],
                "from": version["valid_from"],
                "to": version["valid_to"],
                "current": False,
                "sha256": version["sha256"],
                "size_bytes": version["size_bytes"],
                "ended_because": None if snapshot else version["reason"],
                "origin": "exa_snapshot" if snapshot else "indexed",
            }
        )
    return {
        "knowledge_base": kb_id,
        "document": {
            "id": artifact_id,
            "source": row["source_id"],
            "path": row["relative_path"],
            "url": row["path"] if str(row["path"] or "").startswith("http") else None,
            "indexed_now": present,
            "past_pages": present and _fillable(context, row),
        },
        "versions": versions,
        "total": len(past) + int(present),
        "history": {
            "enabled": enabled(context),
            "complete_from": complete_from(context) if enabled(context) else None,
            "keep_days": getattr(settings(context), "keep_days", None),
        },
    }


def _fillable(context: ServiceContext, row: Any) -> bool:
    from pheasant.services import web_history

    if not str(row["path"] or "").startswith("http"):
        return False
    connector = web_history.connector_of(context, str(row["source_id"]))
    return web_history.fillable(connector, row["path"], row["relative_path"])


def _locate(context: ServiceContext, request: VersionsRequest) -> tuple[Any, bool]:
    from pheasant.services.source_browser import _resolve

    try:
        return _resolve(context, request.path, request.source_name, request), True
    except DocumentNotFound:
        ended = _last_seen(context, request)
        if ended is None:
            raise
        with time_travel.bind(ended):
            return _resolve(context, request.path, request.source_name, request), False


def _last_seen(context: ServiceContext, request: VersionsRequest) -> str | None:
    from pheasant.services.inventory_detail import _clean_path

    wanted = _clean_path(request.path)
    if request.source_name is None and "/" in wanted:
        head, _, rest = wanted.partition("/")
        wheres = [("relative_path=?", (wanted,)), ("source_id=? AND relative_path=?", (head, rest))]
    elif request.source_name:
        wheres = [("source_id=? AND relative_path=?", (request.source_name, wanted))]
    else:
        wheres = [("relative_path=?", (wanted,))]
    for where, params in wheres:
        rows = context.state.rows(
            f"SELECT valid_from FROM document_versions WHERE {where} "
            "ORDER BY valid_to DESC LIMIT 1",
            params,
        )
        if rows:
            return str(rows[0]["valid_from"])
    return None
