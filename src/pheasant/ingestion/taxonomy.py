from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from typing import Any

logger = logging.getLogger(__name__)

PATH_SEPARATOR = " > "

MAX_HEADINGS_PER_DOCUMENT = 2_000
MAX_TITLE_CHARS = 200
MAX_PATH_CHARS = 500

MAX_HEADING_LINE_CHARS = 120
MAX_TITLE_WORDS = 10
MAX_ORDINAL_PART_DIGITS = 4

_KEYWORD_LEVELS: dict[str, int] = {
    "book": 1,
    "part": 1,
    "title": 1,
    "division": 1,
    "schedule": 1,
    "appendix": 1,
    "annex": 1,
    "exhibit": 1,
    "chapter": 2,
    "subpart": 2,
    "article": 3,
    "section": 3,
    "rule": 3,
    "regulation": 3,
    "clause": 4,
    "step": 4,
    "paragraph": 4,
    "subsection": 5,
}

_KEYWORD_SERIES: dict[str, str] = {
    "book": "division",
    "part": "division",
    "title": "division",
    "division": "division",
    "schedule": "annex",
    "appendix": "annex",
    "annex": "annex",
    "exhibit": "annex",
    "chapter": "chapter",
    "subpart": "chapter",
    "article": "article",
    "section": "section",
    "rule": "rule",
    "regulation": "rule",
    "clause": "clause",
    "step": "step",
    "paragraph": "paragraph",
    "subsection": "section",
}

_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
_LETTER_SERIES = "abcdefghijklmnopqrstuvwxyz"

_ORDINAL = r"[0-9]+(?:\.[0-9]+)*[A-Za-z]?|[IVXLCDM]+|[A-Z]"
_RE_DECIMAL_ORDINAL = re.compile(r"^([0-9]+(?:\.[0-9]+)*)([A-Za-z])?$")
_RE_ROMAN_ORDINAL = re.compile(r"^[IVXLCDM]+$")


@dataclass(frozen=True)
class Ordinal:
    parts: tuple[int, ...]
    series: str
    raw: str
    relative: bool = False
    suffix: str = ""

    @property
    def absolute(self) -> bool:
        return bool(self.parts) and not self.relative

    @property
    def prefix(self) -> tuple[int, ...]:
        return self.parts[:-1]

    def is_prefix_of(self, other: Ordinal) -> bool:
        if not (self.absolute and other.absolute) or self.suffix:
            return False
        return len(self.parts) < len(other.parts) and other.parts[: len(self.parts)] == self.parts

    def key(self) -> tuple:
        return (self.parts, self.suffix)


def _roman_to_int(text: str) -> int | None:
    total = 0
    previous = 0
    for char in reversed(text.upper()):
        value = _ROMAN_VALUES.get(char)
        if value is None:
            return None
        total += -value if value < previous else value
        previous = max(previous, value)
    return total or None


_ROMAN_STARTERS = frozenset("ivx")


def _lettered_position(inner: str) -> int | None:
    if not inner:
        return None
    if len(inner) > 1 and _RE_ROMAN_ORDINAL.match(inner.upper()):
        return _roman_to_int(inner)
    if len(inner) == 1:
        if inner in _ROMAN_STARTERS:
            return _roman_to_int(inner)
        if inner in _LETTER_SERIES:
            return _LETTER_SERIES.index(inner) + 1
    return None


def parse_ordinal(raw: str | None, kind: str, keyword: str | None = None) -> Ordinal | None:
    if not raw:
        return None
    series = _KEYWORD_SERIES.get((keyword or "").lower(), kind)
    text = raw.strip()

    if kind == "lettered":
        position = _lettered_position(text.strip("()").lower())
        if position is None:
            return None
        return Ordinal(parts=(position,), series="lettered", raw=text, relative=True)

    match = _RE_DECIMAL_ORDINAL.match(text)
    if match:
        parts = tuple(int(piece) for piece in match.group(1).split("."))
        return Ordinal(parts=parts, series=series, raw=text, suffix=(match.group(2) or "").upper())

    if _RE_ROMAN_ORDINAL.match(text.upper()):
        value = _roman_to_int(text)
        if value is not None:
            return Ordinal(parts=(value,), series=series, raw=text)

    if len(text) == 1 and text.lower() in _LETTER_SERIES:
        return Ordinal(parts=(_LETTER_SERIES.index(text.lower()) + 1,), series=series, raw=text)
    return None


