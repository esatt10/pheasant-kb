"""What the knowledge base holds, over HTTP: its overview, its documents, one
source, one document, and the links between documents.

Browsing a source as folders and reading one file for a viewer
(`services.source_browser`), and exporting a whole source as one file
(`services.source_export`), live here too: they are the same plane, the
knowledge base described rather than searched.

One router per plane, as `api/app.py`'s ceiling comment asks. Every handler
parses a request, calls `services.inventory`, `services.inventory_detail` or
`services.source_browser`, and returns its answer. The MCP inventory tools
call the same functions, and so does the assistant when a chat question is
about the knowledge base itself.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from pheasant.services import (
    entities,
    inventory,
    inventory_detail,
    quality,
    source_browser,
    source_export,
    web_pages,
)


def ranged_bytes(
    content: bytes,
    *,
    media_type: str,
    headers: dict[str, str],
    range_header: str | None,
    if_range: str | None,
) -> Response:
    """``content`` whole (200) or one ``bytes=`` range of it (206), as
    ``FileResponse`` answers for a file. Several ranges, or an ``If-Range``
    naming another version, get the whole body: always correct, if larger.
    """

    size = len(content)
    headers = {**headers, "Accept-Ranges": "bytes"}
    spec = (range_header or "").strip().lower()
    if (
        not spec.startswith("bytes=")
        or "," in spec
        or (if_range and if_range != headers.get("ETag"))
    ):
        return Response(content, media_type=media_type, headers=headers)
    first, _, last = spec[len("bytes=") :].strip().partition("-")
    try:
        if first:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        else:
            start, end = max(0, size - int(last)), size - 1
    except ValueError:
        return Response(content, media_type=media_type, headers=headers)
    if start > end or start >= size:
        headers["Content-Range"] = f"bytes */{size}"
        return Response(b"", status_code=416, headers=headers)
    headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return Response(
        content[start : end + 1], status_code=206, media_type=media_type, headers=headers
    )


def register_inventory_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/knowledge-base/overview",
        description="Sources with their document counts, totals and file types.",
    )
    def knowledge_base_overview(
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """Sources with their document counts, totals and file types."""

        return inventory.overview(services, None, principal, principal_groups)

    @app.get(
        "/documents",
        description=(
            "The indexed documents, filtered and paged. ``extension`` and\n"
            "``exclude_document`` repeat."
        ),
    )
    def list_documents(  # noqa: PLR0913 - one parameter per filter
        source_name: str | None = None,
        extension: list[str] | None = Query(default=None),
        path_contains: str | None = None,
        order: str = "path",
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
        path_prefix: str | None = None,
        exclude_document: list[str] | None = Query(default=None),
    ) -> dict:
        """The indexed documents, filtered and paged. ``extension`` and
        ``exclude_document`` repeat."""

        return inventory.documents(
            services,
            inventory.DocumentsRequest(
                source_name=source_name,
                extensions=list(extension or []),
                path_contains=path_contains,
                order=order,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
                path_prefix=path_prefix,
                exclude_documents=list(exclude_document or []),
            ),
        )

    @app.get(
        "/sources/{source_name}/overview",
        description="One source in detail: what it holds and what it links to.",
    )
    def describe_source(
        source_name: str,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """One source in detail: what it holds and what it links to."""

        return inventory_detail.source(services, source_name, None, principal, principal_groups)

    @app.get(
        "/sources/{source_name}/export",
        response_model=None,
        description=(
            "Every document of one source (or of one folder in it) as one file.\n"
            "\n"
            "The JSON answer is MCP ``export_source``'s, paged by size. ``download=true``\n"
            "is this adapter's own difference, on purpose: the whole selection as one\n"
            "attachment (``source_export.export_source_file``), written to a temporary\n"
            "file and streamed, so ``curl -O`` and the UI get one archive holding the\n"
            "source's tree rather than parts each holding a slice of it. The paging\n"
            "headers stay, for a source past the one-file ceiling."
        ),
    )
    def export_source(  # noqa: PLR0913 - one argument per option
        source_name: str,
        format: str = "zip",  # noqa: A002 - the public query parameter's name
        offset: int = 0,
        include_chunks: bool = False,
        download: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
        path_prefix: str | None = None,
    ) -> Any:
        """Every document of one source (or of one folder in it) as one file.

        The JSON answer is MCP ``export_source``'s, paged by size. ``download=true``
        is this adapter's own difference, on purpose: the whole selection as one
        attachment (``source_export.export_source_file``), written to a temporary
        file and streamed, so ``curl -O`` and the UI get one archive holding the
        source's tree rather than parts each holding a slice of it. The paging
        headers stay, for a source past the one-file ceiling.
        """

        request = source_export.ExportRequest(
            source_name=source_name,
            format=format,
            offset=offset,
            include_chunks=include_chunks,
            principal=principal,
            principal_groups=principal_groups,
            path_prefix=path_prefix,
        )
        if not download:
            return source_export.export_source(services, request)
        handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - removed after it is sent
            prefix="pheasant-export-", suffix=f".{format}", delete=False
        )
        try:
            with handle:
                part = source_export.export_source_file(services, request, handle)
        except BaseException:
            Path(handle.name).unlink(missing_ok=True)
            raise
        headers = {
            "Content-Disposition": f'attachment; filename="{part["filename"]}"',
            "X-Pheasant-Documents": str(part["documents"]),
            "X-Pheasant-Total": str(part["total"]),
            "X-Pheasant-Has-More": "true" if part["has_more"] else "false",
        }
        if part["next_offset"] is not None:
            headers["X-Pheasant-Next-Offset"] = str(part["next_offset"])
        return FileResponse(
            handle.name,
            media_type=part["media_type"],
            headers=headers,
            background=BackgroundTask(Path(handle.name).unlink, missing_ok=True),
        )

    @app.get(
        "/documents/detail",
        description="One document in detail: outline, symbols, links in and out.",
    )
    def describe_document(
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """One document in detail: outline, symbols, links in and out."""

        return inventory_detail.document(
            services, path, source_name, None, principal, principal_groups
        )

    @app.get(
        "/entities",
        description="One entity's card: its names, sources and the documents mentioning it.",
    )
    def get_entity(
        id: str | None = None,  # noqa: A002 - the query parameter's name
        name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """One entity's card: its names, sources and the documents mentioning it."""

        return entities.card(
            services,
            entity_id=id,
            name=name,
            principal=principal,
            principal_groups=principal_groups,
        )

    @app.get(
        "/quality", description="The files flagged for cleanup, worst first, each with its reasons."
    )
    def quality_issues(  # noqa: PLR0913 - one argument per filter
        source_name: str | None = None,
        severity: str | None = None,
        code: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """The files flagged for cleanup, worst first, each with its reasons."""

        return quality.quality_issues(
            services,
            quality.QualityRequest(
                source_name=source_name,
                severity=severity,
                code=code,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    @app.get(
        "/documents/links",
        description="Links between documents, summarised and paged. ``edge_type`` repeats.",
    )
    def list_document_links(  # noqa: PLR0913 - one parameter per filter
        source_name: str | None = None,
        other_source: str | None = None,
        edge_type: list[str] | None = Query(default=None),
        cross_source_only: bool = False,
        document: str | None = None,
        direction: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """Links between documents, summarised and paged. ``edge_type`` repeats."""

        return inventory_detail.links(
            services,
            inventory_detail.LinksRequest(
                source_name=source_name,
                other_source=other_source,
                edge_types=list(edge_type or []),
                cross_source_only=cross_source_only,
                document=document,
                direction=direction,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    @app.get(
        "/documents/tree",
        description=(
            "One folder of a source: its sub-folders with counts, and its files.\n"
            "\n"
            "With no ``source_name``, the level above every source: the sources."
        ),
    )
    def browse_source(  # noqa: PLR0913 - one parameter per filter
        source_name: str | None = None,
        path: str = "",
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """One folder of a source: its sub-folders with counts, and its files.

        With no ``source_name``, the level above every source: the sources.
        """

        return source_browser.browse(
            services,
            source_browser.BrowseRequest(
                source_name=source_name,
                path=path,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    @app.get("/documents/content", description="One document's content, classified for a viewer.")
    def read_document(
        path: str,
        source_name: str | None = None,
        chunk_id: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        """One document's content, classified for a viewer."""

        return source_browser.read_document(
            services,
            source_browser.ReadRequest(
                path=path,
                source_name=source_name,
                chunk_id=chunk_id,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    @app.get(
        "/documents/raw",
        description=(
            "A binary document's original bytes, for a browser's own viewer.\n"
            "\n"
            "HTTP only, on purpose: a PDF viewer, an ``<img>`` and an ``<audio>``\n"
            "element read bytes, and an agent reads the extracted text through\n"
            "``read_document`` instead. Served inline with ``nosniff`` so a browser\n"
            "renders it as the type pheasant indexed and nothing else; the UI\n"
            "fetches it with its token and hands the viewer an object URL."
        ),
    )
    def raw_document(
        request: Request,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> Response:
        """A binary document's original bytes, for a browser's own viewer.

        HTTP only, on purpose: a PDF viewer, an ``<img>`` and an ``<audio>``
        element read bytes, and an agent reads the extracted text through
        ``read_document`` instead. Served inline with ``nosniff`` so a browser
        renders it as the type pheasant indexed and nothing else; the UI
        fetches it with its token and hands the viewer an object URL.
        """

        found = source_browser.raw_document(
            services,
            source_browser.ReadRequest(
                path=path,
                source_name=source_name,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )
        headers = {
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
            "ETag": f'"{found["sha256"]}"',
        }
        if found["content"] is not None:
            # A member of an indexed ZIP archive: inflated, not a file to
            # stream, and served by range like one, because pdf.js reads a
            # long PDF a few ranges at a time instead of all of it.
            return ranged_bytes(
                found["content"],
                media_type=found["mime_type"],
                headers=headers,
                range_header=request.headers.get("range"),
                if_range=request.headers.get("if-range"),
            )
        return FileResponse(found["path"], media_type=found["mime_type"], headers=headers)

    @app.get(
        "/documents/page",
        description=(
            "A fetched web page's HTML as it was indexed, for the viewer's frame.\n"
            "\n"
            "HTTP only, like ``/documents/raw``: it exists so a person can set the\n"
            "page beside the text extracted from it, and an agent reads that text\n"
            "through ``read_document``. It is somebody else's markup served from\n"
            "this origin, so it can never run here: ``Content-Security-Policy:\n"
            "sandbox`` gives a direct navigation an opaque origin with no scripts,\n"
            "and ``attachment`` makes that navigation a download in the first place.\n"
            "The UI fetches the text and draws it in a frame that runs nothing."
        ),
    )
    def page_snapshot(
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> Response:
        """A fetched web page's HTML as it was indexed, for the viewer's frame.

        HTTP only, like ``/documents/raw``: it exists so a person can set the
        page beside the text extracted from it, and an agent reads that text
        through ``read_document``. It is somebody else's markup served from
        this origin, so it can never run here: ``Content-Security-Policy:
        sandbox`` gives a direct navigation an opaque origin with no scripts,
        and ``attachment`` makes that navigation a download in the first place.
        The UI fetches the text and draws it in a frame that runs nothing.
        """

        found = web_pages.page_snapshot(
            services,
            source_browser.ReadRequest(
                path=path,
                source_name=source_name,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )
        headers = {
            "Content-Disposition": "attachment",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
            "ETag": f'"{found["sha256"]}"',
        }
        # UTF-8 whatever the page declares, because that is how the extractor
        # decoded it: the view should show what the parser read.
        return Response(found["content"], media_type="text/html; charset=utf-8", headers=headers)
