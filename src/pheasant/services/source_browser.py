from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pheasant.ingestion.content_types import (
    AUDIO_EXTENSIONS,
    CODE_LANGUAGES,
    IMAGE_EXTENSIONS,
    MEMORY_ARTIFACT_TYPE,
)
from pheasant.ingestion.media import is_fetched_page
from pheasant.media import kinds
from pheasant.services import ServiceContext, content_guard, kb_scope, raw_bytes
from pheasant.services import quality as quality_service
from pheasant.services.errors import DocumentNotFound, InvalidRequest
from pheasant.services.inventory import ARTIFACT_SCOPE, extension_of, reader
from pheasant.services.web_pages import snapshot_path

MAX_FILES = 500
MAX_CONTENT_CHARS = 2_000_000
MAX_RAW_BYTES = 100 * 1024 * 1024

VIEWERS: dict[str, str] = {
    ".md": "markdown",
    ".mdx": "markdown",
    ".markdown": "markdown",
    ".ipynb": "notebook",
    ".json": "json",
    ".jsonc": "json",
    ".json5": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".csv": "table",
    ".tsv": "table",
    ".html": "html",
    ".htm": "html",
    ".svg": "svg",
    ".pdf": "pdf",
    ".xlsx": "spreadsheet",
    ".pptx": "slides",
    ".docx": "document",
    ".doc": "document",
    ".rtf": "document",
    ".epub": "document",
    **{suffix: "image" for suffix in kinds.PICTURES | IMAGE_EXTENSIONS},
    **{suffix: "audio" for suffix in kinds.AUDIOS | AUDIO_EXTENSIONS},
    **{suffix: "video" for suffix in kinds.VIDEOS - {".ts", ".mts"}},
}
EXTRACTED_VIEWERS = frozenset(
    {"pdf", "image", "audio", "video", "spreadsheet", "slides", "document"}
)
EXTRA_LANGUAGES: dict[str, str] = {
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "ini",
    ".properties": "properties",
    ".sql": "sql",
    ".css": "css",
    ".scss": "scss",
    ".sass": "scss",
    ".less": "less",
    ".xml": "xml",
    ".graphql": "graphql",
    ".gql": "graphql",
    ".tf": "hcl",
    ".tfvars": "hcl",
    ".hcl": "hcl",
    ".prisma": "prisma",
    ".r": "r",
    ".jl": "julia",
    ".pl": "perl",
    ".pm": "perl",
    ".ps1": "powershell",
    ".bat": "dos",
    ".cmd": "dos",
    ".fish": "shell",
    ".cmake": "cmake",
    ".mk": "makefile",
    ".patch": "diff",
    ".diff": "diff",
    ".fs": "fsharp",
    ".vb": "vbnet",
    ".ml": "ocaml",
    ".mli": "ocaml",
    ".elm": "elm",
    ".nim": "nim",
    ".sol": "solidity",
    ".pyx": "python",
    ".tex": "latex",
}
NAMED_LANGUAGES: dict[str, str] = {
    "dockerfile": "dockerfile",
    "containerfile": "dockerfile",
    "makefile": "makefile",
    "gnumakefile": "makefile",
    "rakefile": "ruby",
    "gemfile": "ruby",
    "podfile": "ruby",
    "vagrantfile": "ruby",
    "jenkinsfile": "groovy",
    "justfile": "makefile",
}
RAW_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    **{suffix: kinds.MIME[suffix] for suffix in kinds.ADDED},
}


@dataclass(frozen=True)
class BrowseRequest:
    knowledge_base: str | None = None
    source_name: str | None = None
    path: str = ""
    limit: int = 200
    offset: int = 0
    principal: str | None = None
    principal_groups: list[str] | None = None


@dataclass(frozen=True)
class ReadRequest:
    path: str
    knowledge_base: str | None = None
    source_name: str | None = None
    chunk_id: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None
    as_of: str | None = None
    page: int | None = None
    start: float | None = None
    end: float | None = None


