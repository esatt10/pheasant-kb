from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import cache_key
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, ingestion
from pheasant.services.errors import InvalidRequest, ServiceError
from pheasant_capture import gates, sessions
from pheasant_capture.service import (
    CaptureRequest,
    _principal,
    capture,
    delete_capture,
    normalize_url,
    page_text,
)

ORIGINS = {"extension": "extension", "folder": "folder", "mcp": "agent", "agent": "agent"}
KINDS = {"extension": "visit", "folder": "file", "mcp": "agent_read", "agent": "agent_read"}
AGENT_KINDS = ("agent_search", "agent_fetch", "session")
COLLECTORS = ("extension", "folder", "agent")
MAX_BATCH = 500
MAX_TEXT = 20_000
MAX_LIST = 500
RETENTION_DAYS = 14
BEAT_SECONDS = 3600.0
DEFAULT_SETTINGS: dict[str, Any] = {
    "collectors": {name: False for name in COLLECTORS},
    "folders": [],
    "never_collect": [],
    "presets": list(gates.DEFAULT_PRESETS),
    "schedule": None,
    "paused": False,
    "paused_until": None,
    "retention_days": RETENTION_DAYS,
    "threshold": 0.35,
}
EDITABLE = frozenset(DEFAULT_SETTINGS)
CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_EMBEDDERS: dict[int, Any] = {}


class TrailEventNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_TRAIL_EVENT"

    def __init__(self, event_id: str) -> None:
        super().__init__(f"Unknown trail event: {event_id}")


class UnknownTrailOrigin(InvalidRequest):
    code = "UNKNOWN_TRAIL_ORIGIN"


def _iso(at: float | None) -> str | None:
    if at is None:
        return None
    return datetime.fromtimestamp(float(at), UTC).replace(microsecond=0).isoformat()


def _when(value: Any, fallback: float) -> float:
    if value in (None, ""):
        return fallback
    if isinstance(value, (int, float)):
        number = float(value)
        return number / 1000.0 if number > 1e12 else number
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError as exc:
        raise InvalidRequest(f"at is an ISO time or epoch seconds: {value}") from exc


def get_settings(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    return {"principal": _principal(), **_settings(context, _principal())}


def _settings(context: ServiceContext, principal: str) -> dict[str, Any]:
    rows = context.state.rows(
        "SELECT settings_json FROM trail_settings WHERE principal=?", (principal,)
    )
    held = json.loads(rows[0]["settings_json"]) if rows else {}
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    for key, value in held.items():
        if key == "collectors" and isinstance(value, dict):
            merged["collectors"].update({k: bool(v) for k, v in value.items() if k in COLLECTORS})
        elif key in EDITABLE:
            merged[key] = value
    return merged


def _validated(patch: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(patch) - EDITABLE)
    if unknown:
        raise InvalidRequest(f"unknown trail settings: {', '.join(unknown)}")
    if "collectors" in patch:
        if not isinstance(patch["collectors"], dict) or set(patch["collectors"]) - set(COLLECTORS):
            raise InvalidRequest(f"collectors are {', '.join(COLLECTORS)}")
    if "presets" in patch and set(patch["presets"] or ()) - set(gates.PRESETS):
        raise InvalidRequest(f"presets are {', '.join(sorted(gates.PRESETS))}")
    if "retention_days" in patch and not 1 <= int(patch["retention_days"]) <= 365:
        raise InvalidRequest("retention_days is between 1 and 365")
    if "threshold" in patch and not 0.0 <= float(patch["threshold"]) <= 1.0:
        raise InvalidRequest("threshold is between 0 and 1")
    for key in ("never_collect", "folders"):
        if key in patch and not isinstance(patch[key], list):
            raise InvalidRequest(f"{key} is a list")
    if patch.get("schedule") is not None:
        _check_schedule(patch["schedule"])
    return patch


def _check_schedule(schedule: Any) -> None:
    if not isinstance(schedule, dict):
        raise InvalidRequest("schedule is an object with days, start and end, or null")
    days = schedule.get("days", list(range(7)))
    if (
        not isinstance(days, list)
        or not days
        or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in days)
    ):
        raise InvalidRequest("schedule days are 0 (Monday) to 6 (Sunday), at least one")
    start, end = schedule.get("start", "00:00"), schedule.get("end", "24:00")
    if not isinstance(start, str) or not CLOCK.match(start):
        raise InvalidRequest("schedule start is HH:MM")
    if not isinstance(end, str) or (end != "24:00" and not CLOCK.match(end)):
        raise InvalidRequest("schedule end is HH:MM")
    if start == end:
        raise InvalidRequest("schedule start and end must differ")