_RE_MARKDOWN = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_RE_KEYWORD = re.compile(
    rf"^\s*({'|'.join(_KEYWORD_LEVELS)})\s+({_ORDINAL})\s*[-–—:.)]?\s*(.*)$",
    re.IGNORECASE,
)
_RE_SECTION_SYMBOL = re.compile(r"^\s*§{1,2}\s*([0-9]+(?:\.[0-9]+)*[A-Za-z]?)\s*[-–—:.)]?\s*(.*)$")
_RE_NUMBERED = re.compile(r"^\s*([0-9]+(?:\.[0-9]+){0,5})\.?\s+(\S.*)$")
_RE_LETTERED = re.compile(r"^\s*\(([a-z]{1,2}|[ivxlcdm]{1,5})\)\s*(\S.*)$")
_RE_CAPS = re.compile(r"^\s*([A-Z][A-Z0-9][A-Z0-9 ,'&/()\[\].:;–—-]{2,78})\s*$")

RULE_NAMES = ("markdown", "keyword", "code", "numbered", "lettered", "caps")
DEFAULT_RULES: tuple[str, ...] = RULE_NAMES


@dataclass(frozen=True)
class SectionHeading:
    line: int
    level: int
    number: str | None
    title: str
    kind: str
    path: str
    pattern_level: int = 0
    ordinal: Ordinal | None = None

    @property
    def label(self) -> str:
        if self.number and self.title:
            return f"{self.number} {self.title}"
        return self.number or self.title

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "line": self.line,
            "level": self.level,
            "number": self.number,
            "title": self.title,
            "kind": self.kind,
            "path": self.path,
        }
        if self.ordinal is not None:
            payload["ordinal"] = {
                "parts": list(self.ordinal.parts),
                "series": self.ordinal.series,
                "raw": self.ordinal.raw,
                "relative": self.ordinal.relative,
                "suffix": self.ordinal.suffix,
            }
        return payload


def _plausible_heading(title: str, line_text: str) -> bool:
    if len(line_text) > MAX_HEADING_LINE_CHARS:
        return False
    if len(title.split()) > MAX_TITLE_WORDS:
        return False
    if title.rstrip().endswith((",", ";", ":", "and", "or")):
        return False
    if re.search(r"[.!?]\s+\S", title):
        return False
    return True


def _plausible_citation(ordinal: str) -> bool:
    text = ordinal.strip()
    if not text:
        return False
    if any(char.isdigit() for char in text):
        return True
    return text.isupper()


def _classify(raw_line: str) -> tuple[int, str | None, str, str] | None:
    line = raw_line.rstrip()
    if not line.strip():
        return None

    match = _RE_MARKDOWN.match(line)
    if match:
        return len(match.group(1)), None, match.group(2).strip()[:MAX_TITLE_CHARS], "markdown"

    match = _RE_KEYWORD.match(line)
    if match and _plausible_citation(match.group(2)) and _plausible_heading(match.group(3), line):
        keyword, ordinal, title = match.group(1), match.group(2), match.group(3).strip()
        level = _KEYWORD_LEVELS[keyword.lower()]
        number = f"{keyword.title()} {ordinal}"
        return level, number, title[:MAX_TITLE_CHARS], "keyword"

    match = _RE_SECTION_SYMBOL.match(line)
    if match:
        ordinal, title = match.group(1), match.group(2).strip()
        return 3 + ordinal.count("."), f"§ {ordinal}", title[:MAX_TITLE_CHARS], "code"

    match = _RE_NUMBERED.match(line)
    if match:
        ordinal, title = match.group(1), match.group(2).strip()
        if _plausible_heading(title, line) and all(
            len(part) <= MAX_ORDINAL_PART_DIGITS for part in ordinal.split(".")
        ):
            return 3 + ordinal.count("."), ordinal, title[:MAX_TITLE_CHARS], "numbered"

    match = _RE_LETTERED.match(line)
    if match:
        ordinal, title = match.group(1), match.group(2).strip()
        if _plausible_heading(title, line):
            return 6, f"({ordinal})", title[:MAX_TITLE_CHARS], "lettered"

    match = _RE_CAPS.match(line)
    if match:
        title = match.group(1).strip()
        if len(title.split()) >= 2 and _plausible_heading(title, line):
            return 2, None, title[:MAX_TITLE_CHARS], "caps"

    return None


def _continuation_title(lines: list[str], heading_line: int) -> str:
    for offset in range(heading_line, min(heading_line + 2, len(lines))):
        candidate = lines[offset].strip()
        if not candidate:
            continue
        if len(candidate) > MAX_HEADING_LINE_CHARS or len(candidate.split()) > MAX_TITLE_WORDS:
            return ""
        if _classify(lines[offset]) is not None:
            return ""
        if candidate.endswith((".", ";", ",")):
            return ""
        return candidate[:MAX_TITLE_CHARS]
    return ""


