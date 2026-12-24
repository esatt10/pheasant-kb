from __future__ import annotations

import fnmatch
import functools
import hashlib
import logging
import os
import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pheasant.config.schema import SourceConfig
from pheasant.extensions import extension_sources
from pheasant.ingestion.chunk_plan import plan_chunks, strategy_of
from pheasant.ingestion.chunking import TextChunk, chunk_text
from pheasant.ingestion.content_types import (
    AUDIO_EXTENSIONS,
    DOCUMENT_EXTENSIONS,
    IMAGE_EXTENSIONS,
    artifact_type,
    is_text_file,
)
from pheasant.ingestion.extractor import EXTRACT_SIDECAR_SUFFIX, HTML_EXTENSIONS
from pheasant.ingestion.notebook import notebook_text
from pheasant.ingestion.okf import parse_okf
from pheasant.ingestion.packing import pack
from pheasant.ingestion.taxonomy import (
    SectionHeading,
    detect_headings,
    heading_path_for_line,
    headings_for_source,
    max_depth_for_source,
)
from pheasant.ingestion.text_tidy import without_inline_data

if TYPE_CHECKING:
    from pheasant.ingestion.captioner import Captioner
    from pheasant.ingestion.extractor import DocumentExtractor
    from pheasant.ingestion.transcriber import Transcriber
    from pheasant.sync.connectors import ConnectorItem, ConnectorPayload

logger = logging.getLogger(__name__)

CAPTION_SIDECAR_SUFFIX = ".caption.txt"
TRANSCRIPT_SIDECAR_SUFFIX = ".transcript.txt"


@dataclass(frozen=True)
class ParsedArtifact:
    id: str
    source_id: str
    path: Path | str
    relative_path: str
    type: str
    mime_type: str | None
    size_bytes: int
    sha256: str
    mtime: str
    git_branch: str | None
    git_commit: str | None
    chunks: list[TextChunk]
    headings: list[SectionHeading] = field(default_factory=list)
    chunk_plan: dict[str, Any] | None = None
    okf: dict[str, Any] | None = None
    page_lines: list[int | None] | None = None
    extension_provenance: list[dict[str, Any]] = field(default_factory=list)
    extension_inputs: dict[str, list[str]] = field(default_factory=dict)


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _match_any(relative: str, patterns: Iterable[str]) -> bool:
    matcher = _compiled_globs(patterns if isinstance(patterns, tuple) else tuple(patterns))
    if matcher is None:
        return False
    name = os.path.normcase(relative)
    return matcher(name) is not None or matcher(os.path.normcase("/" + relative)) is not None


@functools.lru_cache(maxsize=256)
def _compiled_globs(patterns: tuple[str, ...]) -> Callable[[str], Any] | None:
    if not patterns:
        return None
    alternation = "|".join(
        f"(?:{fnmatch.translate(os.path.normcase(pattern))})" for pattern in patterns
    )
    return re.compile(alternation).match


def within_max_depth(relative: str, max_depth: int | None) -> bool:
    if max_depth is None:
        return True
    depth = max(0, len(Path(relative).parts) - 1)
    return depth <= max(0, max_depth)


def discover_files(source: SourceConfig) -> list[Path]:
    from pheasant.ingestion.walk import WalkBudget, walk_source

    report = walk_source(
        source.path,
        include=source.include,
        exclude=source.exclude,
        max_depth=source.max_depth,
        budget=WalkBudget.from_settings(source.limits),
        follow_symlinks=bool(getattr(source.limits, "follow_symlinks", False)),
    )
    return report.files


def git_state(root: Path) -> tuple[str | None, str | None, bool]:
    cwd = root if root.is_dir() else root.parent
    try:
        branch = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        commit = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        return branch, commit, False
    except Exception:
        return None, None, False


def read_text(path: Path, extractor: DocumentExtractor | None = None) -> str:
    suffix = path.suffix.lower()
    if suffix in DOCUMENT_EXTENSIONS or (extractor is not None and suffix in HTML_EXTENSIONS):
        if extractor is None:
            return ""
        return extract_to_text(extractor, path.read_bytes(), path.name, _extract_sidecar(path))
    text = path.read_text(encoding="utf-8", errors="ignore")
    return notebook_text(text) if suffix == ".ipynb" else text


def read_text_bytes(
    content: bytes, relative_path: str, extractor: DocumentExtractor | None = None
) -> str:
    suffix = Path(relative_path).suffix.lower()
    if suffix in DOCUMENT_EXTENSIONS or (extractor is not None and suffix in HTML_EXTENSIONS):
        if extractor is None:
            return ""
        return extract_to_text(extractor, content, relative_path, None)
    text = content.decode("utf-8", errors="ignore")
    return notebook_text(text) if suffix == ".ipynb" else text