def browse(context: ServiceContext, request: BrowseRequest) -> dict[str, Any]:
    from pheasant.services import fluid_cut

    cut = fluid_cut.cut_for(context, request.knowledge_base)
    if cut is not None:
        from pheasant.services import fluid_cut_views

        return fluid_cut_views.browse(context, cut, request)
    kb_id = context.knowledge_base(request.knowledge_base)
    limit = max(1, min(int(request.limit), MAX_FILES))
    offset = max(0, int(request.offset))
    if not request.source_name:
        if clean_directory(request.path):
            raise InvalidRequest("path needs a source_name: a folder lives inside one source")
        return _sources_level(context, kb_id, request)
    from pheasant.services.inventory_detail import _registered

    registered = _registered(context, request.source_name)
    source = kb_scope.require_source(context, kb_id, str(registered["name"]))
    wanted = clean_directory(request.path)

    def build() -> tuple | None:
        quality = quality_service.source_files(
            context, registered, request.principal, request.principal_groups, folder=wanted
        )
        rows = [{"id": f["id"], "relative_path": f["path"]} for f in quality if f["id"] is not None]
        never_read = [file for file in quality if file["id"] is None]
        if wanted and not rows and not never_read:
            return None
        paths = [str(r["relative_path"] or "") for r in rows] + [f["path"] for f in never_read]
        actual = _actual_prefix(wanted, paths)
        depth = len(actual.split("/")) if actual else 0
        level = quality_service.place(rows, quality, depth)
        return (
            actual,
            level,
            level.directories(actual),
            quality_service.summarize(quality),
            len(rows),
        )

    built = quality_service.cached_level(
        context, registered, request.principal, request.principal_groups, wanted, build
    )
    if built is None:
        raise InvalidRequest(f"No folder {wanted!r} in source {source!r}")
    actual, level, directories, health, documents = built
    here = level.here
    page_entries = here[offset : offset + limit]
    indexed = {
        row["id"]: row
        for row in _file_rows(context, [key for _, kind, key in page_entries if kind == "indexed"])
    }
    files = [
        {**indexed[key], "quality": level.state(key)}
        if kind == "indexed"
        else quality_service.never_read_row(key)
        for _, kind, key in page_entries
        if kind != "indexed" or key in indexed
    ]
    returned = len(files)
    return {
        "knowledge_base": kb_id,
        "source": source,
        "path": actual,
        "parent": _parent(actual),
        "breadcrumbs": _breadcrumbs(source, actual),
        "health": health,
        "directories": directories,
        "files": files,
        "totals": {
            "directories": len(directories),
            "files": len(here),
            "documents": documents,
        },
        "page": {
            "offset": offset,
            "limit": limit,
            "returned": returned,
            "has_more": offset + returned < len(here),
        },
    }


def read_document(context: ServiceContext, request: ReadRequest) -> dict[str, Any]:
    from pheasant.services import corrections, document_uses, history, served

    if (passage := served.open_passage(context, request.knowledge_base, request.path)) is not None:
        return passage
    with history.reading(context, request.as_of) as instant:
        read = _read_document(context, request, instant)
        if instant is not None:
            history.annotate(context, [read["document"]])
            read["as_of"] = history.describe(context, instant)
        page = read["document"]
        kb_id, source, path = read["knowledge_base"], str(page["source"]), str(page["path"])
        if fixed := corrections.of_document(context, kb_id, source, path):
            read["corrections"] = fixed
        document_uses.opened(context, kb_id, source, path, str(page["id"]))
        from pheasant.services import media_view

        media_view.into_reading(context, request, read)
    return read


