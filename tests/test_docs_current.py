from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METHODS = {"get", "post", "put", "patch", "delete"}
ENTRY = ("README.md", "docs/index.md", "CLAUDE.md", "AGENTS.md")
LINK = re.compile(r"\]\(([^)\s]+)\)")
FENCE = re.compile(r"^```.*?^```", re.M | re.S)


def _tracked() -> set[str]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return {name for name in listed if (ROOT / name).exists()}


def _shape(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path.split("?")[0]).rstrip("/")


def _routes() -> set[str]:
    found: set[str] = set()
    for base in (ROOT / "src", *sorted((ROOT / "extensions").glob("*/src"))):
        for file in base.rglob("*.py"):
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                for mark in node.decorator_list:
                    if not (
                        isinstance(mark, ast.Call)
                        and isinstance(mark.func, ast.Attribute)
                        and mark.func.attr in METHODS
                        and mark.args
                        and isinstance(mark.args[0], ast.Constant)
                    ):
                        continue
                    path = str(mark.args[0].value)
                    if path.startswith("/") and not path.startswith("/internal"):
                        found.add(_shape(path))
    return found - {""}


def _links(name: str) -> list[str]:
    text = re.sub(r"`[^`\n]*`", "", FENCE.sub("", (ROOT / name).read_text(encoding="utf-8")))
    return [link for link in LINK.findall(text) if not re.match(r"\w+:", link)]


def _target(page: str, link: str) -> str:
    path = link.partition("#")[0]
    joined = os.path.join(os.path.dirname(page), path) if path else page
    return os.path.normpath(joined).replace("\\", "/")


def test_every_route_is_in_the_http_reference() -> None:
    text = (ROOT / "docs/reference/http-api.md").read_text(encoding="utf-8")
    documented = {_shape(path) for path in re.findall(r"(/[a-zA-Z0-9_\-/{}:.]+)", text)}
    routes = _routes()
    assert len(routes) > 300
    assert sorted(routes - documented) == []


def test_every_mcp_tool_is_documented() -> None:
    surface = json.loads((ROOT / "tests/fixtures/mcp_surface.json").read_text(encoding="utf-8"))
    tools = surface["all"]["tools"]
    names = {tool if isinstance(tool, str) else tool["name"] for tool in tools}
    pages = "\n".join(
        page.read_text(encoding="utf-8") for page in sorted((ROOT / "docs").rglob("*.md"))
    )
    assert len(names) > 100
    assert sorted(name for name in names if f"`{name}" not in pages) == []


def test_relative_links_resolve_and_no_page_is_orphaned() -> None:
    files = _tracked()
    folders = {str(Path(name).parent).replace("\\", "/") for name in files}
    folders |= {str(up).replace("\\", "/") for name in files for up in Path(name).parents}
    pages = sorted(
        name
        for name in files
        if name.endswith(".md")
        and not name.startswith(("tests/", "examples/", "docs/proposals/20"))
    )
    broken, reached = [], {page: set() for page in pages}
    for page in pages:
        for link in _links(page):
            target = _target(page, link)
            if target not in files and target not in folders:
                broken.append(f"{page}: {link}")
            elif target in reached:
                reached[page].add(target)
    assert broken == []

    seen, queue = set(), [page for page in ENTRY if page in reached]
    while queue:
        page = queue.pop()
        if page not in seen:
            seen.add(page)
            queue.extend(reached[page])
    assert sorted(page for page in pages if page.startswith("docs/") and page not in seen) == []