def put_settings(context: ServiceContext, patch: dict[str, Any]) -> dict[str, Any]:
    require_permission("knowledge.use")
    from pheasant.services import audit

    principal = _principal()
    before = _settings(context, principal)
    after = json.loads(json.dumps(before))
    for key, value in _validated(dict(patch or {})).items():
        if key == "collectors":
            after["collectors"].update({k: bool(v) for k, v in value.items()})
        else:
            after[key] = value
    changed = sorted(k for k in EDITABLE if before.get(k) != after.get(k))
    context.state.execute(
        "INSERT INTO trail_settings(principal, private_owner, settings_json, updated_at)"
        " VALUES(?,?,?,?) ON CONFLICT(principal) DO UPDATE SET"
        " settings_json=excluded.settings_json, updated_at=excluded.updated_at",
        (principal, principal, json.dumps(after, sort_keys=True), _iso(time.time())),
    )
    if changed:
        audit.record(
            context.state,
            "trail.settings_changed",
            "trail_settings",
            principal,
            details={"changed": changed, "collectors": after["collectors"]},
            actor=principal,
        )
    return {"principal": principal, **after, "changed": changed}


def _embedder(context: ServiceContext) -> Any:
    vector = getattr(getattr(context, "searcher", None), "vector", None)
    held = getattr(vector, "embedder", None)
    if held is not None:
        return held.embed
    key = cache_key.of(context.config)
    if key not in _EMBEDDERS:
        try:
            from dataclasses import replace

            from pheasant.search.vector_store import build_embedder

            settings = context.config.search.embeddings
            if not settings.enabled:
                settings = replace(settings, provider="stub")
            _EMBEDDERS[key] = build_embedder(settings).embed
        except Exception:  # noqa: BLE001 - relevance falls back to words
            _EMBEDDERS[key] = None
    return _EMBEDDERS[key]


def _anchors(context: ServiceContext, kb_id: str, principal: str, embed: Any) -> gates.Anchors:
    anchors = gates.Anchors()

    def rows(sql: str, params: tuple) -> list[dict[str, Any]]:
        try:
            return context.state.rows(sql, params)
        except Exception:  # noqa: BLE001 - a missing signal table is no signal
            return []

    anchors.gaps = [
        str(r["question"])
        for r in rows(
            "SELECT question FROM knowledge_gaps WHERE kb_id=?"
            " AND status NOT IN ('resolved','dismissed','closed') LIMIT 50",
            (kb_id,),
        )
    ]
    anchors.watched = [
        str(r["title"])
        for r in rows(
            "SELECT title FROM saved_artifacts WHERE kind='question' AND archived_at IS NULL"
            " AND lower(coalesce(owner,''))=? LIMIT 50",
            (principal,),
        )
    ]
    since = _iso(time.time() - 14 * 86400.0)
    anchors.recent = [
        str(r["query_text"])
        for r in rows(
            "SELECT query_text FROM interaction_events WHERE lower(coalesce(principal,''))=?"
            " AND query_text IS NOT NULL AND started_at >= ? ORDER BY started_at DESC LIMIT 50",
            (principal, since),
        )
    ]
    anchors.entities = [
        str(r["label"])
        for r in rows(
            "SELECT label FROM graph_nodes WHERE kb_id=? AND type='canonical_entity'"
            " AND label IS NOT NULL LIMIT 2000",
            (kb_id,),
        )
        if len(str(r["label"])) >= 3
    ]
    texts = list(dict.fromkeys([*anchors.gaps, *anchors.watched, *anchors.recent]))
    if embed is not None and texts:
        try:
            anchors.vectors = dict(zip(texts, embed(texts), strict=False))
        except Exception:  # noqa: BLE001 - relevance falls back to words
            anchors.vectors = {}
    return anchors


