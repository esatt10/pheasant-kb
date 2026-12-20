from __future__ import annotations

from collections.abc import Iterable, Sequence
from fnmatch import fnmatch
from pathlib import PurePosixPath


def denied_by(relative: str, patterns: Sequence[str] | Iterable[str] | None) -> str | None:
    if not patterns:
        return None
    path = str(relative or "").replace("\\", "/").lstrip("/")
    if not path:
        return None
    name = PurePosixPath(path).name
    for pattern in patterns:
        if not pattern:
            continue
        if fnmatch(path, pattern) or fnmatch(name, pattern):
            return pattern
    return None


def denylist_of(config: object) -> tuple[str, ...]:
    settings = getattr(config, "readiness", None)
    return tuple(getattr(settings, "corpus_denylist", ()) or ())


REFUSED_REPORT_LIMIT = 50


def refusal_details(refused: Sequence[tuple[str, str]]) -> dict[str, object]:
    if not refused:
        return {}
    return {
        "refused": [
            {"relative_path": path, "pattern": pattern}
            for path, pattern in refused[:REFUSED_REPORT_LIMIT]
        ],
        "refused_total": len(refused),
    }