def _read_document(
    context: ServiceContext, request: ReadRequest, instant: str | None
) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views, history

    kb_id, cut = fluid_cut_views.scope_of(context, request.knowledge_base)
    history.refuse_with(instant, a_composition=cut is not None)
    row = _resolve(context, request.path, request.source_name, request, cut)
    fluid_cut_views.require_source(context, kb_id, cut, str(row["source_id"]))
    artifact_id = str(row["id"])
    relative = str(row["relative_path"] or "")
    fetched = is_fetched_page(row["path"], relative, row["mime_type"])
    content, origin, viewer, language = _content(context, row)
    truncated = bool(content and len(content) > MAX_CONTENT_CHARS)
    if truncated and content is not None:
        content = content[:MAX_CONTENT_CHARS]
    raw_type = RAW_TYPES.get(PurePosixPath(relative).suffix.lower()) if origin != "masked" else None
    return {
        "knowledge_base": kb_id,
        "document": {
            "id": artifact_id,
            "source": row["source_id"],
            "path": relative,
            "name": PurePosixPath(relative).name or relative,
            "type": row["type"],
            "extension": extension_of(relative),
            "size_bytes": row["size_bytes"],
            "last_indexed_at": row["last_indexed_at"],
            "sha256": row["sha256"],
            "mime_type": row["mime_type"],
        },
        "breadcrumbs": _breadcrumbs(str(row["source_id"]), str(PurePosixPath(relative).parent)),
        "viewer": viewer,
        "language": language,
        "content": content,
        "content_origin": origin,
        "truncated": truncated,
        "outline": _outline(context, artifact_id),
        "focus": _focus(context, artifact_id, request.chunk_id),
        "raw": {"available": bool(raw_type) and _raw_available(row), "mime_type": raw_type},
        "page": (
            {"url": str(row["path"]), "available": snapshot_path(context, row) is not None}
            if fetched
            else None
        ),
    }


def _content(context: ServiceContext, row: Any) -> tuple[str | None, str | None, str, str | None]:
    artifact_id = str(row["id"])
    relative = str(row["relative_path"] or "")
    viewer, language = ("video", None) if row["type"] == "video" else classify(relative)
    fetched = is_fetched_page(row["path"], relative, row["mime_type"])
    content: str | None = None
    origin: str | None = None
    if (masked := content_guard.guard_masked(context, artifact_id)) or fetched:
        content = _chunk_text(context, artifact_id)
        origin = ("masked" if masked else "extracted") if content else None
    elif viewer not in EXTRACTED_VIEWERS:
        content = _indexed_text(row)
        origin = "file" if content is not None else None
    elif viewer == "spreadsheet":
        content = _spreadsheet_text(row)
        origin = "file" if content is not None else None
    if content is None and not (fetched or masked):
        content = _chunk_text(context, artifact_id)
        origin = ("extracted" if viewer in EXTRACTED_VIEWERS else "chunks") if content else None
    if viewer == "notebook" and origin != "file" and not fetched:
        viewer, language = "code", "python"
    if fetched and viewer == "html":
        viewer, language = "text", None
    return content, origin, viewer, language


def raw_document(context: ServiceContext, request: ReadRequest) -> dict[str, Any]:
    from pheasant.services import history

    with history.reading(context, request.as_of):
        return _raw_document(context, request)


def _raw_document(context: ServiceContext, request: ReadRequest) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views

    _kb, cut = fluid_cut_views.scope_of(context, request.knowledge_base)
    row = _resolve(context, request.path, request.source_name, request, cut)
    relative = str(row["relative_path"] or "")
    mime = RAW_TYPES.get(PurePosixPath(relative).suffix.lower())
    if mime is None:
        raise InvalidRequest(f"{relative} is read as text; use read_document")
    content_guard.refuse_masked(context, row, "its original")
    original = _original(row) if _raw_available(row) else None
    content: bytes | None = None
    if original is not None and original.member is not None:
        content = raw_bytes.member_bytes(
            original.path,
            original.member,
            row["sha256"],
            lambda: _indexed_bytes(row, limit=MAX_RAW_BYTES),
        )
        readable = content is not None
    else:
        readable = original is not None and raw_bytes.file_sha256(original.path) == row["sha256"]
    if original is None or not readable:
        raise DocumentNotFound(f"{relative} (its original file is not readable here)")
    return {
        "path": original.path if content is None else None,
        "content": content,
        "name": PurePosixPath(relative).name,
        "mime_type": mime,
        "sha256": row["sha256"],
        "size_bytes": row["size_bytes"],
    }


