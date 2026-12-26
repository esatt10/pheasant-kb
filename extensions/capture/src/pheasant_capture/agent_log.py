from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any

from pheasant.persistence import cache_key
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, ingestion
from pheasant.services.errors import InvalidRequest
from pheasant_capture import gates
from pheasant_capture.service import _principal, normalize_url
from pheasant_capture.trail import AGENT_KINDS, MAX_BATCH, _event_id, _iso, _when

ORIGIN = "agent_log"
KINDS = {"search": "agent_search", "fetch": "agent_fetch", "session": "session"}
MAX_RESULTS = 50
MAX_FIELD = 4000
MAX_LIST = 500
BM25_INDEX = "idx_trail_events_query_bm25"
BM25_DEPTHS = (200, 2000)
SEARCH_TOOLS = re.compile(r"search|query|find|lookup|research", re.I)
URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>)\]\\]+")
_READY: dict[int, bool] = {}
_READY_LOCK = threading.Lock()


def norm(query: str) -> str:
    return " ".join(re.findall(r"\w+", str(query or "").lower()))[:MAX_FIELD]


class _Masker:
    def __init__(self, context: ServiceContext, kb_id: str) -> None:
        from pheasant.security import content_guard

        try:
            from pheasant.services.content_guard import policy_for

            policy = policy_for(context, kb_id)
        except Exception:  # noqa: BLE001 - a store without guard tables still masks secrets
            policy = content_guard.Policy()
        self.scanner = content_guard.Scanner(policy, salt="")
        self.detectors: set[str] = set()

    def __call__(self, text: Any) -> str:
        if not text:
            return ""
        masked, found = self.scanner.mask_text(str(text)[:MAX_FIELD])
        self.detectors.update(found)
        return masked


