from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any

MEDIA_DIRNAME = "media"
MAX_MEDIA_BYTES = 8 * 1024 * 1024

MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

PAGE_TYPES = {".html": "text/html"}
TABLE_TYPES = {".csv": "text/csv"}
PAGE_SUFFIX = ".html"

_HTML_MIMES = frozenset({"text/html", "application/xhtml+xml"})
_HTML_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class MediaStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path_for(self, sha256: str, suffix: str) -> Path | None:
        suffix = suffix.lower()
        known = suffix in MIME_TYPES or suffix in PAGE_TYPES or suffix in TABLE_TYPES
        if not _SHA_RE.match(sha256 or "") or not known:
            return None
        return self.root / sha256[:2] / f"{sha256}{suffix}"

    def put(self, sha256: str, suffix: str, content: bytes) -> Path | None:
        target = self.path_for(sha256, suffix)
        if target is None or len(content) > MAX_MEDIA_BYTES:
            return None
        if target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.partial")
        try:
            temp.write_bytes(content)
            try:
                os.replace(temp, target)
            except PermissionError:
                if not target.is_file():
                    raise
        finally:
            if temp.exists():
                temp.unlink()
        return target

    def get(self, sha256: str, suffix: str) -> bytes | None:
        target = self.path_for(sha256, suffix)
        if target is None or not target.is_file():
            return None
        return target.read_bytes()

    def usage(self) -> dict[str, int]:
        files = total = 0
        if self.root.is_dir():
            for path in self.root.rglob("*"):
                if path.is_file() and not path.name.startswith("."):
                    files += 1
                    total += path.stat().st_size
        return {"files": files, "bytes": total}


def media_store_for_config(config: Any) -> MediaStore:
    return MediaStore(Path(config.pheasant.state_path) / MEDIA_DIRNAME)


def mime_for(relative_path: str) -> str | None:
    return MIME_TYPES.get(Path(relative_path or "").suffix.lower())


def is_fetched_page(path: Any, relative_path: Any, mime_type: Any) -> bool:
    location = str(path or "").lower()
    if not location.startswith(("http://", "https://")):
        return False
    mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    return mime in _HTML_MIMES or Path(str(relative_path or "")).suffix.lower() in _HTML_SUFFIXES


def stored_suffix(artifact: Any) -> str | None:
    if artifact is None:
        return None
    if artifact.type == "image":
        suffix = Path(artifact.relative_path).suffix.lower()
        return suffix if suffix in MIME_TYPES else None
    if is_fetched_page(artifact.path, artifact.relative_path, artifact.mime_type):
        return PAGE_SUFFIX
    return None
