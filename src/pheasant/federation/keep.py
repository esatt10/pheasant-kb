"""Keeping a live result: one item fetched whole and indexed like any document.

A kept item is a ``live_kept_items`` row; the source's connector
(``federation/connector.py``) lists those rows, so an incremental sync indexes
what was kept and a removed row leaves the index on the next sync. In
``sync_selected`` mode a sync re-fetches each kept item first, so it stays
current; in ``keep_cited`` mode it keeps the text it was kept with.
"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.federation import audit, client, policy, telemetry
from pheasant.federation.hits import item_text, items_of, kept_path, to_hit

relative_path = kept_path


def fetch(state: Any, config: Any, source: Any, item_id: str) -> dict[str, Any]:
    """The item whole: ``{item_id, title, url, content}``, read with the source's
    fetch tool, else found again by its id with its search tool."""

    from pheasant.federation.arm import fetch_tool, search_arguments, search_tool
    from pheasant.telemetry.spans import span

    timeout = (
        float(client.settings_of(source).timeout_seconds or config.search.live.timeout_seconds) * 4
    )
    started = time.monotonic()
    outcome, error, tool_name, found = "ok", None, None, None
    with span(
        "pheasant.live.call",
        kind="CLIENT",
        attributes={"pheasant.live.source": source.name, "pheasant.live.action": "fetch"},
    ):
        trace_id, span_id = telemetry.ids()
        try:
            if client.adapter_of(source) == "mcp":
                tool = fetch_tool(source, timeout)
                if tool is not None:
                    tool_name = tool["name"]
                    result = client.call_tool(
                        source, tool_name, {policy.id_argument(tool): item_id}, timeout
                    )
                    items = items_of(result)
                    found = items[0] if items else result
                else:
                    tool = search_tool(source, timeout)
                    if tool is None:
                        raise client.LiveCallFailed("no read tool", outcome="no_search_tool")
                    tool_name = tool["name"]
                    result = client.call_tool(
                        source,
                        tool_name,
                        search_arguments(tool, item_id, 10, client.settings_of(source).arguments),
                        timeout,
                    )
                    found = _matching(source.name, items_of(result), item_id)
            else:
                tool_name = "GET"
                found = _matching(
                    source.name,
                    items_of(
                        client.api_search(source, item_id, timeout),
                        getattr(source.connector, "api_items_field", None),
                    ),
                    item_id,
                )
            if found is None:
                raise client.LiveCallFailed(f"{item_id} was not found", outcome="empty")
        except client.LiveCallFailed as exc:
            outcome, error = exc.outcome, str(exc)
    seconds = time.monotonic() - started
    telemetry.record(source.name, outcome, seconds)
    audit.record(
        state,
        config,
        source=source.name,
        action="fetch",
        tool=tool_name,
        outcome=outcome,
        results=1 if found is not None else 0,
        duration_ms=seconds * 1000,
        error=error,
        query=item_id,
        trace_id=trace_id,
        span_id=span_id,
    )
    if found is None:
        raise client.LiveCallFailed(error or "not found", outcome=outcome)
    hit = to_hit(
        source.name, found, 0, content_field=getattr(source.connector, "api_content_field", None)
    )
    return {
        "item_id": item_id,
        "title": hit["title"],
        "url": hit["url"],
        "content": item_text(found, getattr(source.connector, "api_content_field", None)),
    }


def _matching(source: str, items: list[Any], item_id: str) -> Any:
    for item in items:
        if to_hit(source, item, 0)["item_id"] == item_id:
            return item
    return items[0] if len(items) == 1 else None


def store(
    state: Any, kb_id: str, source: str, item: dict[str, Any], kept_by: str | None, *, refresh: bool
) -> dict[str, Any]:
    content = str(item.get("content") or "")
    now = datetime.now(UTC).isoformat(timespec="seconds")
    row = (
        kb_id,
        source,
        str(item["item_id"]),
        str(item.get("title") or item["item_id"]),
        item.get("url"),
        content,
        hashlib.sha256(content.encode()).hexdigest(),
        1 if refresh else 0,
        kept_by,
        now,
    )
    state.execute(
        "INSERT INTO live_kept_items(kb_id, source_name, item_id, title, url, content, sha256, "
        "refresh, kept_by, kept_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id, source_name, item_id) DO UPDATE SET title=excluded.title, "
        "url=excluded.url, content=excluded.content, sha256=excluded.sha256, "
        "refresh=excluded.refresh, kept_by=excluded.kept_by, kept_at=excluded.kept_at",
        row,
    )
    return {
        "item_id": row[2],
        "title": row[3],
        "url": row[4],
        "relative_path": relative_path(row[2], row[3]),
        "kept_at": now,
    }


def kept(state: Any, source: str) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT item_id, title, url, content, sha256, refresh, kept_by, kept_at "
        "FROM live_kept_items WHERE source_name=? ORDER BY kept_at, item_id",
        (source,),
    )
    return [dict(row) for row in rows]


def forget(state: Any, source: str, item_id: str) -> bool:
    before = kept(state, source)
    state.execute(
        "DELETE FROM live_kept_items WHERE source_name=? AND item_id=?", (source, item_id)
    )
    return any(row["item_id"] == item_id for row in before)


def forget_source(state: Any, source: str) -> None:
    state.execute("DELETE FROM live_kept_items WHERE source_name=?", (source,))
