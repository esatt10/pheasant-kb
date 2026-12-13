"""Serve a repeated question again when its evidence has not changed.

An answer costs its model calls every time it is asked, and the same question
asked again over the same documents gets the same answer. With
``assistant.reuse.mode: auto`` (off by default, ``region_settings`` section
``answer_reuse`` to change it at runtime) an answer is kept, and a repeat is
served from it when **all** of these hold:

* the same words (case and spacing aside), asked by the same person, in the
  same knowledge base and scope, with the same depth, visual, intent and model;
* the question's own search, run now **as the person asking**, returns the
  same documents with the same contents and chunks (the watched-question
  fingerprint, ``services/watch_recheck.py``: one function for both);
* every passage the kept answer cited is still in the index;
* it is younger than ``ttl_seconds``, and no sync has changed a source it read
  since (a change-feed consumer deletes those; :func:`register`).

Never reused: a follow-up with ``history``, attachments, live sources, web
research, explain mode, a question carrying an ``@`` keyword, a composed
artifact, an inventory answer, and an answer that degraded. ``reuse: off`` on
a request and ``@fresh`` at the start of a question always ask anew. The
search still runs on a hit, which is what makes the match safe to serve.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from pheasant.config.assistant_answers import REUSE_MODES, AssistantReuseSettings
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest, NotPermitted

logger = logging.getLogger(__name__)

SECTION = "answer_reuse"
CHANGEABLE = ("mode", "ttl_seconds")
CONSUMER = "answer_reuse"
FRESH = re.compile(r"^\s*@fresh\b\s*", re.IGNORECASE)
#: Keys of an answer that describe this request rather than the answer.
_VOLATILE = (
    "artifact",
    "watch",
    "receipt",
    "reuse",
    "admission_ms",
    "runtime_timings",
    "server_processing_ms",
    "query_embedding",
    "model_routing",
)


# --------------------------------------------------------------- settings


def _defaults(context: ServiceContext) -> AssistantReuseSettings:
    configured = getattr(getattr(context.config, "assistant", None), "reuse", None)
    return (
        configured if isinstance(configured, AssistantReuseSettings) else AssistantReuseSettings()
    )


def _overlay(context: ServiceContext) -> tuple[dict[str, Any], dict[str, Any]]:
    state = getattr(context, "state", None)
    if state is None:
        return {}, {}
    rows = state.rows(
        "SELECT data_json, updated_at, updated_by FROM region_settings WHERE kb_id=? AND section=?",
        (context.config.knowledge_base_id, SECTION),
    )
    if not rows:
        return {}, {}
    row = dict(rows[0])
    try:
        data = json.loads(row.get("data_json") or "{}")
    except ValueError:
        data = {}
    return (
        {k: v for k, v in data.items() if k in CHANGEABLE},
        {"updated_at": row.get("updated_at"), "updated_by": row.get("updated_by")},
    )


def current(context: ServiceContext) -> AssistantReuseSettings:
    overlay, _meta = _overlay(context)
    try:
        return replace(_defaults(context), **overlay)
    except (TypeError, ValueError):  # a row written by a newer build
        logger.warning("ignoring an unreadable answer_reuse setting: %r", overlay)
        return _defaults(context)


def _stored(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    rows = context.state.rows(
        "SELECT COUNT(*) AS n, COALESCE(SUM(hits), 0) AS hits FROM answer_reuse WHERE kb_id = ?",
        (kb_id,),
    )
    row = dict(rows[0]) if rows else {}
    return {"answers": int(row.get("n") or 0), "hits": int(row.get("hits") or 0)}


def describe(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    """What reuse does now, where each value came from, and what is kept."""

    require_permission("knowledge.use")
    settings = current(context)
    overlay, meta = _overlay(context)
    return {
        "mode": settings.mode,
        "ttl_seconds": settings.ttl_seconds,
        "modes": list(REUSE_MODES),
        "changed": sorted(overlay),
        **meta,
        "stored": _stored(context, context.knowledge_base(knowledge_base)),
    }


def update(
    context: ServiceContext,
    changes: dict[str, Any],
    actor: str | None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    """Change answer reuse for every replica; what is now in force."""

    require_permission("settings.manage")
    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest("name an answer reuse setting to change: " + ", ".join(CHANGEABLE))
    unknown = sorted(set(changes) - set(CHANGEABLE))
    if unknown:
        raise InvalidRequest(
            f"unknown answer reuse setting(s): {', '.join(unknown)}; known: {', '.join(CHANGEABLE)}"
        )
    overlay, _meta = _overlay(context)
    defaults = _defaults(context)
    for name, value in changes.items():
        if name == "ttl_seconds":
            try:
                value = int(value)
            except (TypeError, ValueError) as exc:
                raise InvalidRequest("ttl_seconds must be a whole number of seconds") from exc
        overlay[name] = value
    try:
        replace(defaults, **overlay)
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    overlay = {k: v for k, v in overlay.items() if v != getattr(defaults, k)}
    now = datetime.now(UTC).isoformat(timespec="seconds")
    context.state.execute(
        "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
        "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
        "data_json=excluded.data_json, updated_at=excluded.updated_at, "
        "updated_by=excluded.updated_by",
        (context.config.knowledge_base_id, SECTION, json.dumps(overlay), now, actor),
    )
    return describe(context, knowledge_base)


def clear(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    """Forget every kept answer of one knowledge base (an operator admin's)."""

    require_permission("settings.manage")
    from pheasant.services.usage import is_operator

    if not is_operator(context.config):
        raise NotPermitted("clearing kept answers is an operator admin's")
    kb_id = context.knowledge_base(knowledge_base)
    before = _stored(context, kb_id)["answers"]
    context.state.execute("DELETE FROM answer_reuse WHERE kb_id = ?", (kb_id,))
    return {"knowledge_base": kb_id, "cleared": before}


# --------------------------------------------------------------- lookup


@dataclass
class Probe:
    """What reuse found for one question, and what it needs to keep the answer."""

    asked: str
    hit: dict[str, Any] | None = None
    key: str | None = None
    fingerprint: str | None = None
    sources: tuple[str, ...] = ()
    why: str | None = None
    fresh: bool = False


def _skip(context: ServiceContext, request: Any, live: Any, asked: str) -> str | None:
    if current(context).mode != "auto":
        return "answer reuse is off"
    if getattr(request, "reuse", None) == "off":
        return "this question asked for a fresh answer"
    if request.history or request.attachments:
        return "a follow-up or an attachment is answered fresh"
    if live is not None or request.live == "only":
        return "live sources are answered fresh"
    if "@" in asked:
        return "a question with an @ keyword is answered fresh"
    options = request.options or {}
    if options.get("explain") or options.get("as_of"):
        return "explain mode and as_of are answered fresh"
    if (request.intent or "") == "compose":
        return "a composed artifact is written fresh"
    from pheasant.services import web_research

    if web_research.mode_for(context, request)[0] != "off":
        return "web research is on, so the answer is written fresh"
    return None


def _key(request: Any, kb_id: str, asked: str, scope: tuple, model: Any) -> str:
    words = " ".join(asked.lower().split())
    parts = {
        "q": words,
        "kb": kb_id,
        "who": request.principal,
        "groups": sorted(request.principal_groups or []),
        "scope": scope,
        "path": request.path_prefix,
        "exclude": sorted(request.exclude_documents or []),
        "open": [request.current_document, request.current_directory],
        "shape": [request.mode, request.max_results, request.depth, request.visual, request.intent],
        "workflow": request.workflow,
        "model": [model, request.decision_model],
        "types": [request.source_types, request.exclude_source_types],
        "memory": repr(request.artifact_policy or request.memory),
        "artifacts": request.artifacts,
        "options": request.options or {},
    }
    canonical = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _scope(request: Any, scope: tuple) -> dict[str, Any]:
    source_name, source_names, exclude_sources = scope
    criteria: dict[str, Any] = {
        "principal_groups": request.principal_groups or None,
        "path_prefix": request.path_prefix,
        "exclude_documents": request.exclude_documents or None,
        "exclude_sources": exclude_sources or None,
        "live": "exclude",
    }
    if source_name and not source_names:
        criteria["source_name"] = source_name
    return {k: v for k, v in criteria.items() if v is not None}


def _still_indexed(context: ServiceContext, payload: dict[str, Any]) -> bool:
    chunks = sorted(
        {str(c["chunk_id"]) for c in payload.get("citations") or [] if c.get("chunk_id")}
    )
    if not chunks:
        return True
    marks = ",".join("?" for _ in chunks)
    rows = context.state.rows(
        f"SELECT COUNT(*) AS n FROM chunks WHERE id IN ({marks})", tuple(chunks)
    )
    return bool(rows) and int(dict(rows[0]).get("n") or 0) == len(chunks)


def lookup(
    context: ServiceContext,
    request: Any,
    kb_id: str,
    asked: str,
    scope: tuple,
    live: Any,
    model: Any,
) -> Probe:
    """A kept answer for this question if its evidence is unchanged, else what to keep."""

    fresh = bool(FRESH.match(asked))
    if fresh:
        return Probe(asked=FRESH.sub("", asked, count=1), why="@fresh asks anew", fresh=True)
    why = _skip(context, request, live, asked)
    if why is not None or not asked.strip():
        return Probe(asked=asked, why=why)
    from pheasant.services import watch_recheck

    key = _key(request, kb_id, asked, scope, model)
    try:
        entries = watch_recheck.evidence(
            context,
            asked,
            request.principal,
            list(scope[1] or []),
            scope=_scope(request, scope),
        )
    except Exception:  # a search that fails here fails again in the answer
        logger.debug("reuse fingerprint search failed", exc_info=True)
        return Probe(asked=asked, why="the evidence could not be checked")
    found = watch_recheck.fingerprint(entries)
    sources = tuple(sorted({str(e["source"]) for e in entries if e.get("source")}))
    probe = Probe(asked=asked, key=key, fingerprint=found, sources=sources)
    rows = context.state.rows(
        "SELECT fingerprint, answer_id, payload_json, created_at FROM answer_reuse "
        "WHERE kb_id = ? AND reuse_key = ?",
        (kb_id, key),
    )
    if not rows:
        probe.why = "not asked before"
        return probe
    row = dict(rows[0])
    age = _age(row.get("created_at"))
    if age is None or age > current(context).ttl_seconds:
        probe.why = "the kept answer is too old"
        return probe
    if row.get("fingerprint") != found:
        probe.why = "the evidence has changed"
        return probe
    try:
        payload = json.loads(row.get("payload_json") or "{}")
    except ValueError:
        probe.why = "the kept answer is unreadable"
        return probe
    if not _still_indexed(context, payload):
        probe.why = "a cited passage has changed"
        return probe
    context.state.execute(
        "UPDATE answer_reuse SET hits = hits + 1 WHERE kb_id = ? AND reuse_key = ?", (kb_id, key)
    )
    payload["reuse"] = {
        "hit": True,
        "age_seconds": int(age),
        "reused_answer_id": row.get("answer_id"),
        "sources": len(entries),
        "fingerprint": found,
    }
    payload["steps"] = [_hit_step(len(entries), age)]
    payload["provider_call_count"] = 0
    probe.hit = payload
    return probe


def _hit_step(documents: int, age: float) -> dict[str, Any]:
    from pheasant.assistant.workflows import WorkflowStep, step_payload

    return step_payload(
        WorkflowStep(
            name="reuse",
            detail=(
                f"the same {documents} documents as {int(age)} s ago, unchanged: "
                "the kept answer is served"
            ),
            passages=documents,
        )
    )


def _age(created_at: Any) -> float | None:
    try:
        when = datetime.fromisoformat(str(created_at))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - when).total_seconds())


