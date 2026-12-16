"""Recoverable Graph drive-delta acquisition, kept separate from publication.

This collector is not wired to source sync or notifications. A caller must
durably store each stage and only publish the returned snapshot/cursor after
the corresponding index and permission changes are committed.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from pheasant.connectors import graph_client as graph


def collect(
    token: str,
    drive_id: str,
    committed: dict[str, Any] | None,
    stage: dict[str, Any] | None,
    save_stage: Callable[[dict[str, Any] | None], None],
) -> dict[str, Any]:
    """Collect a drive's pages without changing its committed cursor or snapshot.

    ``save_stage`` persists the complete candidate after each page. The caller
    atomically promotes the result only after applying its content and ACLs.
    Exceptions leave the committed value untouched and never imply deletion.
    """
    if not drive_id:
        raise ValueError("drive id required")
    initial = f"{graph.GRAPH}/drives/{quote(drive_id, safe='')}/root/delta"
    base = deepcopy(committed or {})
    current = (
        deepcopy(stage)
        if stage
        and stage.get("drive_id") == drive_id
        and stage.get("base_link") == base.get("delta_link")
        else None
    )
    if current is None:
        current = {
            "drive_id": drive_id,
            "base_link": base.get("delta_link"),
            "next": base.get("delta_link") or initial,
            "items": deepcopy(base.get("items") or {}),
            "reset": not bool(base.get("delta_link")),
        }
    if current.get("complete"):
        return {
            "drive_id": drive_id,
            "delta_link": graph.graph_url(current["next"]),
            "items": current["items"],
            "requires_reconcile": bool(current.get("folder_changed")),
            "checked_at": current.get("checked_at"),
        }
    while True:
        url = graph.graph_url(str(current["next"]))
        try:
            page = graph.request("GET", url, token)
        except graph.GraphError as exc:
            if exc.status != 410 or current.get("reset"):
                raise
            current = {
                "drive_id": drive_id,
                "base_link": base.get("delta_link"),
                "next": initial,
                "items": {},
                "reset": True,
            }
            save_stage(deepcopy(current))
            continue
        if not isinstance(page, dict) or not isinstance(page.get("value"), list):
            raise ValueError("invalid Graph delta page")
        next_url, delta_url = page.get("@odata.nextLink"), page.get("@odata.deltaLink")
        if bool(next_url) == bool(delta_url):
            raise ValueError("delta page must have exactly one continuation")
        continuation = graph.graph_url(str(next_url or delta_url))
        for item in page["value"]:
            if not isinstance(item, dict) or not item.get("id"):
                raise ValueError("delta item lacks id")
            item_id = str(item["id"])
            old = current["items"].get(item_id, {})
            if not current["reset"] and ("folder" in item or "folder" in old):
                current["folder_changed"] = True
            if "deleted" in item:
                current["items"].pop(item_id, None)
            else:
                # Keep the whole item: a permission-only event must be visible
                # to the consumer even if the content version did not change.
                current["items"][item_id] = {**old, **item}
        current["next"] = continuation
        current["checked_at"] = datetime.now(UTC).isoformat()
        current["complete"] = bool(delta_url)
        save_stage(deepcopy(current))
        if delta_url:
            return {
                "drive_id": drive_id,
                "delta_link": continuation,
                "items": current["items"],
                "requires_reconcile": bool(current.get("folder_changed")),
                "checked_at": current["checked_at"],
            }