def detect_headings(
    text: str,
    *,
    rules: tuple[str, ...] | list[str] = DEFAULT_RULES,
    max_depth: int = 6,
    max_headings: int = MAX_HEADINGS_PER_DOCUMENT,
) -> list[SectionHeading]:
    if not text:
        return []
    enabled = {name for name in rules if name in RULE_NAMES}
    if not enabled:
        return []

    candidates = _disambiguate_lettered(_scan(text, enabled, max_depth, max_headings))
    return _reconcile(candidates)


@dataclass(frozen=True)
class _Candidate:
    line: int
    pattern_level: int
    number: str | None
    title: str
    kind: str
    ordinal: Ordinal | None

    @property
    def label(self) -> str:
        if self.number and self.title:
            return f"{self.number} {self.title}"
        return self.number or self.title


def _scan(
    text: str,
    enabled: set[str],
    max_depth: int,
    max_headings: int,
) -> list[_Candidate]:
    lines = text.splitlines()
    candidates: list[_Candidate] = []
    for index, raw_line in enumerate(lines, start=1):
        classified = _classify(raw_line)
        if classified is None:
            continue
        pattern_level, number, title, kind = classified
        if kind not in enabled:
            continue
        if not title and kind in ("keyword", "code"):
            title = _continuation_title(lines, index)
        if pattern_level > max_depth:
            continue
        if not (number or title):
            continue
        keyword = number.split()[0] if (kind == "keyword" and number) else None
        raw_ordinal = _raw_ordinal(number, kind)
        candidates.append(
            _Candidate(
                line=index,
                pattern_level=pattern_level,
                number=number,
                title=title,
                kind=kind,
                ordinal=parse_ordinal(raw_ordinal, kind, keyword),
            )
        )
        if len(candidates) >= max_headings:
            logger.warning("taxonomy detection hit the %d-heading cap; truncating", max_headings)
            break
    return candidates


def _ambiguous_readings(inner: str) -> tuple[int | None, int | None]:
    letter = _LETTER_SERIES.index(inner) + 1 if inner in _LETTER_SERIES else None
    roman = _roman_to_int(inner) if inner.upper() in _ROMAN_VALUES else None
    return letter, roman


def _disambiguate_lettered(candidates: list[_Candidate]) -> list[_Candidate]:
    resolved: list[_Candidate] = []
    previous: int | None = None
    for candidate in candidates:
        if candidate.kind != "lettered" or candidate.ordinal is None:
            resolved.append(candidate)
            previous = None
            continue
        inner = (candidate.number or "").strip("()").lower()
        letter, roman = _ambiguous_readings(inner) if len(inner) == 1 else (None, None)
        chosen = candidate.ordinal.parts[0] if candidate.ordinal.parts else None
        if previous is not None and letter is not None and roman is not None:
            if letter == previous + 1:
                chosen = letter
            elif roman == previous + 1:
                chosen = roman
        if chosen is not None and chosen != (candidate.ordinal.parts or (None,))[0]:
            candidate = replace(candidate, ordinal=replace(candidate.ordinal, parts=(chosen,)))
        resolved.append(candidate)
        previous = chosen
    return resolved


def _raw_ordinal(number: str | None, kind: str) -> str | None:
    if not number:
        return None
    if kind == "keyword":
        pieces = number.split(None, 1)
        return pieces[1] if len(pieces) > 1 else None
    if kind == "code":
        return number.lstrip("§ ").strip() or None
    return number


def _reconcile(candidates: list[_Candidate]) -> list[SectionHeading]:
    resolved: list[SectionHeading] = []
    parents: list[int | None] = []
    open_chain: list[int] = []
    latest: dict[tuple[int, ...], int] = {}

    for candidate in candidates:
        parent = _prefix_parent(candidate, latest)
        if parent is None:
            parent = _compatible_parent(candidate, resolved, open_chain)

        level = (resolved[parent].level + 1) if parent is not None else 1
        crumbs = [resolved[i].label for i in _ancestry(parents, parent)] + [candidate.label]
        path = PATH_SEPARATOR.join(crumb for crumb in crumbs if crumb)[:MAX_PATH_CHARS]

        resolved.append(
            SectionHeading(
                line=candidate.line,
                level=level,
                number=candidate.number,
                title=candidate.title,
                kind=candidate.kind,
                path=path,
                pattern_level=candidate.pattern_level,
                ordinal=candidate.ordinal,
            )
        )
        index = len(resolved) - 1
        parents.append(parent)
        ordinal = candidate.ordinal
        if ordinal is not None and ordinal.absolute and not ordinal.suffix:
            latest[ordinal.parts] = index
        open_chain = _ancestry(parents, parent) + [index]
    return resolved


def _ancestry(parents: list[int | None], index: int | None) -> list[int]:
    chain: list[int] = []
    cursor = index
    guard = 0
    while cursor is not None and guard <= len(parents):
        chain.append(cursor)
        cursor = parents[cursor] if cursor < len(parents) else None
        guard += 1
    return list(reversed(chain))


