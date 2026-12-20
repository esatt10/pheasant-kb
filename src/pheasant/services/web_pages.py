from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

from pheasant.ingestion.media import PAGE_SUFFIX, is_fetched_page, media_store_for_config
from pheasant.services import ServiceContext
from pheasant.services.errors import DocumentNotFound, InvalidRequest


def page_snapshot(context: ServiceContext, request: Any) -> dict[str, Any]:
    from pheasant.services.source_browser import _resolve

    context.knowledge_base(request.knowledge_base)
    row = _resolve(context, request.path, request.source_name, request)
    relative = str(row["relative_path"] or "")
    if not is_fetched_page(row["path"], relative, row["mime_type"]):
        raise InvalidRequest(f"{relative} is not a fetched web page")
    from pheasant.services.content_guard import refuse_masked

    refuse_masked(context, row, "its page")
    stored = snapshot_path(context, row)
    if stored is None:
        raise DocumentNotFound(f"{relative} (no snapshot of the page is held here)")
    return {
        "content": stored.read_bytes(),
        "url": str(row["path"]),
        "sha256": row["sha256"],
        "name": PurePosixPath(relative).name,
    }


def snapshot_path(context: ServiceContext, row: Any) -> Path | None:
    from pheasant.services.content_guard import guard_masked

    if guard_masked(context, str(row["id"])):
        return None

    store = media_store_for_config(context.config)
    stored = store.path_for(str(row["sha256"] or ""), PAGE_SUFFIX)
    try:
        return stored if stored is not None and stored.is_file() else None
    except OSError:
        return None
