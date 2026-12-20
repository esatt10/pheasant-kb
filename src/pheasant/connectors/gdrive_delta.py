"""Recoverable Google Drive Changes API delta collector.

Stages each page durably via ``save_stage`` and returns a complete candidate
snapshot without mutating the committed cursor. The caller promotes
``changes_page_token`` only after the source sync commits cleanly.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

DEFAULT_PAGE_SIZE = 100
CHANGE_FIELDS = (
    "nextPageToken,newStartPageToken,"
    "changes(fileId,removed,time,file(id,name,mimeType,modifiedTime,createdTime,"
    "md5Checksum,shared,trashed,owners(emailAddress,displayName),"
    "lastModifyingUser(emailAddress,displayName),"
    "permissions(type,emailAddress,domain,role,deleted),webViewLink))"
)


def collect(
    request_fn: Callable[[str, str, int], Any],
    base_url: str,
    token: str,
    timeout: int,
    committed: dict[str, Any] | None,
    stage: dict[str, Any] | None,
    save_stage: Callable[[dict[str, Any] | None], None],
) -> dict[str, Any]:
    """Advance Drive's changes feed from ``committed.page_token`` into a staged view.

    Returns ``{"requires_reconcile": True}`` when no prior committed token exists
    or when Drive reports an invalid/expired token, so the caller can perform a
    complete ``/files`` walk and record a fresh ``startPageToken``.
    """
    base = deepcopy(committed or {})
    page_token = base.get("page_token")
    if not page_token:
        start = request_fn(f"{base_url}/changes/startPageToken", token, timeout)
        fresh = str((start or {}).get("startPageToken") or "")
        return {
            "page_token": fresh or None,
            "files": {},
            "requires_reconcile": True,
            "checked_at": datetime.now(UTC).isoformat(),
        }

    current = (
        deepcopy(stage)
        if stage and stage.get("base_token") == page_token and stage.get("next_token")
        else {
            "base_token": page_token,
            "next_token": page_token,
            "files": deepcopy(base.get("files") or {}),
        }
    )
    if current.get("complete") and current.get("new_start_token"):
        return {
            "page_token": str(current["new_start_token"]),
            "files": current["files"],
            "requires_reconcile": False,
            "checked_at": current.get("checked_at") or datetime.now(UTC).isoformat(),
        }

    while True:
        params = {
            "pageToken": str(current["next_token"]),
            "pageSize": DEFAULT_PAGE_SIZE,
            "fields": CHANGE_FIELDS,
            "includeRemoved": "true",
            "restrictToMyDrive": "false",
        }
        page = request_fn(f"{base_url}/changes?{urlencode(params)}", token, timeout)
        if not isinstance(page, dict) or not isinstance(page.get("changes"), list):
            return {
                "page_token": None,
                "files": {},
                "requires_reconcile": True,
                "checked_at": datetime.now(UTC).isoformat(),
            }
        for entry in page["changes"]:
            if not isinstance(entry, dict):
                continue
            file_id = str(entry.get("fileId") or (entry.get("file") or {}).get("id") or "")
            if not file_id:
                continue
            file_obj = entry.get("file")
            if entry.get("removed") or not isinstance(file_obj, dict) or file_obj.get("trashed"):
                current["files"].pop(file_id, None)
            else:
                current["files"][file_id] = file_obj
        current["checked_at"] = datetime.now(UTC).isoformat()
        next_page = page.get("nextPageToken")
        new_start = page.get("newStartPageToken")
        if next_page:
            current["next_token"] = str(next_page)
            save_stage(deepcopy(current))
            continue
        if new_start:
            current["new_start_token"] = str(new_start)
            current["complete"] = True
            save_stage(deepcopy(current))
            return {
                "page_token": str(new_start),
                "files": current["files"],
                "requires_reconcile": False,
                "checked_at": current["checked_at"],
            }
        return {
            "page_token": None,
            "files": {},
            "requires_reconcile": True,
            "checked_at": current["checked_at"],
        }


def fetch_start_token(
    request_fn: Callable[[str, str, int], Any], base_url: str, token: str, timeout: int
) -> str | None:
    """Read Drive's current startPageToken before/after a full walk."""
    try:
        payload = request_fn(f"{base_url}/changes/startPageToken", token, timeout)
    except Exception:  # noqa: BLE001 - delta cursor is an optimization over full walk
        return None
    value = str((payload or {}).get("startPageToken") or "").strip()
    return value or None
