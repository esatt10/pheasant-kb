"""Keep a report and its generated files in the same verified candidate."""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import PurePosixPath
from typing import Any

from pheasant.ingestion.content_types import CODE_LANGUAGES, is_text_file
from pheasant.services import artifact_binary
from pheasant_harness.common import HarnessError

_MARKER = "\n```pheasant-files\n"
_PATH = re.compile(r"\.?[A-Za-z0-9_][A-Za-z0-9_. -]*(?:/\.?[A-Za-z0-9_][A-Za-z0-9_. -]*)*")
_RESERVED = {"readme.md", "report.html", "report.md"}
_NAMED_FORMATS = {
    "plain text": ".txt",
    "markdown": ".md",
    "csv": ".csv",
    "tsv": ".tsv",
    "json": ".json",
    "html": ".html",
    "pdf": ".pdf",
    "word document": ".docx",
    "docx": ".docx",
    "png": ".png",
    "jpeg": ".jpg",
    "jpg": ".jpg",
    "webp": ".webp",
    "gif": ".gif",
    "svg": ".svg",
}
_AUTHORING = re.compile(
    r"\b(?:build|create|draw|generate|produce|render|export|save|write|make)\b", re.I
)
_INPUT_FORMAT_PREFIX = re.compile(
    r"\b(?:from|using|per|based on|according to|refer to|read)\s+"
    r"(?:(?:the|a|an)\s+)?[\x60\x27\x22]?$"
)


_CODE_FORMATS = {}
for _suffix, _language in CODE_LANGUAGES.items():
    _CODE_FORMATS.setdefault(_language, _suffix)
_CODE_FORMATS.update({"c++": ".cpp", "cpp": ".cpp", "c#": ".cs", "objective-c": ".m"})
PYTHON_MODE = "python"


def supports(name: str) -> bool:
    return is_text_file(name) or PurePosixPath(name).suffix.lower() in {
        ".htm",
        ".svg",
        *artifact_binary.MEDIA_TYPES,
    }


def _mentions_output(question: str, match: re.Match) -> bool:
    return not _INPUT_FORMAT_PREFIX.search(question[: match.start()])


def requested_formats(question: str) -> set[str]:
    """Recognize explicit outputs without treating every mentioned language as a file."""
    if not _AUTHORING.search(question):
        return set()
    question = question.lower()
    formats = {
        PurePosixPath(match.group()).suffix or match.group()
        for match in re.finditer(r"(?<![\w.-])(?:[\w./-]+)?\.[a-z][\w-]*\b", question)
        if _mentions_output(question, match)
        and supports(match.group() if not match.group().startswith(".") else f"file{match.group()}")
    }
    formats.update(
        suffix
        for label, suffix in _NAMED_FORMATS.items()
        if any(
            _mentions_output(question, match)
            for match in re.finditer(rf"(?<![\w.-]){label}\b", question)
        )
    )
    if re.search(r"\b(?:an? |one |the )?(?:image|illustration|picture)\b", question) and not (
        formats & {".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
    ):
        formats.add(".png")
    formats.update(
        suffix
        for language, suffix in _CODE_FORMATS.items()
        if not any(_CODE_FORMATS.get(CODE_LANGUAGES.get(current)) == suffix for current in formats)
        and re.search(
            rf"\b{re.escape(language)}\s+(?:code|script|program|module|source)\b", question
        )
    )
    if ".jpeg" in formats:
        formats.discard(".jpg")
    if re.search(r"\b(?:as|in|for)\s+(?:microsoft\s+)?word\b", question):
        formats.add(".docx")
    return formats


def describe(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower()
    language = CODE_LANGUAGES.get(suffix)
    if language:
        return f"{language.capitalize()} source."
    return {
        ".md": "Markdown document.",
        ".txt": "Plain-text document.",
        ".csv": "Comma-separated data.",
        ".tsv": "Tab-separated data.",
        ".json": "Structured JSON data.",
        ".html": "Standalone web page.",
        ".pdf": "PDF document.",
        ".docx": "Editable Word document.",
        ".svg": "Vector illustration.",
    }.get(suffix, "Image." if artifact_binary.media_type(name) else "Project file.")


def python_requested(request: dict) -> bool:
    return (
        request.get("workload") == "build_content"
        and (request.get("output") or {}).get("sandbox") == PYTHON_MODE
    )


def pack(markdown: str, files: Any) -> str:
    return markdown.rstrip() + _MARKER + json.dumps(files, ensure_ascii=True) + "\n```\n"


def unpack(markdown: str) -> tuple[str, list[dict[str, str]]]:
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
            or not supports(key)
            or any(p.endswith((" ", ".")) for p in key.split("/"))
        ):
            raise HarnessError(f"Unsupported, reserved, or duplicate generated filename: {name}.")
        if "\0" in content:
            raise HarnessError(f"{name} contains a NUL byte and is not a text file.")
        seen.add(key)
        directories.update(parents)
        _validate_text(name, content)
        description = file.get("description")
        files.append(
            {
                "name": name,
                "content": content,
                "description": " ".join(description.split())[:240]
                if isinstance(description, str) and description.strip()
                else describe(name),
            }
        )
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
    elif suffix == ".svg":
        from xml.etree.ElementTree import ParseError, fromstring

        try:
            if "<!DOCTYPE" in content.upper() or fromstring(content).tag not in {
                "svg",
                "{http://www.w3.org/2000/svg}svg",
            }:
                raise HarnessError(f"{name} must contain an SVG image.")
        except ParseError as exc:
            raise HarnessError(f"{name} is not valid SVG.") from exc


def _non_finite(value: str) -> None:
    raise ValueError(f"{value} is not a JSON number")


def materialize(markdown: str) -> tuple[str, dict, list[dict]]:
    from pheasant_harness import diagrams, file_render

    report, files = unpack(markdown)
    report, diagram = diagrams.split(report)
    outputs = [file_render.prepare(file) for file in files]
    if diagram and not outputs:
        spec = diagram["visual"]["diagram"]
        outputs.append(
            {
                "name": "architecture.json",
                "content": json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
                "description": "Editable diagram data with labels, connections, and sources.",
            }
        )
        if spec.get("nodes"):
            outputs.insert(
                0,
                file_render.binary(
                    "architecture.png",
                    file_render.architecture(spec),
                    "Architecture image showing the system components and their connections.",
                ),
            )
        title, _, _ = report.partition("\n")
        intro = "This diagram maps the components and relationships described by the cited sources."
        report = report.replace(title, f"{title}\n\n{intro}", 1)
    return report, diagram, outputs


def report_with_files(report: str, files: list[dict]) -> str:
    if not files:
        return report
    lines = [
        f"- **`{file['name']}`** — {file.get('description') or describe(file['name'])}"
        for file in files
    ]
    description = "- **`report.md`** — Overview of the deliverable and its files."
    return report.rstrip() + "\n\n## Files created\n\n" + "\n".join([*lines, description]) + "\n"