def _extract_sidecar(path: Path) -> bytes | None:
    return _sidecar_for_path(path, EXTRACT_SIDECAR_SUFFIX)


def extract_to_text(
    extractor: DocumentExtractor | None,
    content: bytes,
    relative_path: str,
    sidecar: bytes | None,
) -> str:
    if extractor is None:
        return ""
    try:
        try:
            return extractor.extract(content, relative_path, sidecar=sidecar)  # type: ignore[call-arg]
        except TypeError:
            return extractor.extract(content, relative_path)
    except Exception as exc:
        logger.warning("document extraction failed for %s: %s", relative_path, exc)
        return ""


def _pages_of(text: str) -> list[int | None] | None:
    lines = getattr(text, "page_lines", None)
    return list(lines) if lines else None


def _with_pages(chunks: list[TextChunk], page_lines: list[int | None] | None) -> list[TextChunk]:
    if not page_lines:
        return chunks
    from pheasant.graph.provenance import chunk_pages, page_starts

    starts = page_starts(page_lines)
    if not starts[0]:
        return chunks
    out = []
    for chunk in chunks:
        first, last = chunk_pages(starts, chunk.start_line, chunk.end_line)
        out.append(replace(chunk, page_start=first, page_end=last))
    return out


def _chunks_and_headings(
    source: SourceConfig, text: str, relative_path: str = ""
) -> tuple[list[TextChunk], list[SectionHeading], dict[str, Any] | None]:
    page_lines = _pages_of(text)
    text = without_inline_data(text.replace("\x00", ""))
    text, line_offset = _strip_memory_frontmatter(source, text)
    plan = None
    if source.chunking.enabled and strategy_of(source) != "fixed":
        plan = plan_chunks(source, relative_path, text)
        headings = (
            detect_headings(
                text,
                rules=plan.rules,
                max_depth=max_depth_for_source(source),
                max_headings=plan.max_headings,
            )
            if plan.rules
            else []
        )
        chunks = pack(text, plan, headings)
    else:
        headings = headings_for_source(source, text)
        chunks = chunks_for_source(source, text, headings)
    recorded = plan.as_dict() if plan is not None else None
    if not line_offset:
        return _with_pages(chunks, page_lines), headings, recorded
    chunks = [
        replace(
            chunk,
            start_line=chunk.start_line + line_offset,
            end_line=chunk.end_line + line_offset,
        )
        for chunk in chunks
    ]
    headings = [replace(heading, line=heading.line + line_offset) for heading in headings]
    return _with_pages(chunks, page_lines), headings, recorded


def okf_for_source(source: SourceConfig, relative_path: str, text: str) -> dict[str, Any] | None:
    if getattr(source.type, "value", source.type) in {"memory", "artifact"}:
        return None
    if not relative_path.lower().endswith(".md"):
        return None
    return parse_okf(relative_path, text.replace("\x00", ""))


def _strip_memory_frontmatter(source: SourceConfig, text: str) -> tuple[str, int]:
    if getattr(source.type, "value", source.type) not in {"memory", "artifact"}:
        return text, 0
    from pheasant.artifacts.store import strip_frontmatter

    return strip_frontmatter(text)


def chunks_for_source(
    source: SourceConfig,
    text: str,
    headings: list[SectionHeading] | None = None,
) -> list[TextChunk]:
    if not text:
        return []
    if headings and _split_on_sections(source) and source.chunking.enabled:
        return _section_aligned_chunks(source, text, headings)
    if not source.chunking.enabled:
        lines = text.splitlines()
        chunks = [
            TextChunk(
                index=0,
                text=text,
                start_line=1,
                end_line=len(lines) or 1,
            )
        ]
    else:
        chunks = chunk_text(text, source.chunking.max_chars, source.chunking.overlap_chars)
    if not headings:
        return chunks
    return [
        replace(chunk, heading_path=heading_path_for_line(headings, chunk.start_line))
        for chunk in chunks
    ]


def _split_on_sections(source: SourceConfig) -> bool:
    return bool(getattr(getattr(source, "taxonomy", None), "split_on_sections", False))


