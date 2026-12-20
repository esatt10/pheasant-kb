from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import cache


@dataclass(frozen=True)
class Syntax:
    line_comments: tuple[str, ...] = ("//",)
    block_comments: tuple[tuple[str, str], ...] = (("/*", "*/"),)
    quotes: tuple[str, ...] = ('"', "'")
    hash_needs_space: bool = False


C_LIKE = Syntax()
JS = Syntax(quotes=('"', "'", "`"))
GO = Syntax(quotes=('"', "`", "'"))
TRIPLE = Syntax(quotes=('"""', '"', "'"))
DART = Syntax(quotes=("'''", '"""', '"', "'"))
RUST = Syntax(quotes=('"',))
CSHARP = Syntax(quotes=('"', "'"))
HASH = Syntax(line_comments=("#",), block_comments=(), quotes=('"', "'"))
ELIXIR = Syntax(line_comments=("#",), block_comments=(), quotes=('"""', '"', "'"))
SHELL = Syntax(line_comments=("#",), block_comments=(), quotes=('"', "'"), hash_needs_space=True)
PHP = Syntax(line_comments=("//", "#"), quotes=('"', "'"))
HASKELL = Syntax(line_comments=("--",), block_comments=(("{-", "-}"),), quotes=('"',))
LUA = Syntax(line_comments=("--",), block_comments=(("--[[", "]]"),), quotes=('"', "'"))
LISP = Syntax(line_comments=(";",), block_comments=(), quotes=('"',))
ERLANG = Syntax(line_comments=("%",), block_comments=(), quotes=('"',))
ZIG = Syntax(block_comments=(), quotes=('"', "'"))


def mask(text: str, syntax: Syntax) -> tuple[str, str]:
    token, kinds = _tokens(syntax)
    keep: list[str] = []
    bare: list[str] = []
    n = len(text)
    pos = 0
    while pos < n:
        match = token.search(text, pos)
        if match is None:
            keep.append(text[pos:])
            bare.append(text[pos:])
            break
        start = match.start()
        if start > pos:
            keep.append(text[pos:start])
            bare.append(text[pos:start])
        opener = match.group()
        kind, closer = kinds[opener]
        if kind == "block":
            end = text.find(closer, match.end())
            end = n if end < 0 else end + len(closer)
            blanked = _blank(text[start:end])
            keep.append(blanked)
            bare.append(blanked)
        elif kind == "line":
            end = text.find("\n", start)
            end = n if end < 0 else end
            blanked = _blank(text[start:end])
            keep.append(blanked)
            bare.append(blanked)
        else:
            body_end, end = _string_end(text, match.end(), opener)
            keep.append(text[start:end])
            bare.append(opener + _blank(text[match.end() : body_end]) + text[body_end:end])
        pos = end
    return "".join(keep), "".join(bare)


@cache
def _tokens(syntax: Syntax) -> tuple[re.Pattern[str], dict[str, tuple[str, str]]]:
    kinds: dict[str, tuple[str, str]] = {}
    for opener, closer in syntax.block_comments:
        kinds.setdefault(opener, ("block", closer))
    for marker in syntax.line_comments:
        kinds.setdefault(marker, ("line", ""))
    for quote in syntax.quotes:
        kinds.setdefault(quote, ("string", quote))
    alternatives = []
    for opener in sorted(kinds, key=len, reverse=True):
        escaped = re.escape(opener)
        if opener == "#" and syntax.hash_needs_space:
            escaped = r"(?:(?<=\s)|^)#"
        alternatives.append(escaped)
    return re.compile("|".join(alternatives), re.MULTILINE), kinds


@cache
def _string_body(quote: str) -> re.Pattern[str]:
    if len(quote) == 1:
        return re.compile(rf"(?:\\[\s\S]|[^\\{re.escape(quote)}\n])*")
    return re.compile(rf"(?:\\[\s\S]|(?!{re.escape(quote)})[\s\S])*")


def _string_end(text: str, start: int, quote: str) -> tuple[int, int]:
    body_end = _string_body(quote).match(text, start).end()
    if text.startswith(quote, body_end):
        return body_end, body_end + len(quote)
    return body_end, body_end


_NOT_NEWLINE = re.compile(r"[^\n]")


def _blank(value: str) -> str:
    return _NOT_NEWLINE.sub(" ", value)


class Lines:
    def __init__(self, text: str) -> None:
        self._starts = [0] + [k + 1 for k, ch in enumerate(text) if ch == "\n"]

    def of(self, offset: int) -> int:
        return bisect_right(self._starts, offset)

    @property
    def count(self) -> int:
        return len(self._starts)


MAX_SIGNATURE_CHARS = 2000


def pairs(masked: str, opener: str, closer: str) -> dict[int, int]:
    matched: dict[int, int] = {}
    stack: list[int] = []
    for k, ch in enumerate(masked):
        if ch == opener:
            stack.append(k)
        elif ch == closer and stack:
            matched[stack.pop()] = k
    return matched


def brace_end(masked: str, start: int, braces: dict[int, int]) -> int | None:
    window = masked[start : start + MAX_SIGNATURE_CHARS]
    found = _BODY_OR_STOP.search(window)
    if found is None or found.group() != "{":
        return None
    return braces.get(start + found.start())


_BODY_OR_STOP = re.compile(r"\{|;|\n[ \t]*\n")


def paren_end(open_at: int, parens: dict[int, int]) -> int | None:
    return parens.get(open_at)


def indent_end(lines: list[str], start_line: int) -> int:
    head = lines[start_line - 1]
    indent = len(head) - len(head.lstrip())
    last = start_line
    for number in range(start_line + 1, len(lines) + 1):
        line = lines[number - 1]
        stripped = line.strip()
        if not stripped:
            continue
        current = len(line) - len(line.lstrip())
        if current <= indent:
            if stripped == "end" or stripped.startswith("end "):
                return number
            return last
        last = number
    return last