def _parsed(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped[:1] in ("[", "{"):
            try:
                return json.loads(stripped)
            except ValueError:
                return stripped
    return value


def _results(value: Any) -> list[dict[str, Any]]:
    value = _parsed(value)
    if isinstance(value, dict):
        for key in ("results", "items", "hits", "content"):
            if isinstance(value.get(key), list):
                return _results(value[key])
        if value.get("url"):
            value = [value]
        else:
            value = json.dumps(value)
    found: list[dict[str, Any]] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and (item.get("url") or item.get("link")):
                found.append(
                    {
                        "url": str(item.get("url") or item.get("link")),
                        "title": str(item.get("title") or "")[:300],
                        "snippet": str(
                            item.get("snippet") or item.get("text") or item.get("description") or ""
                        )[:500],
                    }
                )
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                found.extend(_results(item["text"]))
            elif isinstance(item, str):
                found.extend(_results(item) if "://" in item and " " in item else [{"url": item}])
    elif isinstance(value, str):
        found = [{"url": url.rstrip(".,;")} for url in URL_IN_TEXT.findall(value)]
    seen: set[str] = set()
    unique = []
    for item in found:
        if item["url"] not in seen and item["url"].startswith(("http://", "https://")):
            seen.add(item["url"])
            unique.append({"title": "", "snippet": "", **item})
    return unique[:MAX_RESULTS]


def _from_hook(event: dict[str, Any]) -> dict[str, Any]:
    hook = _parsed(event.get("hook"))
    if not isinstance(hook, dict):
        return event
    tool_input = _parsed(hook.get("tool_input")) or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    merged = {
        "tool": hook.get("tool_name"),
        "query": tool_input.get("query") or tool_input.get("q") or tool_input.get("search"),
        "url": tool_input.get("url"),
        "results": hook.get("tool_response"),
        "session": hook.get("session_id"),
        "repo": hook.get("cwd"),
        "idempotency_key": hook.get("tool_use_id"),
        "prompt": hook.get("prompt"),
    }
    if hook.get("hook_event_name") == "UserPromptSubmit":
        merged["kind"] = "session"
        merged["idempotency_key"] = (
            "prompt:"
            + hashlib.sha256(
                f"{hook.get('session_id')}\x1f{hook.get('prompt')}".encode()
            ).hexdigest()[:32]
        )
    out = {k: v for k, v in merged.items() if v not in (None, "")}
    out.update({k: v for k, v in event.items() if k != "hook" and v not in (None, "")})
    return out


def _kind(event: dict[str, Any]) -> str:
    kind = str(event.get("kind") or "auto").strip().lower()
    if kind == "auto":
        if str(event.get("query") or "").strip():
            return "search"
        if str(event.get("url") or "").strip():
            return "fetch"
        return "search" if SEARCH_TOOLS.search(str(event.get("tool") or "")) else "fetch"
    if kind not in KINDS:
        raise InvalidRequest(f"kind is one of auto, {', '.join(KINDS)}")
    return kind


def _key(event: dict[str, Any], kind: str) -> str:
    given = str(event.get("idempotency_key") or event.get("id") or "").strip()
    if given:
        return given[:200]
    basis = "\x1f".join(
        str(event.get(k) or "") for k in ("session", "tool", "query", "url", "at", "run")
    )
    return f"{kind}:" + hashlib.sha256(basis.encode()).hexdigest()[:32]


def _ensure_bm25(context: ServiceContext) -> bool:
    key = cache_key.of(context.state)
    if key in _READY:
        return _READY[key]
    with _READY_LOCK:
        if key in _READY:
            return _READY[key]
        ready = False
        try:
            from pheasant.persistence import workspace_scope

            with workspace_scope.system():
                if context.state.rows("SELECT 1 FROM pg_extension WHERE extname='pg_textsearch'"):
                    context.state.execute(
                        f"CREATE INDEX IF NOT EXISTS {BM25_INDEX} ON trail_events"
                        " USING bm25 (query_text) WITH (text_config='simple')"
                    )
                    ready = True
        except Exception:  # noqa: BLE001 - the tsvector reading answers instead
            ready = False
        _READY[key] = ready
        return ready


def record(
    context: ServiceContext,
    events: list[dict[str, Any]],
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if not isinstance(events, list) or not events:
        raise InvalidRequest("events is a non-empty list")
    if len(events) > MAX_BATCH:
        raise InvalidRequest(f"at most {MAX_BATCH} events per batch")
    from pheasant_capture.ai_history import ingest

    history = [event for event in events if ingest.is_history(event)]
    if history:
        told = ingest.record(context, history)
        events = [event for event in events if not ingest.is_history(event)]
        logged = record(context, events, knowledge_base) if events else {"received": 0}
        return {"stored": [], "logged": 0, "masked": [], **logged, "history": told}
    principal = _principal()
    now = time.time()
    kbs: dict[str | None, str] = {}
    maskers: dict[str, _Masker] = {}
    stored: list[dict[str, Any]] = []
    for index, raw in enumerate(events):
        if not isinstance(raw, dict):
            raise InvalidRequest(f"event {index} is an object")
        event = _from_hook(raw)
        kind = _kind(event)
        key = _key(event, kind)
        event_id = _event_id(principal, ORIGIN, key)
        if _truthy(event.get("skip")) or str(event.get("log") or "").lower() == "off":
            context.state.execute(
                "DELETE FROM trail_events WHERE event_id=? AND principal=?", (event_id, principal)
            )
            stored.append({"index": index, "event_id": event_id, "skipped": True})
            continue
        requested = event.get("knowledge_base") or knowledge_base
        if requested not in kbs:
            kbs[requested] = ingestion.resolve_write_kb(context, requested)
        kb_id = kbs[requested]
        mask = maskers.setdefault(kb_id, _Masker(context, kb_id))
        stored.append(
            {"index": index, **_store(context, principal, kb_id, kind, key, event, now, mask)}
        )
    detectors = sorted({d for m in maskers.values() for d in m.detectors})
    return {
        "received": len(events),
        "stored": stored,
        "logged": sum(1 for s in stored if s.get("duplicate") is False),
        "masked": detectors,
    }


def _truthy(value: Any) -> bool:
    return value is True or str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _store(
    context: ServiceContext,
    principal: str,
    kb_id: str,
    kind: str,
    key: str,
    event: dict[str, Any],
    now: float,
    mask: _Masker,
) -> dict[str, Any]:
    event_id = _event_id(principal, ORIGIN, key)
    query = mask(event.get("query")) if kind == "search" else ""
    url = mask(event.get("url"))
    try:
        url_norm = normalize_url(url) if url else ""
    except InvalidRequest:
        url_norm = url.lower()
    results = [
        {"url": mask(r["url"]), "title": mask(r["title"]), "snippet": mask(r["snippet"])}
        for r in _results(event.get("results"))
    ]
    kept = [mask(u) for u in event.get("kept") or () if isinstance(u, str)]
    prompt = mask(event.get("prompt")) if _truthy(event.get("log_prompts")) else None
    at = _when(event.get("at"), now)
    held = bool(_row(context, principal, event_id))
    authoritative = _truthy(event.get("repo_settings"))
    context.state.execute(
        "INSERT INTO trail_events(event_id, kb_id, principal, private_owner, origin, client_key,"
        " url, url_norm, host, title, text, text_hash, agent, task, session_id, at, last_read_at,"
        " reads, dwell_ms, signals_json, score, decision, reason, kind, tool, query_text,"
        " query_norm, repo, results_json, prompt)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,'','',?,?,?,?,?,1,0,'{}',0,'logged','',?,?,?,?,?,?,?)"
        + (
            " ON CONFLICT(event_id) DO UPDATE SET kb_id=excluded.kb_id, repo=excluded.repo,"
            " prompt=COALESCE(excluded.prompt, trail_events.prompt)"
            if authoritative
            else " ON CONFLICT(event_id) DO NOTHING"
        ),
        (
            event_id,
            kb_id,
            principal,
            principal,
            ORIGIN,
            key,
            url,
            url_norm,
            gates.host_of(url_norm) if url_norm.startswith(("http", "file")) else "",
            mask(event.get("title"))[:300],
            str(event.get("agent") or "agent")[:100],
            str(event.get("run") or event.get("task") or "")[:200] or None,
            str(event.get("session") or "agent")[:200],
            at,
            at,
            kind_column(kind),
            str(event.get("tool") or "")[:200] or None,
            query or None,
            norm(query) or None,
            str(event.get("repo") or "")[:500] or None,
            json.dumps({"results": results, "kept": kept}, sort_keys=True),
            prompt,
        ),
    )
    row = _row(context, principal, event_id)
    return {**(view(context, row) if row else {"event_id": event_id}), "duplicate": held}


def kind_column(kind: str) -> str:
    return KINDS[kind]


def _row(context: ServiceContext, principal: str, event_id: str) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT * FROM trail_events WHERE event_id=? AND principal=?", (event_id, principal)
    )
    return dict(rows[0]) if rows else None


def _kept(context: ServiceContext, principal: str, urls: list[str]) -> set[str]:
    norms: dict[str, str] = {}
    for url in urls:
        try:
            norms[normalize_url(url)] = url
        except InvalidRequest:
            continue
    if not norms:
        return set()
    marks = ",".join("?" for _ in norms)
    rows = context.state.rows(
        f"SELECT url_norm FROM capture_items WHERE principal=? AND deleted_at IS NULL"
        f" AND url_norm IN ({marks})",
        (principal, *norms),
    )
    return {norms[str(r["url_norm"])] for r in rows}


def view(context: ServiceContext | None, row: dict[str, Any], kept: set[str] | None = None):
    payload = json.loads(row.get("results_json") or "{}")
    results = payload.get("results") or []
    marked = set(payload.get("kept") or ()) | (kept or set())
    return {
        "event_id": row["event_id"],
        "kind": str(row["kind"]).removeprefix("agent_"),
        "knowledge_base": row["kb_id"],
        "tool": row.get("tool"),
        "query": row.get("query_text"),
        "url": row.get("url") or None,
        "title": row.get("title") or None,
        "agent": row.get("agent"),
        "session": row.get("session_id"),
        "repo": row.get("repo"),
        "run": row.get("task"),
        "at": _iso(row["at"]),
        "results": [{**r, "kept": r["url"] in marked} for r in results],
        "kept": sorted(marked),
        "prompt": row.get("prompt"),
    }


def _filters(
    *,
    session: str | None = None,
    agent: str | None = None,
    repo: str | None = None,
    knowledge_base: str | None = None,
    tool: str | None = None,
    query: str | None = None,
    kind: str | None = None,
    run: str | None = None,
    since: Any = None,
    until: Any = None,
    date: str | None = None,
    event_id: str | None = None,
) -> tuple[list[str], list[Any]]:
    clauses = ["principal=?", "kind IN (?,?,?)"]
    params: list[Any] = [_principal(), *AGENT_KINDS]
    for column, value in (
        ("session_id", session),
        ("agent", agent),
        ("repo", repo),
        ("kb_id", knowledge_base),
        ("tool", tool),
        ("task", run),
        ("event_id", event_id),
    ):
        if value:
            clauses.append(f"{column}=?")
            params.append(value)
    if kind:
        if kind not in KINDS:
            raise InvalidRequest(f"kind is one of {', '.join(KINDS)}")
        clauses.append("kind=?")
        params.append(KINDS[kind])
    if query:
        words = norm(query).split()
        for word in words[:8]:
            clauses.append("query_norm LIKE ?")
            params.append(f"%{word}%")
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
    return clauses, params


def list_searches(context: ServiceContext, limit: int = 100, **filters: Any) -> dict[str, Any]:
    require_permission("knowledge.use")
    if filters.get("run"):
        import_gtm_run(context, filters.get("knowledge_base"), str(filters["run"]))
    clauses, params = _filters(**filters)
    rows = [
        dict(r)
        for r in context.state.rows(
            f"SELECT * FROM trail_events WHERE {' AND '.join(clauses)}"
            " ORDER BY at DESC, event_id LIMIT ?",
            (*params, max(1, min(int(limit or 100), MAX_LIST))),
        )
    ]
    kept = _kept(context, _principal(), _all_urls(rows))
    return {"searches": [view(context, r, kept) for r in rows], "count": len(rows)}


def _all_urls(rows: list[dict[str, Any]]) -> list[str]:
    urls: list[str] = []
    for row in rows:
        if row.get("url"):
            urls.append(str(row["url"]))
        payload = json.loads(row.get("results_json") or "{}")
        urls += [str(r.get("url")) for r in payload.get("results") or () if r.get("url")]
    return urls


def delete_searches(context: ServiceContext, everything: bool = False, **filters: Any):
    require_permission("knowledge.use")
    if not everything and not any(v not in (None, "") for v in filters.values()):
        raise InvalidRequest("delete needs a filter or all")
    clauses, params = _filters(**filters)
    where = " AND ".join(clauses)
    counted = context.state.rows(
        f"SELECT COUNT(*) AS n FROM trail_events WHERE {where}", tuple(params)
    )
    context.state.execute(f"DELETE FROM trail_events WHERE {where}", tuple(params))
    return {"deleted": int(counted[0]["n"]), "filters": {**filters, "all": everything}}


def prior_searches(
    context: ServiceContext, query: str, days: float = 7, limit: int = 10
) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    wanted = norm(query)
    if not wanted:
        raise InvalidRequest("query is required")
    started = time.monotonic()
    cutoff = time.time() - max(0.0, float(days)) * 86400.0
    cap = max(1, min(int(limit or 10), 100))
    exact = [
        dict(r)
        for r in context.state.rows(
            "SELECT * FROM trail_events WHERE principal=? AND query_norm=? AND kind=?"
            " AND at >= ? ORDER BY at DESC LIMIT ?",
            (principal, wanted, "agent_search", cutoff, cap),
        )
    ]
    similar = _similar(context, principal, wanted, cutoff, cap) if len(exact) < cap else []
    seen = {r["event_id"] for r in exact}
    rows = exact + [r for r in similar if r["event_id"] not in seen]
    rows = rows[:cap]
    kept = _kept(context, principal, _all_urls(rows))
    matches = [
        {**view(context, r, kept), "match": "exact" if r["query_norm"] == wanted else "similar"}
        for r in rows
    ]
    reuse = []
    known: set[str] = set()
    for match in matches:
        for result in match["results"]:
            if result["url"] not in known:
                known.add(result["url"])
                reuse.append(result)
    return {
        "query": query,
        "days": days,
        "searches": matches,
        "count": len(matches),
        "results": reuse,
        "kept": sorted({u for m in matches for u in m["kept"]}),
        "ms": round((time.monotonic() - started) * 1000.0, 2),
    }


def _similar(
    context: ServiceContext, principal: str, wanted: str, cutoff: float, cap: int
) -> list[dict[str, Any]]:
    if _ensure_bm25(context):
        try:
            return _bm25(context, principal, wanted, cutoff, cap)
        except Exception:  # noqa: BLE001 - a lexical index that refuses: the tsvector reading
            _READY[cache_key.of(context.state)] = False
    return [
        dict(r)
        for r in context.state.rows(
            "SELECT * FROM trail_events WHERE principal=? AND kind=? AND at >= ?"
            " AND query_text IS NOT NULL AND to_tsvector('simple', query_text)"
            " @@ plainto_tsquery('simple', ?) ORDER BY at DESC LIMIT ?",
            (principal, "agent_search", cutoff, wanted, cap),
        )
    ]


def _bm25(
    context: ServiceContext, principal: str, wanted: str, cutoff: float, cap: int
) -> list[dict[str, Any]]:
    terms = set(wanted.split())
    ordered: list[dict[str, Any]] = []
    for depth in BM25_DEPTHS:
        ids = [
            r["event_id"]
            for r in context.state.rows(
                "SELECT event_id FROM trail_events"
                f" ORDER BY query_text <@> to_bm25query(?, '{BM25_INDEX}') LIMIT ?",
                (wanted, depth),
            )
        ]
        found: dict[str, Any] = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            marks = ",".join("?" for _ in chunk)
            for r in context.state.rows(
                f"SELECT * FROM trail_events WHERE event_id IN ({marks})", tuple(chunk)
            ):
                if (
                    r["principal"] == principal
                    and r["kind"] == "agent_search"
                    and float(r["at"] or 0) >= cutoff
                ):
                    found[r["event_id"]] = r
        rows = [found[i] for i in ids if i in found]
        ordered = [dict(r) for r in rows if terms & set(str(r.get("query_norm") or "").split())]
        if len(ordered) >= cap:
            break
    return ordered[:cap]


def gtm_events(run: dict[str, Any], task: str | None = None) -> list[dict[str, Any]]:
    from pheasant_gtm import workflow

    events = [
        {
            "kind": "fetch",
            "idempotency_key": read["id"],
            "url": read["url"],
            "at": read["at"],
            "agent": "gtm",
            "run": read["task"],
            "tool": "gtm.read",
            "session": f"gtm:{read['task']}",
        }
        for read in workflow.agent_reads(run, task)
    ]
    events += [
        {**search, "session": f"gtm:{search['run']}"}
        for search in workflow.agent_searches(run, task)
    ]
    return events


def import_gtm_run(context: ServiceContext, knowledge_base: str | None, run_id: str) -> int:
    try:
        from pheasant_gtm import run_service
    except ImportError:
        return 0
    try:
        run = run_service.operation(
            context, knowledge_base, lambda store, rid: run_service._read(store, rid)[1], run_id
        )
    except Exception:  # noqa: BLE001 - not a GTM run the caller can read
        return 0
    events = gtm_events(run, run_id)
    logged = 0
    for start in range(0, len(events), MAX_BATCH):
        logged += record(context, events[start : start + MAX_BATCH], knowledge_base)["logged"]
    return logged
