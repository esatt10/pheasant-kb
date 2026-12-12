"""An artifact rendered for a reader: a pheasant-styled view, or a file to save.

Split from :mod:`pheasant.services.artifacts`, which re-exports these names,
so the store and its renderings can change apart.
"""

from __future__ import annotations

from dataclasses import dataclass

from pheasant.services import ServiceContext, artifact_binary
from pheasant.services import artifact_render as render
from pheasant.services.errors import InvalidRequest

EXPORT_FORMATS = ("html", "markdown", "zip")


def _load(context: ServiceContext, artifact_id: str, principal: str | None):
    from pheasant.services.artifacts import _load as load

    return load(context, artifact_id, principal)


@dataclass(frozen=True)
class Rendered:
    """A document or an archive, and what a transport needs to send it."""

    content: str | bytes
    media_type: str
    filename: str


def view(
    context: ServiceContext,
    artifact_id: str,
    principal: str | None = None,
    *,
    file: str | None = None,
    mode: str = "code",
    theme: str | None = None,
) -> Rendered:
    """The artifact, or one file of it, as a pheasant-styled HTML document."""

    record = _load(context, artifact_id, principal)
    if file:
        chosen = render.find_file(record, file)
        if chosen is None:
            raise InvalidRequest(f"artifact {artifact_id} has no file named {file}")
        document = render.file_document(record, chosen, mode=mode, theme=theme)
        return Rendered(document, "text/html", f"{render.safe_name(file, 'file')}.html")
    return Rendered(
        render.overview(record, theme=theme), "text/html", f"{render.slug(record['title'])}.html"
    )


def export(
    context: ServiceContext,
    artifact_id: str,
    principal: str | None = None,
    *,
    format: str = "html",  # noqa: A002 - the public parameter's name
    file: str | None = None,
) -> Rendered:
    """Something to save: the HTML report, the Markdown, a .zip, or one file as written."""

    record = _load(context, artifact_id, principal)
    name = render.slug(record["title"])
    if file:
        chosen = render.find_file(record, file)
        if chosen is None:
            raise InvalidRequest(f"artifact {artifact_id} has no file named {file}")
        return Rendered(
            artifact_binary.file_content(chosen),
            chosen.get("media_type") or "text/plain; charset=utf-8",
            render.safe_name(file, "file.txt"),
        )
    if format == "zip":
        return Rendered(render.zip_export(record), "application/zip", f"{name}.zip")
    if format == "markdown":
        return Rendered(
            render.markdown_export(record), "text/markdown; charset=utf-8", f"{name}.md"
        )
    if format == "html":
        return Rendered(render.overview(record), "text/html; charset=utf-8", f"{name}.html")
    raise InvalidRequest(f"format must be one of {', '.join(EXPORT_FORMATS)}")