def classify(relative_path: str) -> tuple[str, str | None]:
    pure = PurePosixPath(relative_path)
    suffix = pure.suffix.lower()
    named = NAMED_LANGUAGES.get(pure.name.lower())
    if named:
        return "code", named
    viewer = VIEWERS.get(suffix)
    if viewer == "yaml":
        return viewer, "yaml"
    if viewer == "json":
        return viewer, "json"
    if viewer == "html":
        return viewer, "html"
    if viewer:
        return viewer, None
    language = CODE_LANGUAGES.get(suffix) or EXTRA_LANGUAGES.get(suffix)
    if language:
        return "code", language
    return "text", None


def clean_directory(path: Any) -> str:
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p and p not in {".", ".."}]
    return "/".join(parts)


def _sources_level(context: ServiceContext, kb_id: str, request: BrowseRequest) -> dict[str, Any]:
    admit = reader(context, request.principal, request.principal_groups)
    if admit is None:
        rows = context.state.rows(
            f"SELECT a.source_id, COUNT(*) AS n FROM artifacts a WHERE {ARTIFACT_SCOPE} "
            "GROUP BY a.source_id",
            (MEMORY_ARTIFACT_TYPE,),
        )
        rows = kb_scope.visible_rows(context, kb_id, rows, key="source_id")
        counts = Counter({str(row["source_id"]): int(row["n"]) for row in rows})
    else:
        rows = admit(
            context.state.rows(
                f"SELECT a.source_id, a.acl FROM artifacts a WHERE {ARTIFACT_SCOPE}",
                (MEMORY_ARTIFACT_TYPE,),
            )
        )
        rows = kb_scope.visible_rows(context, kb_id, rows, key="source_id")
        counts = Counter(str(row["source_id"]) for row in rows)
    registered = {
        str(row["name"]): row
        for row in context.state.rows(
            "SELECT s.name, s.type, s.config_json FROM sources s WHERE NOT EXISTS "
            "(SELECT 1 FROM removed_sources r WHERE r.source_id = s.id)"
        )
        if not str(row["name"]).startswith("__")
    }
    listed = [
        name
        for name in sorted(set(registered) | set(counts), key=str.lower)
        if name in counts or admit is None
    ]
    scores = quality_service.source_scores(context, {name: registered.get(name) for name in listed})
    directories = [
        {
            "name": name,
            "path": "",
            "source": name,
            "source_type": registered[name]["type"] if name in registered else None,
            "documents": counts.get(name, 0),
            "health": scores.get(name),
        }
        for name in listed
    ]
    return {
        "knowledge_base": kb_id,
        "source": None,
        "path": "",
        "parent": None,
        "breadcrumbs": [],
        "directories": directories,
        "files": [],
        "totals": {
            "directories": len(directories),
            "files": 0,
            "documents": sum(counts.values()),
        },
        "page": {"offset": 0, "limit": 0, "returned": 0, "has_more": False},
    }


def _actual_prefix(wanted: str, paths: list[str]) -> str:
    if not wanted or not paths:
        return wanted
    depth = len(wanted.split("/"))
    return "/".join(_parts(paths[0])[:depth])


