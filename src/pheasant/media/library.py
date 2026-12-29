from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

NAME = re.compile(r"^[a-z][a-z0-9-]{0,60}$")
CONTENT = re.compile(r"^[0-9a-f]{40}$")
PENDING_DAYS = 14


class Library:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def folder(self, content: str) -> Path:
        if not CONTENT.match(content or ""):
            raise ValueError("not a content id")
        return self.root / content[:2] / content

    def path(self, content: str, name: str, suffix: str = ".jpg") -> Path | None:
        if not NAME.match(name or "") or suffix not in {".jpg", ".mp4", ".m4a"}:
            return None
        return self.folder(content) / f"{name}{suffix}"

    def find(self, content: str, name: str, suffix: str = ".jpg") -> Path | None:
        found = self.path(content, name, suffix)
        return found if found is not None and found.is_file() else None

    def keep(self, content: str, name: str, made: Path, suffix: str = ".jpg") -> Path:
        target = self.path(content, name, suffix)
        if target is None:
            raise ValueError("not a name for a still")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f".{target.name}.{uuid.uuid4().hex}")
        try:
            shutil.copyfile(made, partial)
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
        made.unlink(missing_ok=True)
        return target

    def forget(self, contents: list[str]) -> None:
        for content in contents:
            shutil.rmtree(self.folder(content), ignore_errors=True)

    def size(self, content: str) -> int:
        folder = self.folder(content)
        return (
            sum(p.stat().st_size for p in folder.glob("*") if p.is_file()) if folder.is_dir() else 0
        )


def library(config: Any) -> Library:
    return Library(Path(config.pheasant.state_path) / "media-read")


def pending(config: Any) -> Path:
    return Path(config.pheasant.state_path) / "media-pending"