def _prefix_parent(candidate: _Candidate, latest: dict[tuple[int, ...], int]) -> int | None:
    ordinal = candidate.ordinal
    if ordinal is None or not ordinal.absolute:
        return None
    prefix = ordinal.prefix
    if not prefix:
        return None
    return latest.get(tuple(prefix))


def _compatible_parent(
    candidate: _Candidate,
    resolved: list[SectionHeading],
    open_chain: list[int],
) -> int | None:
    ordinal = candidate.ordinal
    for index in reversed(open_chain):
        ancestor = resolved[index]
        if ancestor.pattern_level >= candidate.pattern_level:
            continue
        if ordinal is not None and ordinal.absolute:
            other = ancestor.ordinal
            if (
                other is not None
                and other.absolute
                and not other.is_prefix_of(ordinal)
                and not _contains_a_fresh_series(other, ordinal)
            ):
                continue
        return index
    return None


_CONTAINER_SERIES = frozenset({"division", "annex"})


def _contains_a_fresh_series(ancestor: Ordinal, candidate: Ordinal) -> bool:
    return ancestor.series in _CONTAINER_SERIES and candidate.series != ancestor.series


def _parent_path(heading: SectionHeading) -> str:
    if PATH_SEPARATOR not in heading.path:
        return ""
    return heading.path.rsplit(PATH_SEPARATOR, 1)[0]


MAX_LISTED_MISSING = 50


def reconcile_issues(headings: list[SectionHeading]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[SectionHeading]] = {}
    for heading in headings:
        ordinal = heading.ordinal
        if ordinal is None or not ordinal.parts:
            continue
        parent = _parent_path(heading)
        if ordinal.relative:
            key = ("rel", ordinal.series, parent)
        elif ordinal.prefix:
            key = ("path", ordinal.series, ".".join(str(part) for part in ordinal.prefix))
        else:
            key = ("root", ordinal.series, parent)
        groups.setdefault(key, []).append(heading)

    issues: list[dict[str, Any]] = []
    for _key, members in sorted(groups.items()):
        previous: SectionHeading | None = None
        for heading in members:
            assert heading.ordinal is not None
            if heading.ordinal.suffix:
                continue
            if previous is None:
                previous = heading
                continue
            assert previous.ordinal is not None
            before = previous.ordinal.parts[-1]
            current = heading.ordinal.parts[-1]
            common = {
                "series": heading.ordinal.series,
                "parent": _parent_path(heading),
                "after": previous.number,
                "at": heading.number,
                "line": heading.line,
            }
            if current == before:
                issues.append({"kind": "duplicate", **common})
            elif current < before:
                issues.append({"kind": "out_of_order", **common})
            elif current > before + 1:
                issues.append(
                    {
                        "kind": "gap",
                        "missing": list(
                            range(before + 1, min(current, before + 1 + MAX_LISTED_MISSING))
                        ),
                        "missing_count": current - before - 1,
                        **common,
                    }
                )
            if current >= before:
                previous = heading
    return issues


def heading_path_for_line(headings: list[SectionHeading], line: int) -> str | None:
    found: str | None = None
    for heading in headings:
        if heading.line > line:
            break
        found = heading.path
    return found


def taxonomy_tree(headings: list[SectionHeading]) -> list[dict[str, Any]]:
    roots: list[dict[str, Any]] = []
    stack: list[tuple[int, dict[str, Any]]] = []
    for heading in headings:
        node = heading.as_dict()
        node["children"] = []
        while stack and stack[-1][0] >= heading.level:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            roots.append(node)
        stack.append((heading.level, node))
    return roots


def source_taxonomy_enabled(source: Any) -> bool:
    settings = getattr(source, "taxonomy", None)
    return bool(getattr(settings, "enabled", False))


def rules_for_source(source: Any) -> tuple[str, ...]:
    settings = getattr(source, "taxonomy", None)
    configured = list(getattr(settings, "detect", None) or ())
    valid = tuple(name for name in configured if name in RULE_NAMES)
    if configured and not valid:
        logger.warning(
            "taxonomy.detect for source %r names no known rule (%s); using defaults",
            getattr(source, "name", "?"),
            ", ".join(RULE_NAMES),
        )
    return valid or DEFAULT_RULES


def max_depth_for_source(source: Any) -> int:
    settings = getattr(source, "taxonomy", None)
    depth = getattr(settings, "max_depth", 6)
    try:
        return max(1, min(6, int(depth)))
    except (TypeError, ValueError):
        return 6


def headings_for_source(source: Any, text: str) -> list[SectionHeading]:
    if not source_taxonomy_enabled(source):
        return []
    return detect_headings(
        text,
        rules=rules_for_source(source),
        max_depth=max_depth_for_source(source),
    )