def _file_rows(context: ServiceContext, ids: list[str]) -> list[dict[str, Any]]:
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    rows = {
        str(row["id"]): row
        for row in context.state.rows(
            "SELECT id, source_id, relative_path, type, size_bytes, last_indexed_at "
            f"FROM artifacts WHERE id IN ({marks})",
            tuple(ids),
        )
    }
    out = []
    for artifact_id in ids:
        row = rows.get(artifact_id)
        if row is None:
            continue
        relative = str(row["relative_path"] or "")
        viewer, language = classify(relative)
        out.append(
            {
                "id": artifact_id,
                "name": PurePosixPath(relative).name or relative,
                "path": relative,
                "type": row["type"],
                "extension": extension_of(relative),
                "size_bytes": row["size_bytes"],
                "last_indexed_at": row["last_indexed_at"],
                "viewer": viewer,
                "language": language,
            }
        )
    return out


def _breadcrumbs(source: str, directory: str) -> list[dict[str, Any]]:
    crumbs = [{"name": source, "source": source, "path": ""}]
    walked: list[str] = []
    for part in _parts(directory):
        walked.append(part)
        crumbs.append({"name": part, "source": source, "path": "/".join(walked)})
    return crumbs


def _parts(path: Any) -> list[str]:
    return [p for p in str(path or "").replace("\\", "/").split("/") if p and p != "."]


def _parent(path: str) -> str | None:
    if not path:
        return None
    return path.rsplit("/", 1)[0] if "/" in path else ""


def resolve_document(context: ServiceContext, request: ReadRequest) -> Any:
    from pheasant.services import fluid_cut_views

    _kb, cut = fluid_cut_views.scope_of(context, request.knowledge_base)
    row = _resolve(context, request.path, request.source_name, request, cut)
    fluid_cut_views.require_source(context, _kb, cut, str(row["source_id"]))
    return row


def original_path(row: Any) -> Path | None:
    found = _original(row)
    return found.path if found is not None and found.member is None else None


def _batches(ids: list[str], size: int = 500) -> list[list[str]]:
    return [ids[i : i + size] for i in range(0, len(ids), size)]


def _resolve(
    context: ServiceContext,
    path: str,
    source_name: str | None,
    request: ReadRequest,
    cut: Any = None,
) -> Any:
    from pheasant.services.inventory_detail import _clean_path, _find, _registered

    wanted = _clean_path(path)
    if not wanted:
        raise InvalidRequest("path must name a document")
    if source_name:
        _registered(context, source_name)
    found = _find(
        context, wanted, source_name, request.principal, request.principal_groups, cut=cut
    )
    if not found:
        raise DocumentNotFound(path)
    if len(found) > 1:
        names = ", ".join(f"{r['source_id']}/{r['relative_path']}" for r in found[:5])
        more = f" and {len(found) - 5} more" if len(found) > 5 else ""
        raise InvalidRequest(f"{path!r} names {len(found)} documents ({names}{more}); be exact")
    row = found[0]
    full = context.state.rows(
        "SELECT id, source_id, relative_path, type, path, size_bytes, sha256, mime_type, "
        "last_indexed_at FROM artifacts WHERE id=? LIMIT 1",
        (str(row["id"]),),
    )
    return full[0]


def _indexed_text(row: Any) -> str | None:
    content = _indexed_bytes(row, limit=None)
    return None if content is None else content.decode("utf-8", errors="replace")


def _spreadsheet_text(row: Any) -> str | None:
    content = _indexed_bytes(row, limit=MAX_RAW_BYTES)
    if content is None:
        return None
    from pheasant.ingestion.office import extract_xlsx_text

    return extract_xlsx_text(content) or None


@dataclass(frozen=True)
class _Original:
    path: Path
    member: str | None = None

    def size(self) -> int | None:
        if self.member is None:
            try:
                return self.path.stat().st_size
            except OSError:
                return None
        info = self._info()
        return None if info is None else info.file_size

    def read(self, limit: int | None) -> bytes | None:
        size = self.size()
        if size is None or (limit is not None and size > limit):
            return None
        if self.member is None:
            try:
                return self.path.read_bytes()
            except OSError:
                return None
        from pheasant.sync.zip_archive import ArchiveError, read_member

        info = self._info()
        if info is None:
            return None
        try:
            return read_member(self.path, info.filename, info.file_size)
        except ArchiveError:
            return None

    def _info(self) -> Any:
        from pheasant.sync.zip_archive import find_member

        assert self.member is not None
        return find_member(self.path, self.member)