def keep(context: ServiceContext, kb_id: str, probe: Probe, payload: dict[str, Any]) -> None:
    """Keep a fresh answer for the next identical question (when it may be reused)."""

    if probe.hit is not None or probe.key is None or probe.fingerprint is None:
        return
    route = payload.get("route") or {}
    if (
        payload.get("degraded")
        or payload.get("inventory") is not None
        or route.get("intent") in {"compose", "inventory"}
        or (payload.get("web") or {}).get("ran")
        or payload.get("live")
        or payload.get("attachments")
        or (payload.get("visual") or {}).get("status") == "pending"
    ):
        return
    kept = {k: v for k, v in payload.items() if k not in _VOLATILE}
    answer_id = "ans_" + secrets.token_hex(8)
    sources = "|" + "|".join(probe.sources) + "|" if probe.sources else ""
    try:
        context.state.execute(
            "INSERT INTO answer_reuse(kb_id, reuse_key, fingerprint, sources, answer_id, "
            "payload_json, hits, created_at) VALUES(?,?,?,?,?,?,0,?) "
            "ON CONFLICT(kb_id, reuse_key) DO UPDATE SET fingerprint=excluded.fingerprint, "
            "sources=excluded.sources, answer_id=excluded.answer_id, "
            "payload_json=excluded.payload_json, hits=0, created_at=excluded.created_at",
            (
                kb_id,
                probe.key,
                probe.fingerprint,
                sources,
                answer_id,
                json.dumps(kept, default=str),
                datetime.now(UTC).isoformat(timespec="seconds"),
            ),
        )
    except Exception:  # a cache that cannot keep costs the next repeat, not this answer
        logger.warning("could not keep the answer for reuse", exc_info=True)
        return
    payload["reuse"] = {"hit": False, "kept_as": answer_id}


# --------------------------------------------------------------- change feed


def consume(context: ServiceContext, changes: list[Any]) -> None:
    """Forget every kept answer that read a source a sync just changed."""

    touched = sorted({str(c.source_id) for c in changes if c.source_id and c.changed_content})
    for source in touched:
        context.state.execute("DELETE FROM answer_reuse WHERE sources LIKE ?", (f"%|{source}|%",))


def register(feed: Any, context: ServiceContext) -> None:
    """Add the reuse invalidation to a change-feed runner."""

    feed.register(CONSUMER, lambda changes: consume(context, changes))


__all__ = [
    "Probe",
    "current",
    "describe",
    "update",
    "clear",
    "lookup",
    "keep",
    "consume",
    "register",
]
