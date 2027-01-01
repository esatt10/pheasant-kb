from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from dataclasses import asdict, dataclass, replace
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
STATE, DOCUMENTS = "_state", "_documents"
FRESH = re.compile(r"^\s*@fresh\b\s*", re.IGNORECASE)
_OUTCOMES = {
    "not asked before": "miss",
    "the kept answer is too old": "expired",
    "the evidence has changed": "changed",
    "a cited passage has changed": "changed",
    "the evidence could not be checked": "unchecked",
    "the kept answer is unreadable": "unchecked",
}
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
    "late",
    "timings",
    "history_note",
)


def _defaults(context: ServiceContext) -> AssistantReuseSettings:
    configured = getattr(getattr(context.config, "assistant", None), "reuse", None)
    return (
        configured if isinstance(configured, AssistantReuseSettings) else AssistantReuseSettings()
    )


def _overlay(
    context: ServiceContext, knowledge_base: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    from pheasant.services import setting_scopes

    return setting_scopes.read(context, SECTION, CHANGEABLE, knowledge_base)


def current(context: ServiceContext, knowledge_base: str | None = None) -> AssistantReuseSettings:
    overlay, _meta = _overlay(context, knowledge_base)
    try:
        return replace(_defaults(context), **overlay)
    except (TypeError, ValueError):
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
    require_permission("knowledge.use")
    settings = current(context, knowledge_base)
    overlay, meta = _overlay(context, knowledge_base)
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
    require_permission("settings.manage")
    from pheasant.services import setting_scopes

    changes, scope = setting_scopes.split_scope(changes)
    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest("name an answer reuse setting to change: " + ", ".join(CHANGEABLE))
    unknown = sorted(set(changes) - set(CHANGEABLE))
    if unknown:
        raise InvalidRequest(
            f"unknown answer reuse setting(s): {', '.join(unknown)}; known: {', '.join(CHANGEABLE)}"
        )
    defaults = _defaults(context)
    where = setting_scopes.target(
        context, SECTION, CHANGEABLE, asdict(defaults), knowledge_base, scope, changes
    )
    coerced: dict[str, Any] = {}
    for name, value in changes.items():
        if name == "ttl_seconds" and value is not None:
            try:
                value = int(value)
            except (TypeError, ValueError) as exc:
                raise InvalidRequest("ttl_seconds must be a whole number of seconds") from exc
        coerced[name] = value
    overlay = setting_scopes.apply(where, coerced)
    try:
        replace(defaults, **{**where.inherited, **overlay})
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(str(exc)) from exc
    setting_scopes.store(context, where, SECTION, overlay, actor)
    return describe(context, knowledge_base)


def clear(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    require_permission("settings.manage")
    from pheasant.services.usage import is_operator

    if not is_operator(context.config):
        raise NotPermitted("clearing kept answers is an operator admin's")
    kb_id = context.knowledge_base(knowledge_base)
    before = _stored(context, kb_id)["answers"]
    context.state.execute("DELETE FROM answer_reuse WHERE kb_id = ?", (kb_id,))
    return {"knowledge_base": kb_id, "cleared": before}


@dataclass
class Probe:
    asked: str
    hit: dict[str, Any] | None = None
    key: str | None = None
    why: str | None = None
    fresh: bool = False
    state: str | None = None
    search: Any = None
    kept: dict[str, Any] | None = None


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
    if getattr(request, "filters", None):
        return "a question inside one channel, topic or time is answered fresh"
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


def _outcome(probe: Probe) -> str:
    if probe.hit is not None:
        return "hit" if probe.hit["reuse"].get("checked") == "state" else "checked_hit"
    return _OUTCOMES.get(str(probe.why), "skipped")


def lookup(
    context: ServiceContext,
    request: Any,
    kb_id: str,
    asked: str,
    scope: tuple,
    live: Any,
    model: Any,
) -> Probe:
    from pheasant.telemetry.metrics import REGISTRY

    probe = _lookup(context, request, kb_id, asked, scope, live, model)
    REGISTRY.inc("pheasant_answer_cache_total", outcome=_outcome(probe))
    return probe


def _lookup(
    context: ServiceContext,
    request: Any,
    kb_id: str,
    asked: str,
    scope: tuple,
    live: Any,
    model: Any,
) -> Probe:
    fresh = bool(FRESH.match(asked))
    if fresh:
        return Probe(asked=FRESH.sub("", asked, count=1), why="@fresh asks anew", fresh=True)
    why = _skip(context, request, live, asked)
    if why is not None or not asked.strip():
        return Probe(asked=asked, why=why)
    from pheasant.persistence import corrections
    from pheasant.services import evidence_state, watch_recheck

    key = _key(request, kb_id, asked, scope, model)
    if (corrected := corrections.generation(context.state, kb_id)) is not None:
        key = hashlib.sha256(f"{key}|{corrected}".encode()).hexdigest()

    def search() -> list[dict[str, Any]]:
        return watch_recheck.evidence(
            context,
            asked,
            request.principal,
            list(scope[1] or []),
            scope=_scope(request, scope),
        )

    state = evidence_state.token(context, request.principal)
    probe = Probe(asked=asked, key=key, state=state, search=search)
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
    try:
        payload = json.loads(row.get("payload_json") or "{}")
    except ValueError:
        probe.why = "the kept answer is unreadable"
        return probe
    found, documents = row.get("fingerprint"), int(payload.pop(DOCUMENTS, 0) or 0)
    held = payload.pop(STATE, None)
    unchanged = state is not None and held == state
    if not unchanged:
        try:
            entries = search()
        except Exception:
            logger.debug("reuse fingerprint search failed", exc_info=True)
            return Probe(asked=asked, why="the evidence could not be checked")
        if watch_recheck.fingerprint(entries) != found:
            probe.why = "the evidence has changed"
            return probe
        documents = len(entries)
    if not _still_indexed(context, payload):
        probe.why = "a cited passage has changed"
        return probe
    context.state.execute(
        "UPDATE answer_reuse SET hits = hits + 1 WHERE kb_id = ? AND reuse_key = ?", (kb_id, key)
    )
    probe.kept = dict(payload)
    payload["reuse"] = {
        "hit": True,
        "age_seconds": int(age),
        "reused_answer_id": row.get("answer_id"),
        "sources": documents,
        "fingerprint": found,
        "checked": "state" if unchanged else "evidence",
    }
    payload["steps"] = [_hit_step(documents, age)]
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


def aside(run: Any) -> None:
    from pheasant.services.answer_late import background

    background(run)


def keep(
    context: ServiceContext, kb_id: str, probe: Probe, payload: dict[str, Any], request: Any
) -> None:
    if probe.hit is not None or probe.key is None or probe.state is None or probe.search is None:
        return
    route = payload.get("route") or {}
    if (
        payload.get("degraded")
        or payload.get("arms_skipped")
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
    text = json.dumps(kept, default=str)
    aside(lambda: _store(context, kb_id, probe, request, answer_id, text))
    payload["reuse"] = {"hit": False, "kept_as": answer_id}


def renew(
    context: ServiceContext, kb_id: str, probe: Probe, payload: dict[str, Any], principal: Any
) -> None:
    told = payload.get("reuse") or {}
    if told.get("checked") != "evidence" or probe.state is None or probe.kept is None:
        return
    kept = {**probe.kept, STATE: probe.state, DOCUMENTS: told["sources"]}
    if "entities" in payload:
        kept["entities"] = payload["entities"]
    text = json.dumps(kept, default=str)

    def write() -> None:
        from pheasant.services import evidence_state

        try:
            if evidence_state.token(context, principal) != probe.state:
                return
            context.state.execute(
                "UPDATE answer_reuse SET payload_json = ? "
                "WHERE kb_id = ? AND reuse_key = ? AND answer_id = ? AND fingerprint = ?",
                (text, kb_id, probe.key, told["reused_answer_id"], told["fingerprint"]),
            )
        except Exception:
            logger.debug("could not renew the kept answer", exc_info=True)

    aside(write)


def _store(
    context: ServiceContext, kb_id: str, probe: Probe, request: Any, answer_id: str, text: str
) -> None:
    from pheasant.services import evidence_state, watch_recheck

    try:
        entries = probe.search()
        if evidence_state.token(context, request.principal) != probe.state:
            logger.debug("the evidence moved while the answer was written; it is not kept")
            return
        named = sorted({str(e["source"]) for e in entries if e.get("source")})
        sources = "|" + "|".join(named) + "|" if named else ""
        kept = {**json.loads(text), STATE: probe.state, DOCUMENTS: len(entries)}
        context.state.execute(
            "INSERT INTO answer_reuse(kb_id, reuse_key, fingerprint, sources, answer_id, "
            "payload_json, hits, created_at) VALUES(?,?,?,?,?,?,0,?) "
            "ON CONFLICT(kb_id, reuse_key) DO UPDATE SET fingerprint=excluded.fingerprint, "
            "sources=excluded.sources, answer_id=excluded.answer_id, "
            "payload_json=excluded.payload_json, hits=0, created_at=excluded.created_at",
            (
                kb_id,
                probe.key,
                watch_recheck.fingerprint(entries),
                sources,
                answer_id,
                json.dumps(kept, default=str),
                datetime.now(UTC).isoformat(timespec="seconds"),
            ),
        )
    except Exception:
        logger.warning("could not keep the answer for reuse", exc_info=True)


def consume(context: ServiceContext, changes: list[Any]) -> None:
    touched = sorted({str(c.source_id) for c in changes if c.source_id and c.changed_content})
    for source in touched:
        context.state.execute("DELETE FROM answer_reuse WHERE sources LIKE ?", (f"%|{source}|%",))


def register(feed: Any, context: ServiceContext) -> None:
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


def sweep(context: ServiceContext) -> None:
    from datetime import timedelta

    seconds = max(1, int(current(context).ttl_seconds or 1))
    before = (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()
    context.state.execute("DELETE FROM answer_reuse WHERE created_at < ?", (before,))