def _kb_hits(context: ServiceContext, kb_id: str, query: str) -> int:
    if not query.strip():
        return 0
    from pheasant.services import retrieval

    try:
        found = retrieval._search(
            context,
            retrieval.SearchRequest(query=query, knowledge_base=kb_id, mode="text", max_results=3),
            kb_id,
            None,
        )
    except Exception:  # noqa: BLE001 - a failed search is no signal
        return 0
    return sum(
        1
        for hit in found.get("results") or []
        if not str(hit.get("source_id") or hit.get("source") or "").endswith("captures")
    )


def _company(context: ServiceContext, kb_id: str, url: str, title: str, seeds: Any) -> str | None:
    from pheasant.graph import entity_registry

    match = entity_registry.resolve(title or url, {"url": url}, seeds)
    if match is not None and match.key.startswith("seed:gtm:"):
        return match.key[len("seed:gtm:") :]
    return None


def _event_id(principal: str, origin: str, key: str) -> str:
    return "te_" + hashlib.sha256(f"{principal}\x1f{origin}\x1f{key}".encode()).hexdigest()[:24]


def _content(event: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    fields = {k: event.get(k) for k in ("html", "markdown", "text") if event.get(k)}
    if not fields:
        return "", {}
    body = page_text(CaptureRequest(url=str(event.get("url") or ""), **fields))
    return body[:MAX_TEXT], fields


def ingest(
    context: ServiceContext,
    origin: str,
    events: list[dict[str, Any]],
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if origin not in ORIGINS:
        raise UnknownTrailOrigin(f"origin is one of {', '.join(sorted(ORIGINS))}")
    if not isinstance(events, list) or not events:
        raise InvalidRequest("events is a non-empty list")
    if len(events) > MAX_BATCH:
        raise InvalidRequest(f"at most {MAX_BATCH} events per batch")
    principal = _principal()
    settings = _settings(context, principal)
    collector = ORIGINS[origin]
    now = time.time()
    dropped: list[dict[str, Any]] = []
    survivors: list[tuple[int, dict[str, Any], float]] = []
    for index, event in enumerate(events):
        if not isinstance(event, dict) or not str(event.get("url") or "").strip():
            raise InvalidRequest(f"event {index} needs a url")
        at = _when(event.get("at"), now)
        reason = gates.gate0(collector, str(event["url"]), at, settings) or gates.gate1(event)
        if reason:
            gate = 1 if reason.startswith("device:") else 0
            dropped.append({"index": index, "gate": gate, "reason": reason})
            continue
        survivors.append((index, event, at))
    stored: list[dict[str, Any]] = []
    if survivors:
        kb_id = ingestion.resolve_write_kb(context, knowledge_base)
        embed = _embedder(context)
        anchors = _anchors(context, kb_id, principal, embed)
        from pheasant.graph import entity_registry

        seeds = entity_registry.seeds_for(context.state, kb_id)
        for index, event, at in survivors:
            stored.append(
                {
                    "index": index,
                    **_one(
                        context,
                        kb_id=kb_id,
                        principal=principal,
                        origin=origin,
                        event=event,
                        at=at,
                        settings=settings,
                        anchors=anchors,
                        embed=embed,
                        seeds=seeds,
                    ),
                }
            )
    return {
        "origin": origin,
        "received": len(events),
        "stored": stored,
        "dropped": dropped,
        "kept": sum(1 for s in stored if s.get("decision") == "kept"),
    }


def _one(
    context: ServiceContext,
    *,
    kb_id: str,
    principal: str,
    origin: str,
    event: dict[str, Any],
    at: float,
    settings: dict[str, Any],
    anchors: gates.Anchors,
    embed: Any,
    seeds: Any,
) -> dict[str, Any]:
    url = str(event["url"]).strip()
    url_norm = normalize_url(url)
    title = str(event.get("title") or "").strip()
    key = str(event.get("id") or event.get("event_id") or f"{url_norm}\x1f{at:.3f}")
    event_id = _event_id(principal, origin, key)
    if _row(context, event_id) is not None:
        return {**_view(_row(context, event_id) or {}), "duplicate": True}
    text, fields = _content(event)
    headings = " ".join(str(h) for h in event.get("headings") or ())
    profile = " ".join(part for part in (title, headings, text[:4000]) if part)
    words = gates.terms(profile)
    text_hash = hashlib.sha256(text.encode()).hexdigest() if text else ""
    merged = _merge(context, principal, url_norm, text_hash, at)
    if merged is not None:
        return merged
    held = context.state.rows(
        "SELECT capture_id FROM capture_items WHERE principal=? AND url_norm=?"
        " AND deleted_at IS NULL LIMIT 1",
        (principal, url_norm),
    )
    company_id = _company(context, kb_id, url, title, seeds)
    session_id, folder = sessions.assign(context.state, principal, kb_id, at, words)
    signals = gates.gate2(
        profile,
        anchors,
        embed=embed,
        kb_hits=_kb_hits(context, kb_id, " ".join(words[:12]) or title),
        company_id=company_id,
    )
    score = signals.score()
    decision, reason, capture_id = "candidate", "below_threshold", None
    if held:
        decision, reason, capture_id = "held", "url_held", str(held[0]["capture_id"])
    elif text:
        try:
            ingestion.check_content_guard(context, kb_id, f"{folder}/page.md", text.encode())
        except ServiceError as exc:
            decision, reason, text = "guarded", f"guard:{exc.code}", ""
    if decision == "candidate" and score >= float(settings.get("threshold") or 0.35):
        if not text:
            reason = "no_text"
        else:
            try:
                made = capture(
                    context,
                    CaptureRequest(
                        url=url,
                        title=title,
                        origin="trail",
                        knowledge_base=kb_id,
                        folder=folder,
                        **fields,
                    ),
                )
                decision, reason, capture_id = "kept", "relevant", str(made["capture_id"])
            except ServiceError as exc:
                reason = f"upload_failed:{exc.code}"
    context.state.execute(
        "INSERT INTO trail_events(event_id, kb_id, principal, private_owner, origin, client_key,"
        " url, url_norm, host, title, text, text_hash, agent, task, company_id, session_id, at,"
        " last_read_at, reads, dwell_ms, signals_json, score, decision, reason, capture_id, kind)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?)"
        " ON CONFLICT(event_id) DO NOTHING",
        (
            event_id,
            kb_id,
            principal,
            principal,
            origin,
            key,
            url,
            url_norm,
            gates.host_of(url_norm),
            title,
            text,
            text_hash,
            event.get("agent"),
            event.get("task"),
            company_id,
            session_id,
            at,
            at,
            float(event.get("dwell_ms") or 0.0),
            json.dumps(
                {
                    "relevance": signals.values,
                    "detail": signals.detail,
                    "client": event.get("signals") or {},
                },
                sort_keys=True,
            ),
            score,
            decision,
            reason,
            capture_id,
            KINDS[origin],
        ),
    )
    return {**_view(_row(context, event_id) or {}), "duplicate": False}


def _merge(
    context: ServiceContext, principal: str, url_norm: str, text_hash: str, at: float
) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT * FROM trail_events WHERE principal=? AND kind NOT IN (?,?,?) AND (url_norm=? OR"
        " (text_hash<>'' AND text_hash=?)) ORDER BY at LIMIT 1",
        (principal, *AGENT_KINDS, url_norm, text_hash),
    )
    if not rows:
        return None
    row = dict(rows[0])
    context.state.execute(
        "UPDATE trail_events SET reads=reads+1, last_read_at=? WHERE event_id=?",
        (max(at, float(row["last_read_at"])), row["event_id"]),
    )
    return {**_view(_row(context, str(row["event_id"])) or row), "duplicate": False, "merged": True}


def _row(context: ServiceContext, event_id: str) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT * FROM trail_events WHERE event_id=? AND principal=?", (event_id, _principal())
    )
    return dict(rows[0]) if rows else None


def _view(row: dict[str, Any]) -> dict[str, Any]:
    if not row:
        return {}
    signals = json.loads(row.get("signals_json") or "{}")
    return {
        "event_id": row["event_id"],
        "knowledge_base": row["kb_id"],
        "origin": row["origin"],
        "kind": row.get("kind") or "visit",
        "url": row["url"],
        "host": row["host"],
        "title": row["title"],
        "snippet": str(row.get("text") or "")[:240],
        "agent": row.get("agent"),
        "task": row.get("task"),
        "company_id": row.get("company_id"),
        "session_id": row["session_id"],
        "at": _iso(row["at"]),
        "last_read_at": _iso(row["last_read_at"]),
        "reads": int(row.get("reads") or 1),
        "dwell_ms": float(row.get("dwell_ms") or 0.0),
        "signals": signals,
        "score": float(row.get("score") or 0.0),
        "decision": row["decision"],
        "reason": row["reason"],
        "capture_id": row.get("capture_id"),
        "uploaded": row["decision"] == "kept",
    }


def note(
    context: ServiceContext,
    *,
    url: str | None = None,
    path: str | None = None,
    agent: str = "agent",
    task: str | None = None,
    title: str = "",
    text: str | None = None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    target = url or (path and _path_url(path))
    if not target:
        raise InvalidRequest("trail_note needs a url or a path")
    answer = ingest(
        context,
        "agent",
        [{"url": target, "title": title, "text": text, "agent": agent, "task": task}],
        knowledge_base,
    )
    return {**answer, "event": (answer["stored"] or [None])[0]}


def _path_url(path: str) -> str:
    from pathlib import Path

    return Path(path).resolve().as_uri()


def _filters(
    *,
    session: str | None = None,
    site: str | None = None,
    date: str | None = None,
    since: Any = None,
    until: Any = None,
    url: str | None = None,
    decision: str | None = None,
) -> tuple[list[str], list[Any]]:
    clauses, params = ["principal=?"], [_principal()]
    if session:
        clauses.append("session_id=?")
        params.append(session)
    if site:
        host = site.strip().lower()
        host = gates.host_of(host) if "://" in host else host
        clauses.append("(host=? OR host LIKE ?)")
        params += [host, f"%.{host}"]
    if date:
        start = _when(f"{date}T00:00:00+00:00", 0)
        clauses.append("at >= ? AND at < ?")
        params += [start, start + 86400.0]
    if since not in (None, ""):
        clauses.append("at >= ?")
        params.append(_when(since, 0))
    if until not in (None, ""):
        clauses.append("at < ?")
        params.append(_when(until, 0))
    if url:
        clauses.append("url_norm=?")
        params.append(normalize_url(url))
    if decision:
        clauses.append("decision=?")
        params.append(decision)
    return clauses, params


def list_trail(context: ServiceContext, limit: int = 100, **filters: Any) -> dict[str, Any]:
    require_permission("knowledge.use")
    clauses, params = _filters(**filters)
    clauses.append("kind NOT IN (?,?,?)")
    params += list(AGENT_KINDS)
    rows = context.state.rows(
        f"SELECT * FROM trail_events WHERE {' AND '.join(clauses)} ORDER BY at DESC, event_id"
        " LIMIT ?",
        (*params, max(1, min(int(limit or 100), MAX_LIST))),
    )
    return {"events": [_view(dict(r)) for r in rows], "count": len(rows)}


def list_sessions(context: ServiceContext, limit: int = 50, **filters: Any) -> dict[str, Any]:
    require_permission("knowledge.use")
    clauses, params = _filters(**filters)
    clauses.append("kind NOT IN (?,?,?)")
    params += list(AGENT_KINDS)
    rows = context.state.rows(
        f"SELECT * FROM trail_events WHERE {' AND '.join(clauses)} ORDER BY at", tuple(params)
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row["session_id"]), []).append(_view(dict(row)))
    held = {
        str(r["session_id"]): dict(r)
        for r in context.state.rows(
            "SELECT * FROM trail_sessions WHERE principal=?", (_principal(),)
        )
        if str(r["session_id"]) in grouped
    }
    out = []
    for session_id, events in grouped.items():
        row = held.get(session_id, {})
        out.append(
            {
                "session_id": session_id,
                "folder": row.get("folder"),
                "started_at": _iso(row.get("started_at")) or events[0]["at"],
                "ended_at": _iso(row.get("ended_at")) or events[-1]["at"],
                "topic": json.loads(row.get("topic_json") or "[]")[:8],
                "events": events,
                "uploads": [e for e in events if e["uploaded"]],
            }
        )
    out.sort(key=lambda s: str(s["ended_at"]), reverse=True)
    return {"sessions": out[: max(1, min(int(limit or 50), MAX_LIST))], "count": len(out)}


def remove(context: ServiceContext, event_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _row(context, event_id)
    if row is None:
        raise TrailEventNotFound(event_id)
    removed = None
    if row.get("capture_id") and row["decision"] == "kept":
        removed = _delete_uploads(context, [str(row["capture_id"])])
    context.state.execute(
        "UPDATE trail_events SET decision='noise', reason='removed', text='' WHERE event_id=?",
        (event_id,),
    )
    return {**_view(_row(context, event_id) or {}), "removed": removed}


def _counts(context: ServiceContext, captures: list[str]) -> dict[str, int]:
    if not captures:
        return {"chunks": 0, "vectors": 0, "graph_edges": 0}
    marks = ",".join("?" for _ in captures)
    rows = context.state.rows(
        f"SELECT source_id, relative_path FROM capture_items WHERE capture_id IN ({marks})",
        tuple(captures),
    )
    artifacts: list[str] = []
    for r in rows:
        artifacts += [
            str(a["id"])
            for a in context.state.rows(
                "SELECT id FROM artifacts WHERE source_id=? AND relative_path=?",
                (r["source_id"], r["relative_path"]),
            )
        ]
    if not artifacts:
        return {"chunks": 0, "vectors": 0, "graph_edges": 0}
    marks = ",".join("?" for _ in artifacts)
    chunks = int(
        context.state.rows(
            f"SELECT COUNT(*) AS n FROM chunks WHERE artifact_id IN ({marks})", tuple(artifacts)
        )[0]["n"]
    )
    nodes = [
        str(n["node_id"])
        for n in context.state.rows(
            f"SELECT node_id FROM graph_nodes WHERE artifact_id IN ({marks}) OR node_id IN"
            f" ({marks})",
            (*artifacts, *artifacts),
        )
    ]
    edges = 0
    if nodes:
        held = ",".join("?" for _ in nodes)
        edges = int(
            context.state.rows(
                f"SELECT COUNT(*) AS n FROM graph_edges WHERE source IN ({held})"
                f" OR target IN ({held})",
                (*nodes, *nodes),
            )[0]["n"]
        )
    return {"chunks": chunks, "vectors": chunks, "graph_edges": edges}


def _delete_uploads(context: ServiceContext, captures: list[str]) -> dict[str, Any]:
    before = _counts(context, captures)
    archived = 0
    for capture_id in captures:
        try:
            delete_capture(context, capture_id)
            archived += 1
        except ServiceError:
            continue
    after = _counts(context, captures)
    return {"uploads": archived, **{k: max(0, before[k] - after[k]) for k in before}}


def forget(
    context: ServiceContext,
    *,
    site: str | None = None,
    since: Any = None,
    until: Any = None,
    url: str | None = None,
    everything: bool = False,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if not (site or since or until or url or everything):
        raise InvalidRequest("forget needs a site, a time range, a url or all")
    started = time.monotonic()
    clauses, params = _filters(site=site, since=since, until=until, url=url)
    where = " AND ".join(clauses)
    rows = context.state.rows(
        f"SELECT event_id, session_id, capture_id, decision FROM trail_events WHERE {where}",
        tuple(params),
    )
    captures = sorted(
        {str(r["capture_id"]) for r in rows if r.get("capture_id") and r["decision"] == "kept"}
    )
    removed = _delete_uploads(context, captures)
    context.state.execute(f"DELETE FROM trail_events WHERE {where}", tuple(params))
    principal = _principal()
    emptied = context.state.rows(
        "SELECT session_id FROM trail_sessions s WHERE principal=? AND NOT EXISTS"
        " (SELECT 1 FROM trail_events e WHERE e.session_id=s.session_id)",
        (principal,),
    )
    for row in emptied:
        context.state.execute(
            "DELETE FROM trail_sessions WHERE session_id=? AND principal=?",
            (row["session_id"], principal),
        )
    return {
        "deleted": {"events": len(rows), "sessions": len(emptied), **removed},
        "filters": {"site": site, "since": since, "until": until, "url": url, "all": everything},
        "seconds": round(time.monotonic() - started, 3),
    }


def search_arm(context: ServiceContext, query: str, limit: int) -> list[dict[str, Any]]:
    words = gates.terms(query, limit=12)
    if not words:
        return []
    rows = context.state.rows(
        "SELECT * FROM trail_events WHERE principal=? AND decision IN ('candidate','held')"
        " AND text<>'' ORDER BY last_read_at DESC LIMIT 2000",
        (_principal(),),
    )
    scored = []
    for row in rows:
        haystack = f"{row['title']} {row['text']}".lower()
        hits = sum(1 for w in words if w in haystack)
        if hits:
            scored.append((hits / len(words), dict(row)))
    scored.sort(key=lambda pair: (-pair[0], -float(pair[1]["last_read_at"])))
    return [
        {
            "node_id": f"trail:{row['event_id']}",
            "type": "trail_item",
            "origin": "trail",
            "stored": False,
            "kept": False,
            "score": round(score, 4),
            "title": row["title"] or row["url"],
            "url": row["url"],
            "text": str(row["text"])[:1200],
            "trail": {
                "event_id": row["event_id"],
                "sessions": [row["session_id"]],
                "last_read_at": _iso(row["last_read_at"]),
            },
        }
        for score, row in scored[: max(1, int(limit or 10))]
    ]


def annotate(context: Any, hits: list[dict[str, Any]]) -> None:
    wanted = {
        str((hit.get("capture") or {}).get("capture_id")): hit
        for hit in hits
        if isinstance(hit, dict) and hit.get("origin") == "trail" and hit.get("capture")
    }
    if not wanted:
        return
    marks = ",".join("?" for _ in wanted)
    rows = context.state.rows(
        f"SELECT capture_id, session_id, last_read_at FROM trail_events WHERE capture_id IN"
        f" ({marks})",
        tuple(wanted),
    )
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = found.setdefault(str(row["capture_id"]), {"sessions": [], "last_read_at": 0.0})
        if row["session_id"] not in entry["sessions"]:
            entry["sessions"].append(row["session_id"])
        entry["last_read_at"] = max(entry["last_read_at"], float(row["last_read_at"]))
    for capture_id, hit in wanted.items():
        entry = found.get(capture_id)
        if entry is not None:
            hit["trail"] = {
                "sessions": sorted(entry["sessions"]),
                "last_read_at": _iso(entry["last_read_at"]),
            }


def prune(state: Any, now: float | None = None) -> int:
    from pheasant.persistence import workspace_scope

    moment = time.time() if now is None else now
    removed = 0
    with workspace_scope.system():
        people = {
            str(r["principal"]) for r in state.rows("SELECT DISTINCT principal FROM trail_events")
        }
        held = {
            str(r["principal"]): json.loads(r["settings_json"])
            for r in state.rows("SELECT principal, settings_json FROM trail_settings")
        }
        for principal in people:
            days = int((held.get(principal) or {}).get("retention_days") or RETENTION_DAYS)
            cutoff = moment - days * 86400.0
            gone = state.rows(
                "SELECT COUNT(*) AS n FROM trail_events WHERE principal=? AND last_read_at < ?",
                (principal, cutoff),
            )
            removed += int(gone[0]["n"])
            state.execute(
                "DELETE FROM trail_events WHERE principal=? AND last_read_at < ?",
                (principal, cutoff),
            )
        state.execute(
            "DELETE FROM trail_sessions WHERE NOT EXISTS"
            " (SELECT 1 FROM trail_events e WHERE e.session_id=trail_sessions.session_id)"
        )
    return removed


class TrailBeat:
    def __init__(self, state: Any, interval: float = BEAT_SECONDS) -> None:
        self.state = state
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="trail-retention", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                prune(self.state)
            except Exception:  # noqa: BLE001 - the next beat tries again
                continue


def background(context: Any) -> TrailBeat | None:
    if not getattr(context, "indexes_locally", False):
        return None
    return TrailBeat(context.engine.state)
