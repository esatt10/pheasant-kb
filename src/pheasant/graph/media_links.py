from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any

from pheasant.ingestion.content_types import IMAGE_EXTENSIONS

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_WIKI_IMAGE_RE = re.compile(r"!\[\[([^\]|#]+)(?:[|#]([^\]]*))?\]\]")
_HTML_IMAGE_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_HTML_ATTR_RE = re.compile(r"\b(src|alt)\s*=\s*[\"']([^\"']*)[\"']", re.IGNORECASE)
_INLINE_MEDIA_DATA_RE = re.compile(
    r"""\bsrc\s*=\s*(?P<quote>["'])data:(?:audio|image|video)/[\w.+-]+;base64,"""
    r"[A-Za-z0-9+/=\s]+(?P=quote)",
    re.ASCII | re.IGNORECASE,
)
MAX_IMAGE_LINKS = 50


def strip_inline_media_data(text: str) -> str:
    return _INLINE_MEDIA_DATA_RE.sub(" ", text)


def image_links(text: str) -> tuple[list[tuple[str, str]], str]:
    found: list[tuple[int, str, str]] = []
    spans: list[tuple[int, int]] = []

    def keep(position: int, span: tuple[int, int], target: str, alt: str) -> None:
        target = target.strip()
        path = target.split("#", 1)[0].split("?", 1)[0]
        if not path or path.startswith(("http://", "https://", "data:", "//")):
            return
        if Path(path).suffix.lower() not in IMAGE_EXTENSIONS:
            return
        found.append((position, path, " ".join(alt.split())[:200]))
        spans.append(span)

    for match in _MD_IMAGE_RE.finditer(text):
        keep(match.start(), match.span(), match.group(2), match.group(1))
    for match in _WIKI_IMAGE_RE.finditer(text):
        alt = match.group(2) or ""
        if re.fullmatch(r"\s*\d+(?:x\d+)?\s*", alt):
            alt = ""
        keep(match.start(), match.span(), match.group(1), alt)
    for match in _HTML_IMAGE_RE.finditer(text):
        attributes = {key.lower(): value for key, value in _HTML_ATTR_RE.findall(match.group(0))}
        if "src" in attributes:
            keep(match.start(), match.span(), attributes["src"], attributes.get("alt", ""))

    links: list[tuple[str, str]] = []
    seen: set[str] = set()
    for _position, path, alt in sorted(found):
        if path.lower() in seen:
            continue
        seen.add(path.lower())
        links.append((path, alt))
        if len(links) >= MAX_IMAGE_LINKS:
            break
    remaining = text
    for start, end in sorted(spans, reverse=True):
        remaining = remaining[:start] + " " + remaining[end:]
    return links, remaining


MEDIA_NODE_TYPES = frozenset({"image"})


def resolve_image_edges(
    referrers: dict[str, dict[str, Any]],
    media: list[tuple[str, dict[str, Any]]],
    ext_nodes: dict[str, dict[str, Any]],
    edges: list[tuple[str, str]],
) -> list[Any]:
    from pheasant.graph.enrichment import (
        EnrichmentEdge,
        PathIndex,
        _ArtifactRef,
        _match_suffix,
        _norm_rel,
    )

    by_path = PathIndex()
    for node_id, attrs in media:
        rel, src = attrs.get("relative_path"), attrs.get("source_id")
        if rel and src:
            by_path.setdefault(_norm_rel(rel), []).append(_ArtifactRef(node_id, src, rel))

    out: list[EnrichmentEdge] = []
    seen: set[tuple[str, str]] = set()
    for artifact_id, ext_id in edges:
        ext = ext_nodes.get(ext_id)
        referrer = referrers.get(artifact_id)
        if ext is None or referrer is None:
            continue
        reference = str(ext.get("reference") or "")
        cleaned = reference.split("#", 1)[0].split("?", 1)[0].strip()
        if not cleaned:
            continue
        base = posixpath.dirname(str(referrer.get("relative_path") or ""))
        relative = posixpath.normpath(posixpath.join(base, cleaned)) if base else cleaned
        candidates = by_path.get(_norm_rel(relative)) or _match_suffix(
            cleaned.lstrip("./"), by_path
        )
        own_source = [ref for ref in candidates if ref.source_id == referrer.get("source_id")]
        for target in (own_source or candidates)[:1]:
            key = (artifact_id, target.node_id)
            if key in seen:
                continue
            seen.add(key)
            attrs: dict[str, Any] = {
                "source_id": referrer.get("source_id"),
                "target_source_id": target.source_id,
                "reference": reference,
                "reference_type": "image_link",
                "cross_source": target.source_id != referrer.get("source_id"),
                "enrichment_pass": "image_resolution",
            }
            if ext.get("alt"):
                attrs["alt"] = ext["alt"]
            out.append(EnrichmentEdge(artifact_id, target.node_id, "embeds", attrs))
    out.sort(key=lambda e: (e.source, e.target))
    return out
