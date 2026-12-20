from __future__ import annotations

import ast
import io
import re
import subprocess
import tokenize

import pytest

from tests.conftest import REPO_ROOT

AREAS = ("src/", "tests/", "extensions/", "scripts/", "deploy/")
EXCLUDED = ("tests/fixtures/",)
DIRECTIVE = re.compile(
    r"#\s*(?:noqa\b|type:|pragma\b|fmt:|nosec\b|pyright:|mypy:|ruff:|pylint:|isort:|flake8:|yapf:)",
    re.I,
)
CODING = re.compile(r"coding[:=]\s*[-\w.]+")


def tracked_python() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "*.py"], cwd=REPO_ROOT, capture_output=True, check=True
    ).stdout.decode()
    return [
        f
        for f in out.splitlines()
        if f.startswith(AREAS) and not f.startswith(EXCLUDED) and (REPO_ROOT / f).is_file()
    ]


def offences(rel: str) -> list[str]:
    text = (REPO_ROOT / rel).read_bytes().decode("utf-8")
    found: list[str] = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type != tokenize.COMMENT:
            continue
        row = token.start[0]
        comment = token.string
        if row == 1 and comment.startswith("#!"):
            continue
        if row <= 2 and CODING.search(comment):
            continue
        if DIRECTIVE.match(comment):
            continue
        found.append(f"{rel}:{row}: comment {comment[:60]!r}")
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        first = node.body[0] if node.body else None
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            found.append(f"{rel}:{first.lineno}: docstring {first.value.value[:60]!r}")
    return found


def test_no_comments_or_docstrings_in_python() -> None:
    found = [line for rel in tracked_python() for line in offences(rel)]
    assert not found, (
        f"{len(found)} comment(s)/docstring(s). Code carries neither (CLAUDE.md rule 5); only "
        "tool directives such as `# noqa` or `# type:` are allowed. Put the reason in docs/, "
        "CLAUDE.md or the commit message. Text a program reads (MCP, route, schema or argparse "
        "descriptions) is an explicit string.\n" + "\n".join(found[:40])
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# why\nx = 1\n", 1),
        ("x = 1  # why\n", 1),
        ('def f():\n    """doc"""\n', 1),
        ('"""module"""\n', 1),
        ("class C:\n    'doc'\n", 1),
        ("x = 1  # noqa: E501\n", 0),
        ("import a  # type: ignore\n", 0),
        ("#!/usr/bin/env python\n# -*- coding: utf-8 -*-\nx = 1\n", 0),
        ('x = "# not a comment"\n', 0),
        ("def f():\n    x = 'string'\n    return x\n", 0),
    ],
)
def test_the_check_sees_what_it_should(source: str, expected: int, tmp_path, monkeypatch) -> None:
    import tests.test_no_comments as module

    (tmp_path / "sample.py").write_bytes(source.encode())
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    assert len(module.offences("sample.py")) == expected