def _section_aligned_chunks(
    source: SourceConfig,
    text: str,
    headings: list[SectionHeading],
) -> list[TextChunk]:
    lines = text.splitlines()
    total = len(lines)
    spans: list[tuple[int, int, str | None]] = []
    first = headings[0].line
    if first > 1:
        spans.append((1, first, None))
    for position, heading in enumerate(headings):
        end = headings[position + 1].line if position + 1 < len(headings) else total + 1
        if end > heading.line:
            spans.append((heading.line, end, heading.path))

    out: list[TextChunk] = []
    index = 0
    for start, end, path in spans:
        segment = "\n".join(lines[start - 1 : end - 1])
        if not segment.strip():
            continue
        for chunk in chunk_text(segment, source.chunking.max_chars, source.chunking.overlap_chars):
            out.append(
                replace(
                    chunk,
                    index=index,
                    start_line=start - 1 + chunk.start_line,
                    end_line=start - 1 + chunk.end_line,
                    heading_path=path,
                )
            )
            index += 1
    return out


def _sidecar_for_path(path: Path, suffix: str = CAPTION_SIDECAR_SUFFIX) -> bytes | None:
    sidecar = path.with_name(path.name + suffix)
    try:
        return sidecar.read_bytes()
    except OSError:
        return None


def caption_to_text(
    captioner: Captioner | None,
    content: bytes,
    relative_path: str,
    sidecar: bytes | None,
) -> str:
    if captioner is None:
        stem = Path(relative_path).stem.replace("_", " ").replace("-", " ").strip()
        return f"Image {stem}." if stem else "Image."
    try:
        return captioner.caption(content, relative_path, sidecar=sidecar)  # type: ignore[call-arg]
    except TypeError:
        return captioner.caption(content, relative_path)


def transcribe_to_text(
    transcriber: Transcriber | None,
    content: bytes,
    relative_path: str,
    sidecar: bytes | None,
) -> str:
    if transcriber is None:
        stem = Path(relative_path).stem.replace("_", " ").replace("-", " ").strip()
        return f"Audio {stem}." if stem else "Audio."
    try:
        return transcriber.transcribe(content, relative_path, sidecar=sidecar)  # type: ignore[call-arg]
    except TypeError:
        return transcriber.transcribe(content, relative_path)


