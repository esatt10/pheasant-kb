"""Keep a report and its generated files in the same verified candidate."""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import PurePosixPath
from typing import Any

from pheasant_harness.common import HarnessError

_MARKER = "\n```pheasant-files\n"
_PATH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]*(?:/[A-Za-z0-9_][A-Za-z0-9_. -]*)*")
_RESERVED = {"readme.md", "report.html", "report.md"}
FORMATS = (".md", ".txt", ".json", ".csv", ".tsv")
PYTHON_MODE = "python"


def python_requested(request: dict) -> bool:
    return (
        request.get("workload") == "build_content"
        and (request.get("output") or {}).get("sandbox") == PYTHON_MODE
    )


def pack(markdown: str, files: Any) -> str:
    return markdown.rstrip() + _MARKER + json.dumps(files, ensure_ascii=True) + "\n```\n"


def unpack(markdown: str, *, python: bool = False) -> tuple[str, list[dict[str, str]]]:
    report, marker, tail = markdown.rpartition(_MARKER)
    if not marker:
        return markdown, []
    if not tail.rstrip().endswith("\n```"):
        raise HarnessError("The generated file bundle is incomplete.")
    try:
        value = json.loads(tail.rstrip().removesuffix("\n```"))
    except ValueError as exc:
        raise HarnessError("The generated file bundle is not valid JSON.") from exc
    if not isinstance(value, list) or not value:
        raise HarnessError("The generated file bundle must contain a list of files.")

    extensions = (*FORMATS, ".py") if python else FORMATS
    seen = set(_RESERVED)
    directories: set[str] = set()
    files = []
    for file in value:
        if not isinstance(file, dict):
            raise HarnessError("Each generated file needs a name and text content.")
        name, content = file.get("name"), file.get("content")
        if not isinstance(name, str) or not _PATH.fullmatch(name) or not isinstance(content, str):
            raise HarnessError("Each generated file needs a safe relative path and text content.")
        key = name.casefold()
        parents = {str(p) for p in PurePosixPath(key).parents} - {"."}
        if (
            key in seen
            or key in directories
            or parents & seen
            or not key.endswith(extensions)
            or any(p.endswith((" ", ".")) for p in key.split("/"))
        ):
            raise HarnessError(f"Unsupported, reserved, or duplicate generated filename: {name}.")
        if "\0" in content:
            raise HarnessError(f"{name} contains a NUL byte and is not a text file.")
        seen.add(key)
        directories.update(parents)
        _validate_text(name, content)
        files.append({"name": name, "content": content})
    return report.rstrip() + "\n", files


def _validate_text(name: str, content: str) -> None:
    suffix = PurePosixPath(name.lower()).suffix
    if suffix == ".json":
        try:
            json.loads(content, parse_constant=_non_finite)
        except ValueError as exc:
            raise HarnessError(f"{name} is not valid JSON: {exc}.") from exc
    elif suffix in {".csv", ".tsv"}:
        delimiter = "," if suffix == ".csv" else "\t"
        try:
            rows = csv.reader(io.StringIO(content), delimiter=delimiter, strict=True)
            header = next(rows, [])
            if not header or any(len(row) != len(header) for row in rows):
                raise HarnessError(f"{name} needs a header and the same number of fields per row.")
        except csv.Error as exc:
            raise HarnessError(f"{name} could not be parsed: {exc}.") from exc


def _non_finite(value: str) -> None:
    raise ValueError(f"{value} is not a JSON number")