def _original(row: Any) -> _Original | None:
    raw = str(row["path"] or "")
    if not raw:
        return None
    if raw.startswith("file:") and "#" in raw:
        from urllib.parse import unquote, urlsplit
        from urllib.request import url2pathname

        parts = urlsplit(raw)
        found = _Original(Path(url2pathname(parts.path)), unquote(parts.fragment))
    else:
        found = _Original(Path(raw))
    try:
        return found if found.path.is_file() else None
    except OSError:
        return None


def _indexed_bytes(row: Any, limit: int | None) -> bytes | None:
    original = _original(row)
    content = None if original is None else original.read(limit)
    if content is None or hashlib.sha256(content).hexdigest() != row["sha256"]:
        return None
    return content


def _raw_available(row: Any) -> bool:
    original = _original(row)
    size = None if original is None else original.size()
    if size is None or size > MAX_RAW_BYTES:
        return False
    return row["size_bytes"] is None or size == row["size_bytes"]


def _chunk_text(context: ServiceContext, artifact_id: str) -> str:
    rows = context.state.rows(
        "SELECT text, start_line, end_line FROM chunks WHERE artifact_id=? ORDER BY chunk_index",
        (artifact_id,),
    )
    out = ""
    last_end: int | None = None
    for row in rows:
        text = str(row["text"] or "")
        start, end = row["start_line"], row["end_line"]
        lines = text.split("\n")
        spans = start is not None and end is not None and len(lines) == int(end) - int(start) + 1
        if not spans:
            out += ("\n\n" if out else "") + text
            last_end = None
            continue
        start, end = int(start), int(end)
        if last_end is not None and start <= last_end:
            lines = lines[last_end - start + 1 :]
            if lines:
                out += "\n" + "\n".join(lines)
            last_end = max(last_end, end)
            continue
        joiner = "\n" if last_end is not None and start == last_end + 1 else "\n\n"
        out += (joiner if out else "") + text
        last_end = end
    return out


def _outline(context: ServiceContext, artifact_id: str) -> list[dict[str, Any]]:
    rows = context.state.rows(
        "SELECT heading_path, MIN(start_line) AS line, MIN(chunk_index) AS first FROM chunks "
        "WHERE artifact_id=? AND heading_path IS NOT NULL AND heading_path <> '' "
        "GROUP BY heading_path ORDER BY first",
        (artifact_id,),
    )
    out = []
    for row in rows[:500]:
        crumbs = [c.strip() for c in str(row["heading_path"]).split(">") if c.strip()]
        if not crumbs:
            continue
        out.append(
            {
                "title": crumbs[-1],
                "path": str(row["heading_path"]),
                "level": len(crumbs),
                "line": row["line"],
            }
        )
    return out


def _focus(context: ServiceContext, artifact_id: str, chunk_id: str | None) -> dict | None:
    if not chunk_id:
        return None
    rows = context.state.rows(
        "SELECT artifact_id, chunk_index, start_line, end_line, heading_path, text "
        "FROM chunks WHERE id=? LIMIT 1",
        (chunk_id,),
    )
    if not rows or str(rows[0]["artifact_id"]) != artifact_id:
        return None
    row = rows[0]
    return {
        "chunk_id": chunk_id,
        "chunk_index": row["chunk_index"],
        "start_line": row["start_line"],
        "end_line": row["end_line"],
        "heading_path": row["heading_path"],
        "excerpt": str(row["text"] or "")[:400],
    }