def parse_file(
    source: SourceConfig,
    path: Path,
    git_metadata: tuple[str | None, str | None, bool] | None = None,
    captioner: Captioner | None = None,
    transcriber: Transcriber | None = None,
    extractor: DocumentExtractor | None = None,
) -> ParsedArtifact | None:
    suffix = path.suffix.lower()
    if not (
        is_text_file(path) or suffix in DOCUMENT_EXTENSIONS | IMAGE_EXTENSIONS | AUDIO_EXTENSIONS
    ):
        return None
    root = source.path if source.path.is_dir() else source.path.parent
    relative = path.relative_to(root).as_posix()
    digest = sha256_file(path)
    branch, commit, _dirty = (
        git_metadata
        if git_metadata is not None
        else git_state(root)
        if source.type.value == "repository"
        else (None, None, False)
    )
    if suffix in IMAGE_EXTENSIONS:
        text = caption_to_text(captioner, path.read_bytes(), relative, _sidecar_for_path(path))
    elif suffix in AUDIO_EXTENSIONS:
        text = transcribe_to_text(
            transcriber,
            path.read_bytes(),
            relative,
            _sidecar_for_path(path, TRANSCRIPT_SIDECAR_SUFFIX),
        )
    else:
        text = read_text(path, extractor)
    chunks, headings, chunk_plan = _chunks_and_headings(source, text, relative)
    page_lines = _pages_of(text)
    text = str(text)
    okf = okf_for_source(source, relative, text)
    stat = path.stat()
    artifact_id = f"file:{source.name}:{relative}:branch={branch or 'none'}"
    return ParsedArtifact(
        id=artifact_id,
        source_id=source.name,
        path=path,
        relative_path=relative,
        type=artifact_type(path, getattr(source.type, "value", source.type)),
        mime_type=None,
        size_bytes=stat.st_size,
        sha256=digest,
        mtime=datetime.fromtimestamp(stat.st_mtime, UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        git_branch=branch,
        git_commit=commit,
        chunks=chunks,
        headings=headings,
        chunk_plan=chunk_plan,
        okf=okf,
        page_lines=page_lines,
    )


def parse_connector_payload(
    source: SourceConfig,
    item: ConnectorItem,
    payload: ConnectorPayload,
    git_metadata: tuple[str | None, str | None, bool] | None = None,
    captioner: Captioner | None = None,
    transcriber: Transcriber | None = None,
    extractor: DocumentExtractor | None = None,
) -> ParsedArtifact | None:
    suffix = Path(item.relative_path).suffix.lower()
    mime_type = payload.mime_type or item.mime_type
    is_image = suffix in IMAGE_EXTENSIONS
    is_audio = suffix in AUDIO_EXTENSIONS
    if (
        not is_text_file(item.relative_path)
        and suffix not in DOCUMENT_EXTENSIONS
        and not is_image
        and not is_audio
        and not _is_text_like(mime_type)
    ):
        return None
    branch, commit, _dirty = (
        git_metadata
        if git_metadata is not None
        else git_state(source.path)
        if source.type.value == "repository"
        else (None, None, False)
    )
    content_hash = payload.sha256 or item.sha256 or sha256_bytes(payload.content)
    extension_source = source.type.value in extension_sources()
    if extension_source and payload.normalized_text is not None:
        text = payload.normalized_text
    else:
        text, _how = payload_text(
            item.relative_path,
            payload.content,
            mime_type,
            captioner=captioner,
            transcriber=transcriber,
            extractor=extractor,
            sidecar=lambda suffix: _sidecar_for_payload(payload, suffix),
        )
    chunks, headings, chunk_plan = _chunks_and_headings(source, text, item.relative_path)
    page_lines = _pages_of(text)
    text = str(text)
    okf = okf_for_source(source, item.relative_path, text)
    artifact_id = f"file:{source.name}:{item.relative_path}:branch={branch or 'none'}"
    return ParsedArtifact(
        id=artifact_id,
        source_id=source.name,
        path=payload.metadata.get("path") or item.uri,
        relative_path=item.relative_path,
        type=artifact_type(Path(item.relative_path), getattr(source.type, "value", source.type)),
        mime_type=mime_type,
        size_bytes=payload.size_bytes or item.size_bytes or len(payload.content),
        sha256=content_hash,
        mtime=payload.mtime or item.mtime or utc_now(),
        git_branch=branch,
        git_commit=commit,
        chunks=chunks,
        headings=headings,
        chunk_plan=chunk_plan,
        okf=okf,
        page_lines=page_lines,
        extension_provenance=(
            payload.metadata.get("extension_provenance", []) if extension_source else []
        ),
        extension_inputs=payload.metadata.get("extension_inputs", {}) if extension_source else {},
    )


TEXT_FROM = ("caption", "transcript", "extractor", "html", "notebook", "text")


def payload_text(
    relative_path: str,
    content: bytes,
    mime_type: str | None,
    *,
    captioner: Captioner | None = None,
    transcriber: Transcriber | None = None,
    extractor: DocumentExtractor | None = None,
    sidecar: Callable[[str], bytes | None] | None = None,
) -> tuple[Any, str]:
    suffix = Path(relative_path).suffix.lower()
    find = sidecar or (lambda _suffix: None)
    if suffix in IMAGE_EXTENSIONS:
        return caption_to_text(captioner, content, relative_path, find(CAPTION_SIDECAR_SUFFIX)), (
            "caption"
        )
    if suffix in AUDIO_EXTENSIONS:
        return (
            transcribe_to_text(
                transcriber, content, relative_path, find(TRANSCRIPT_SIDECAR_SUFFIX)
            ),
            "transcript",
        )
    if suffix in DOCUMENT_EXTENSIONS or (extractor is not None and suffix in HTML_EXTENSIONS):
        return (
            extract_to_text(extractor, content, relative_path, find(EXTRACT_SIDECAR_SUFFIX)),
            "html" if suffix in HTML_EXTENSIONS else "extractor",
        )
    if extractor is not None and _is_html(mime_type):
        return (
            extract_to_text(
                extractor, content, f"{relative_path}.html", find(EXTRACT_SIDECAR_SUFFIX)
            ),
            "html",
        )
    return (
        read_text_bytes(content, relative_path, extractor),
        "notebook" if suffix == ".ipynb" else "text",
    )


def indexable(relative_path: str, mime_type: str | None = None) -> bool:
    suffix = Path(relative_path).suffix.lower()
    return bool(
        is_text_file(relative_path)
        or suffix in DOCUMENT_EXTENSIONS
        or suffix in IMAGE_EXTENSIONS
        or suffix in AUDIO_EXTENSIONS
        or _is_text_like(mime_type)
    )


def _sidecar_for_payload(
    payload: ConnectorPayload, suffix: str = CAPTION_SIDECAR_SUFFIX
) -> bytes | None:
    path = payload.metadata.get("path")
    if not path:
        return None
    return _sidecar_for_path(Path(path), suffix)


def _is_html(mime_type: str | None) -> bool:
    return (mime_type or "").split(";", 1)[0].strip().lower() in {
        "text/html",
        "application/xhtml+xml",
    }


def _is_text_like(mime_type: str | None) -> bool:
    if not mime_type:
        return False
    return mime_type.startswith("text/") or mime_type in {
        "application/json",
        "application/xml",
        "application/x-yaml",
    }
