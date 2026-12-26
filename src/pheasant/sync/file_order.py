from __future__ import annotations

from collections.abc import Sequence
from typing import Any

FIRST_NAMES = ("readme", "index", "overview", "introduction", "getting-started", "llms")
DOC_FOLDERS = frozenset({"docs", "doc", "documentation", "guide", "guides", "wiki"})
LATER_FOLDERS = frozenset(
    {
        "test",
        "tests",
        "testing",
        "__tests__",
        "spec",
        "specs",
        "fixtures",
        "fixture",
        "testdata",
        "snapshots",
        "__snapshots__",
        "vendor",
        "third_party",
        "node_modules",
        "examples",
        "samples",
        "benchmarks",
    }
)
DOC_SUFFIXES = (".md", ".mdx", ".rst", ".adoc", ".txt")


def rank(path: str) -> tuple[int, int]:
    parts = str(path).replace("\\", "/").lower().strip("/").split("/")
    name, folders = parts[-1], parts[:-1]
    depth = len(folders)
    if LATER_FOLDERS.intersection(folders) or name.startswith("test_") or ".test." in name:
        return (3, depth)
    if name.split(".", 1)[0] in FIRST_NAMES:
        return (0, depth)
    if DOC_FOLDERS.intersection(folders) or name.endswith(DOC_SUFFIXES):
        return (1, depth)
    return (2, depth)


def useful_first(items: Sequence[Any]) -> list[Any]:
    return sorted(items, key=lambda item: rank(item.relative_path))
