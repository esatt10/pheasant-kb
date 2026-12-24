from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from pheasant.drafts import FORMATS
from pheasant.drafts.view import export_view
from pheasant.services import ServiceContext
from pheasant.services import draft_evidence as evidence
from pheasant.services import draft_store as store
from pheasant.services.errors import InvalidRequest

EXPORT_FORMATS = (*FORMATS, "markdown", "zip")
INDEX_FILE = "README.md"


def is_draft(record: dict[str, Any]) -> bool:
    return record.get("kind") == store.KIND and "draft" in (record.get("payload") or {})


def saved_view(record: dict[str, Any]) -> dict[str, Any] | None:
    packed = ((record.get("payload") or {}).get("saved") or {}).get("view")
    return store.unpack(packed) if packed else None


def file_names(record: dict[str, Any]) -> list[str]:
    from pheasant.drafts.build import file_name

    if not (record.get("payload") or {}).get("saved"):
        return []
    return [INDEX_FILE, *(file_name(kind) for kind in FORMATS)]


def index_page(record: dict[str, Any]) -> str:
    from pheasant.drafts.text import evidence_page

    view = saved_view(record)
    if view is None:
        return ""
    saved_at = str(record["payload"]["saved"]["at"])
    return evidence_page(view, owner=record.get("owner"), saved_at=saved_at)


def source_files(record: dict[str, Any]) -> list[tuple[str, str | bytes]]:
    from pheasant.drafts.build import build_all, file_name

    view = saved_view(record)
    if view is None:
        return []
    return [
        (INDEX_FILE, index_page(record)),
        *(
            (file_name(made["format"]), made["content"])
            for made in build_all(view)
            if made["content"] is not None
        ),
    ]


def describe(view: dict[str, Any]) -> list[dict[str, Any]]:
    from pheasant.drafts.build import MEDIA_TYPES, build_all, file_name

    return [
        {
            "format": made["format"],
            "name": file_name(made["format"]),
            "media_type": MEDIA_TYPES[made["format"]],
            **(
                {
                    "sha256": hashlib.sha256(made["content"]).hexdigest(),
                    "bytes": len(made["content"]),
                }
                if made["content"] is not None
                else {"error": made["error"]}
            ),
        }
        for made in build_all(view)
    ]


def current_view(
    record: dict[str, Any], readable: Callable[[dict[str, Any]], bool] | None
) -> dict[str, Any]:
    return export_view(store.document_of(record), readable=readable)


def export(
    context: ServiceContext,
    record: dict[str, Any],
    principal: str | None,
    format: str = "html",  # noqa: A002 - the public parameter's name
) -> Any:
    from pheasant.drafts.build import MEDIA_TYPES, build, build_all, bundle
    from pheasant.services.artifact_render import slug
    from pheasant.services.artifact_views import Rendered

    wanted = "md" if format == "markdown" else format
    if wanted not in EXPORT_FORMATS:
        raise InvalidRequest(f"a draft exports as {', '.join(EXPORT_FORMATS)}")
    view = current_view(record, evidence.readable_by(context, principal))
    name = slug(record["title"])
    if wanted == "zip":
        made = [(f"{name}.{m['format']}", m["content"]) for m in build_all(view) if m["content"]]
        return Rendered(bundle(made), "application/zip", f"{name}.zip")
    try:
        content = build(view, wanted)
    except Exception as exc:
        raise InvalidRequest(f"the {wanted} file could not be built: {str(exc)[:200]}") from exc
    return Rendered(content, MEDIA_TYPES[wanted], f"{name}.{wanted}")


def page(
    context: ServiceContext, record: dict[str, Any], principal: str | None, theme: str | None
) -> str:
    from pheasant.drafts.page import html_page

    view = current_view(record, evidence.readable_by(context, principal))
    return html_page(view, mode=theme)
