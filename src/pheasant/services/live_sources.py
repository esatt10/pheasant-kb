from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, fields, replace
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from pheasant.config.live_sources import (
    ADAPTERS,
    DEFAULTS,
    MODES,
    LiveSearchSettings,
    LiveSourceSettings,
)
from pheasant.federation import audit, client, keep
from pheasant.federation.arm import LiveQuery, fetch_tool, search_tool
from pheasant.persistence import cache_key, time_travel
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, pack_follow
from pheasant.services.errors import (
    InvalidRequest,
    LiveKeyTaken,
    LiveSourcesOff,
    LiveSourceUnavailable,
    SourceNotFound,
)

SECTION = "live_sources"
TYPE = "live"
LIVE_MODES = ("include", "exclude", "only")
_SETTING_TYPES = {f.name: f.type for f in fields(LiveSearchSettings)}
_CACHE: dict[Any, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()
SOURCES_TTL_SECONDS = 5.0
_LEADING = re.compile(r"^\s*@(?P<name>[A-Za-z][\w.-]*)(?=\s|$)\s*")


def invalidate() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _overlay(
    context: ServiceContext, knowledge_base: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    from pheasant.services import setting_scopes

    return setting_scopes.read(context, SECTION, _SETTING_TYPES, knowledge_base)


def _defaults(context: ServiceContext) -> dict[str, Any]:
    search = getattr(context.config, "search", None)
    return asdict(getattr(search, "live", None) or LiveSearchSettings())


def settings(context: ServiceContext, knowledge_base: str | None = None) -> LiveSearchSettings:
    kb_id = context.knowledge_base(knowledge_base)
    key = ("settings", cache_key.of(context.state), kb_id)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < SOURCES_TTL_SECONDS:
            return cached[1]
    overlay, _meta = _overlay(context, kb_id)
    current = LiveSearchSettings(**{**_defaults(context), **overlay})
    with _CACHE_LOCK:
        _CACHE[key] = (now, current)
    return current


def describe_settings(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    overlay, meta = _overlay(context, knowledge_base)
    return {
        "settings": asdict(settings(context, knowledge_base)),
        "defaults": _defaults(context),
        "changed": sorted(overlay),
        **meta,
    }


def _coerce(name: str, value: Any) -> Any:
    kind = str(_SETTING_TYPES[name])
    if kind == "bool":
        text = str(value).strip().lower()
        if isinstance(value, bool):
            return value
        if text in {"true", "on", "1", "yes"}:
            return True
        if text in {"false", "off", "0", "no"}:
            return False
        raise InvalidRequest(f"search.live.{name} must be true or false; got {value!r}")
    if name == "default":
        if value not in DEFAULTS:
            raise InvalidRequest(f"search.live.default must be one of {', '.join(DEFAULTS)}")
        return value
    try:
        number = float(value) if kind == "float" else int(value)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"search.live.{name} must be a number; got {value!r}") from exc
    if number <= 0 and name != "calls_per_minute":
        raise InvalidRequest(f"search.live.{name} must be above zero")
    if name == "timeout_seconds" and number > 30:
        raise InvalidRequest("search.live.timeout_seconds is at most 30")
    return number


def update_settings(
    context: ServiceContext,
    changes: dict[str, Any],
    actor: str | None,
    knowledge_base: str | None = None,
) -> dict:
    require_permission("settings.manage")
    from pheasant.services import setting_scopes

    changes, scope = setting_scopes.split_scope(changes)
    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest("name at least one live search setting to change")
    unknown = sorted(set(changes) - set(_SETTING_TYPES))
    if unknown:
        raise InvalidRequest(
            f"unknown live search setting(s): {', '.join(unknown)}; "
            f"known: {', '.join(_SETTING_TYPES)}"
        )
    where = setting_scopes.target(
        context, SECTION, _SETTING_TYPES, _defaults(context), knowledge_base, scope, changes
    )
    coerced = {
        name: (None if value is None else _coerce(name, value)) for name, value in changes.items()
    }
    overlay = setting_scopes.apply(where, coerced)
    setting_scopes.store(context, where, SECTION, overlay, actor)
    invalidate()
    return describe_settings(context, knowledge_base)


def _is_live(source: Any) -> bool:
    kind = getattr(source, "type", None)
    return str(getattr(kind, "value", kind)) == TYPE


def _all_sources(context: ServiceContext) -> list[Any]:
    key = cache_key.of(context.state)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < SOURCES_TTL_SECONDS:
            return cached[1]
    found = {s.name: s for s in context.config.sources if _is_live(s)}
    rows = context.state.rows(
        "SELECT s.name, s.enabled, s.config_json FROM sources s WHERE s.type=? "
        "AND NOT EXISTS (SELECT 1 FROM removed_sources r WHERE r.source_id=s.id)",
        (TYPE,),
    )
    removed = {
        str(r["source_id"]) for r in context.state.rows("SELECT source_id FROM removed_sources", ())
    }
    for name in [n for n in found if n in removed]:
        found.pop(name)
    for row in rows:
        try:
            found[row["name"]] = _source_config(json.loads(row["config_json"]))
        except Exception:
            continue
    sources = [s for s in found.values() if s.enabled]
    with _CACHE_LOCK:
        _CACHE[key] = (now, sources)
    return sources


def _source_config(payload: dict[str, Any]) -> Any:
    from pheasant.config.schema import PheasantConfig

    return PheasantConfig.model_validate({"sources": [payload]}).sources[0]


def sources(context: ServiceContext, kb_id: str | None = None) -> list[Any]:
    from pheasant.registry.kb_names import owner_of

    configured = context.config.knowledge_base_id
    kb = kb_id or configured
    return [s for s in _all_sources(context) if owner_of(s.name, configured) == kb]


def derive_key(name: str) -> str:
    from pheasant.registry.kb_names import local_name

    key = re.sub(r"[^a-z0-9_-]+", "-", local_name(name).lower()).strip("-_")
    if not key or not key[0].isalpha():
        key = f"src-{key}" if key else "src"
    return key


def key_of(source: Any) -> str:
    return (client.settings_of(source).key or derive_key(source.name)).lower()


def _by_key(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    return {key_of(source): source for source in sources(context, kb_id)}


def _find(context: ServiceContext, kb_id: str, name: str) -> Any:
    from pheasant.registry.kb_names import local_name, qualify

    wanted = str(name or "").lstrip("@").strip()
    qualified = qualify(kb_id, wanted, context.config.knowledge_base_id)
    for source in sources(context, kb_id):
        if source.name in {wanted, qualified} or local_name(source.name) == wanted:
            return source
    found = _by_key(context, kb_id).get(wanted.lower())
    if found is None:
        raise SourceNotFound(wanted)
    return found


def _endpoint_shown(endpoint: str | None) -> str | None:
    if not endpoint:
        return None
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def brief(context: ServiceContext, source: Any) -> dict[str, Any]:
    from pheasant.registry.kb_names import local_name

    live = client.settings_of(source)
    row = {
        "name": local_name(source.name),
        "key": f"@{key_of(source)}",
        "adapter": client.adapter_of(source),
        "mode": live.mode,
        "endpoint": _endpoint_shown(client.endpoint_of(source)),
        "connection": source.connector.connection,
        "description": source.description,
    }
    if row["adapter"] == "a2a":
        from pheasant.services import a2a_sources

        row["agent"] = a2a_sources.card_state(context, source)
    return row


def list_all(context: ServiceContext, kb_id: str | None = None) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb = context.knowledge_base(kb_id)
    current = settings(context)
    rows = []
    for source in sources(context, kb):
        row = brief(context, source)
        row["calls"] = audit.summary(context.state, kb, source.name)
        rows.append(row)
    return {
        "enabled": current.enabled,
        "default": current.default,
        "sources": rows,
    }


def describe(context: ServiceContext, name: str, kb_id: str | None = None) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb = context.knowledge_base(kb_id)
    source = _find(context, kb, name)
    row = brief(context, source)
    row["kept"] = [
        {k: item[k] for k in ("item_id", "title", "url", "kept_by", "kept_at") if k in item}
        for item in keep.kept(context.state, source.name)
    ]
    row["calls"] = audit.summary(context.state, kb, source.name)
    row["recent_calls"] = audit.recent(context.state, kb, source.name, limit=10)
    return row


def describe_block(context: ServiceContext, kb_id: str, source_name: str) -> dict | None:
    try:
        source = _find(context, kb_id, source_name)
    except SourceNotFound:
        return None
    row = brief(context, source)
    row["kept"] = len(keep.kept(context.state, source.name))
    row["calls"] = audit.summary(context.state, kb_id, source.name)
    return row


def test(
    context: ServiceContext, name: str, query: str | None = None, kb_id: str | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb = context.knowledge_base(kb_id)
    source = _find(context, kb, name)
    result = _probe(source, settings(context))
    if query:
        live = LiveQuery([source], settings(context), context.state, context.config)
        result["hits"], result["report"] = live.run(query, settings(context).max_results)
    return result


def _probe(source: Any, current: LiveSearchSettings) -> dict[str, Any]:
    from pheasant.federation import policy

    timeout = float(client.settings_of(source).timeout_seconds or current.timeout_seconds) * 4
    adapter = client.adapter_of(source)
    if adapter == "a2a":
        from pheasant.services import a2a_sources

        return a2a_sources.probe(source, timeout)
    if adapter == "api_search":
        return {"adapter": adapter, "reachable": True, "search_tool": "GET", "tools": []}
    try:
        tools = client.list_tools(source, timeout)
        searching = search_tool(source, timeout)
        fetching = fetch_tool(source, timeout)
    except client.LiveCallFailed as exc:
        raise LiveSourceUnavailable(source.name, str(exc)) from exc
    allow = client.settings_of(source).tools
    return {
        "adapter": adapter,
        "reachable": True,
        "search_tool": searching["name"] if searching else None,
        "fetch_tool": fetching["name"] if fetching else None,
        "tools": [
            {
                "name": tool["name"],
                "allowed": policy.allowed(tool["name"], tool.get("annotations"), allow),
                "writes": policy.is_write(tool["name"], tool.get("annotations")),
            }
            for tool in tools
        ],
    }


def register(
    context: ServiceContext,
    *,
    name: str,
    endpoint: str,
    kb_id: str | None = None,
    key: str | None = None,
    connection: str | None = None,
    description: str | None = None,
    live: dict[str, Any] | None = None,
    probe: bool = True,
) -> dict[str, Any]:
    from pheasant.assistant import keywords
    from pheasant.config.schema import PLACEHOLDER_SOURCE_PATH
    from pheasant.registry.kb_names import qualify
    from pheasant.registry.source_registry import SourceRegistry

    require_permission("sources.manage")
    kb = context.knowledge_base(kb_id)
    pack_follow.require_editable(context, kb)
    name = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,79}", name):
        raise InvalidRequest(
            "a live source's name is letters, digits, '-', '_' or '.', starting with a "
            "letter or digit"
        )
    try:
        client.check_endpoint(str(endpoint or ""))
    except client.LiveCallFailed as exc:
        raise InvalidRequest(str(exc)) from exc
    options = dict(live or {})
    unknown = sorted(set(options) - {f.name for f in fields(LiveSourceSettings)} - {"key"})
    if unknown:
        raise InvalidRequest(f"unknown live setting(s): {', '.join(unknown)}")
    if options.get("adapter", "auto") not in ADAPTERS:
        raise InvalidRequest(f"live.adapter is one of {', '.join(ADAPTERS)}")
    if options.get("mode", "keep_cited") not in MODES:
        raise InvalidRequest(f"live.mode is one of {', '.join(MODES)}")
    qualified = qualify(kb, name, context.config.knowledge_base_id)
    existing = context.state.get_source(qualified)
    if existing and existing.get("type") != TYPE and not context.state.source_removed(qualified):
        raise InvalidRequest(
            f"{name} is already a {existing.get('type')} source; pick another name"
        )
    chosen = str(key or options.pop("key", None) or derive_key(name)).lstrip("@").lower()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", chosen):
        raise InvalidRequest("an @key is a letter, then letters, digits, '-' or '_'")
    if keywords.known(chosen):
        raise LiveKeyTaken(chosen, "a keyword")
    holder = _by_key(context, kb).get(chosen)
    if holder is not None and holder.name != qualified:
        raise LiveKeyTaken(chosen, f"the key of {holder.name}")
    options["key"] = chosen
    source = _source_config(
        {
            "name": qualified,
            "type": TYPE,
            "path": PLACEHOLDER_SOURCE_PATH,
            "description": description,
            "include": ["**/*"],
            "connector": {"api_endpoint": endpoint, "connection": connection},
            "live": options,
        }
    )
    agent = client.adapter_of(source) == "a2a"
    probed = _probe(source, settings(context)) if probe and not agent else None
    if probed is not None and not probed.get("search_tool"):
        raise InvalidRequest(
            f"{endpoint} offers no read tool that searches; name one with live.search_tool"
        )
    if client.adapter_of(source) == "a2a":
        from pheasant.services import a2a_sources

        checked = a2a_sources.admit(context, kb, source)
        source.description = description or checked["about"]
    SourceRegistry(context.config, context.state).register_source(source)
    context.config.sources[:] = [s for s in context.config.sources if s.name != qualified]
    context.config.sources.append(source)
    invalidate()
    answer = brief(context, source)
    answer["registered"] = True
    if probed is not None:
        answer["probe"] = probed
    return answer


def keep_item(
    context: ServiceContext,
    name: str,
    item_id: str,
    *,
    kb_id: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    from pheasant.services.archive import _indexing

    require_permission("sources.manage")
    kb = context.knowledge_base(kb_id)
    source = _find(context, kb, name)
    mode = client.settings_of(source).mode
    if mode == "live":
        raise InvalidRequest(
            f"{source.name} keeps nothing (mode live); register it with mode keep_cited"
        )
    try:
        item = keep.fetch(context.state, context.config, source, str(item_id))
    except client.LiveCallFailed as exc:
        from pheasant.services import a2a_sources

        raise a2a_sources.refusal(source, exc) from exc
    keep.store(context.state, kb, source.name, item, actor, refresh=mode == "sync_selected")
    sync = _indexing(context).start_sync(source.name)
    return {
        "kept": {k: item.get(k) for k in ("item_id", "title", "url")},
        "relative_path": keep.relative_path(item["item_id"], item.get("title") or ""),
        "source": source.name,
        "sync": sync,
    }


def forget_item(
    context: ServiceContext, name: str, item_id: str, *, kb_id: str | None = None
) -> dict[str, Any]:
    from pheasant.services.archive import _indexing

    require_permission("sources.manage")
    kb = context.knowledge_base(kb_id)
    source = _find(context, kb, name)
    if not keep.forget(context.state, source.name, str(item_id)):
        raise InvalidRequest(f"{source.name} keeps no item {item_id}")
    return {"forgotten": str(item_id), "sync": _indexing(context).start_sync(source.name)}


def keyed(context: ServiceContext, kb_id: str, text: str) -> tuple[str, list[Any], str | None]:
    from pheasant.assistant import keywords

    remaining = text or ""
    if "@" not in remaining:
        return remaining, [], None
    by_key = _by_key(context, kb_id)
    kept: list[str] = []
    chosen: list[Any] = []
    switch: str | None = None
    while True:
        matched = _LEADING.match(remaining)
        if not matched:
            break
        word = matched.group("name").lower()
        if word in by_key:
            if by_key[word] not in chosen:
                chosen.append(by_key[word])
        elif word in {"live", "nolive"}:
            switch = "include" if word == "live" else "exclude"
        elif keywords.known(word) and word != keywords.INVENTORY_KEYWORD:
            kept.append(matched.group(0).strip())
        else:
            break
        remaining = remaining[matched.end() :]
    if not chosen and switch is None:
        return text, [], None
    head = " ".join(kept)
    return (f"{head} {remaining}".strip() if head else remaining.strip()), chosen, switch


def plan(
    context: ServiceContext,
    kb_id: str,
    live: str | None,
    *,
    source_name: str | None = None,
    source_names: list[str] | None = None,
    exclude_sources: list[str] | None = None,
    scoped: bool = False,
    keyed_sources: list[Any] | None = None,
) -> LiveQuery | None:
    if live is not None and live not in LIVE_MODES:
        raise InvalidRequest(f"live is one of {', '.join(LIVE_MODES)}")
    asked = bool(keyed_sources) or live == "only"
    if time_travel.bound() is not None:
        if asked:
            raise InvalidRequest(
                "as_of cannot be combined with a live source: another system answers as of now"
            )
        return None
    available = sources(context, kb_id)
    if not available and not asked:
        return None
    current = settings(context)
    if not current.enabled:
        if asked:
            raise LiveSourcesOff()
        return None
    if (live == "exclude" or scoped) and not keyed_sources:
        return None
    from pheasant.registry.kb_names import local_name

    if keyed_sources:
        chosen = list(keyed_sources)
    elif source_name or source_names:
        names = {n for n in [source_name, *(source_names or [])] if n}
        chosen = [s for s in available if s.name in names or local_name(s.name) in names]
    elif live in ("include", "only") or (live is None and current.default == "include"):
        chosen = list(available)
    else:
        chosen = []
    excluded = set(exclude_sources or [])
    chosen = [s for s in chosen if s.name not in excluded and local_name(s.name) not in excluded]
    if not chosen and live != "only":
        return None
    query = LiveQuery(chosen, current, context.state, context.config, local=live != "only")
    query.patient = bool(keyed_sources)
    return query


def for_answer(
    context: ServiceContext,
    kb_id: str,
    request: Any,
    question: str,
    source_name: str | None,
    source_names: list[str] | None,
    exclude_sources: list[str] | None,
) -> tuple[str, str | None, list[str] | None, LiveQuery | None]:
    question, keyed_sources, switch = keyed(context, kb_id, question)
    if keyed_sources:
        source_names = [source.name for source in keyed_sources]
        source_name = source_names[0] if len(source_names) == 1 else None
    query = plan(
        context,
        kb_id,
        switch or getattr(request, "live", None),
        source_name=source_name,
        source_names=source_names,
        exclude_sources=exclude_sources,
        scoped=bool(getattr(request, "path_prefix", None)),
        keyed_sources=keyed_sources,
    )
    if query is not None:
        query.pace(answer_depth(request, question))
        query.question = question
    from pheasant.services import agentic_web

    return (
        question,
        source_name,
        source_names,
        agentic_web.attach(context, request, question, query),
    )


def answer_depth(request: Any, question: str) -> str:
    from pheasant.assistant.routing import classify_depth

    options = getattr(request, "options", None) or {}
    pinned = getattr(request, "depth", None) or options.get("depth")
    depth, _, _ = classify_depth(question, pinned)
    return depth if depth in ("short", "medium", "long") else "long"


def report(payload: dict[str, Any], query: LiveQuery | None) -> None:
    from pheasant.assistant.chat import NOTHING_FOUND

    summary = query.summary() if query is not None else None
    if summary is not None and isinstance(payload, dict):
        payload["live"] = summary
        asked = summary.get("questions")
        if asked and payload.get("answer") == NOTHING_FOUND:
            names = ", ".join(str(question["agent"]) for question in asked)
            payload["answer"] = f"{names} needs something from you before it can answer."


def keyword_rows(context: ServiceContext, kb_id: str | None = None) -> list[dict[str, Any]]:
    if not settings(context).enabled:
        return []
    from pheasant.registry.kb_names import local_name

    rows = []
    for source in sources(context, context.knowledge_base(kb_id)):
        key = key_of(source)
        rows.append(
            {
                "keyword": f"@{key}",
                "aliases": [],
                "kind": "live_source",
                "group": "Live sources",
                "summary": f"Search {local_name(source.name)} live, and what was kept from it.",
                "example": f"@{key} what changed this week",
                "anywhere": False,
            }
        )
    return rows


def for_search(context: ServiceContext, kb_id: str, request: Any) -> tuple[Any, Any]:
    query, keyed_sources, switch = keyed(context, kb_id, request.query)
    if keyed_sources or switch:
        names = [source.name for source in keyed_sources]
        request = replace(
            request,
            query=query,
            live=switch or request.live,
            **(
                {"source_name": names[0] if len(names) == 1 else None, "source_names": names}
                if names
                else {}
            ),
        )
    return request, plan(
        context,
        kb_id,
        request.live,
        source_name=request.source_name,
        source_names=request.source_names,
        exclude_sources=request.exclude_sources,
        scoped=bool(request.section or request.path_prefix),
        keyed_sources=keyed_sources,
    )
