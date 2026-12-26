from __future__ import annotations

import posixpath
import re
from datetime import UTC, datetime
from typing import Any

import yaml

OKF_PARSER_VERSION = "okf-0.2-1"

INDEX_FILENAME = "index.md"
LOG_FILENAME = "log.md"

MAX_FRONTMATTER_BYTES = 64 * 1024
MAX_LIST_ITEMS = 200
MAX_STRING_CHARS = 2_000
MAX_DEPTH = 6

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_FENCE_RE = re.compile(r"(?ms)^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$")
_LINK_RE = re.compile(r"(?<!!)\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_FOOTNOTE_REF_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_DATE_HEADING_RE = re.compile(r"^#{1,6}\s+(\d{4}-\d{2}-\d{2})\b")
_LIST_ENTRY_RE = re.compile(
    r"^\s*[*+-]\s+\[([^\]]*)\]\(\s*<?([^)\s>]+)>?\s*\)\s*(?:[-–—:]\s*(.*))?$"
)
_ACTION_RE = re.compile(r"^\s*[*+-]\s+\*\*([^*]+)\*\*")
_BACKTICK_PATH_RE = re.compile(r"`([^`\s]+\.md)`")

_KNOWN_KEYS = frozenset(
    {
        "type",
        "title",
        "description",
        "resource",
        "tags",
        "status",
        "stale_after",
        "generated",
        "verified",
        "timestamp",
        "sources",
        "usage_window",
        "runtime",
        "parameters",
        "computation",
        "executor",
        "attester",
        "okf_version",
        "superseded_by",
    }
)

OKF_SIGNAL_KEYS = frozenset(
    {"sources", "generated", "verified", "stale_after", "resource", "runtime", "executor"}
)

VALID_STATUSES = frozenset({"draft", "stable", "deprecated"})


class _StringTimestampLoader(yaml.SafeLoader): ...


_StringTimestampLoader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, bool]:
    text = text.lstrip("﻿")
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return None, text, False
    raw = match.group(1)
    body = text[match.end() :]
    if len(raw.encode("utf-8", errors="ignore")) > MAX_FRONTMATTER_BYTES:
        return None, body, True
    try:
        loaded = yaml.load(raw, Loader=_StringTimestampLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError:
        return None, body, True
    if not isinstance(loaded, dict):
        return None, body, True
    return loaded, body, True


def parse_okf(relative_path: str, text: str) -> dict[str, Any] | None:
    name = posixpath.basename(relative_path.replace("\\", "/")).lower()
    if not name.endswith(".md"):
        return None
    frontmatter, body, had_block = split_frontmatter(text)
    if name == INDEX_FILENAME:
        return _parse_index(frontmatter, body, had_block)
    if name == LOG_FILENAME:
        return _parse_log(body)
    if frontmatter is None:
        return None
    okf_type = frontmatter.get("type")
    if not isinstance(okf_type, str) or not okf_type.strip():
        return None
    return _parse_concept(frontmatter, body)


def _parse_concept(frontmatter: dict[str, Any], body: str) -> dict[str, Any]:
    status_raw = _text(frontmatter.get("status"))
    status = status_raw.lower() if status_raw else "stable"
    generated = _generated(frontmatter)
    verified = normalize_verified(frontmatter.get("verified"))
    result: dict[str, Any] = {
        "role": "concept",
        "parser": OKF_PARSER_VERSION,
        "type": _text(frontmatter.get("type")),
        "title": _text(frontmatter.get("title")),
        "description": _text(frontmatter.get("description")),
        "resource": _text(frontmatter.get("resource")),
        "tags": _tags(frontmatter.get("tags")),
        "status": status,
        "status_declared": status_raw is not None,
        "stale_after": _text(frontmatter.get("stale_after")),
        "generated": generated,
        "verified": verified,
        "trust_tier": trust_tier(verified),
        "sources": _sources(frontmatter.get("sources"), frontmatter.get("usage_window")),
        "links": _body_links(body),
        "citations": _citations(body),
        "signals": sorted(key for key in OKF_SIGNAL_KEYS if key in frontmatter),
    }
    if frontmatter.get("runtime") is not None or result["type"] == "Attested Computation":
        result["computation"] = {
            "runtime": _text(frontmatter.get("runtime")),
            "parameters": _parameters(frontmatter.get("parameters")),
            "computation": _text(frontmatter.get("computation")),
            "executor": _resource_block(frontmatter.get("executor"), with_receipt=True),
            "attester": _resource_block(frontmatter.get("attester")),
            "inline": bool(re.search(r"(?mi)^#{1,6}\s+computation\s*$", body)),
        }
    if successor := _text(frontmatter.get("superseded_by")):
        result["superseded_by"] = successor
    extensions = {
        str(key): _bounded(value)
        for key, value in frontmatter.items()
        if str(key) not in _KNOWN_KEYS
    }
    if extensions:
        result["extensions"] = extensions
    return result


def _parse_index(
    frontmatter: dict[str, Any] | None, body: str, had_block: bool
) -> dict[str, Any] | None:
    version = _text((frontmatter or {}).get("okf_version"))
    if had_block and version is None:
        return None
    entries: list[dict[str, Any]] = []
    section: str | None = None
    for line in _strip_fences(body).splitlines():
        heading = _HEADING_RE.match(line)
        if heading:
            section = heading.group(2).strip()
            continue
        entry = _LIST_ENTRY_RE.match(line)
        if entry is None:
            continue
        entries.append(
            {
                "title": entry.group(1).strip(),
                "target": entry.group(2).strip(),
                "description": (entry.group(3) or "").strip() or None,
                "section": section,
            }
        )
        if len(entries) >= MAX_LIST_ITEMS:
            break
    if version is None and not entries:
        return None
    index: dict[str, Any] = {
        "role": "index",
        "parser": OKF_PARSER_VERSION,
        "okf_version": version,
        "entries": entries,
    }
    if at_least(version, 0, 3):
        about = {k: _text((frontmatter or {}).get(k)) for k in ("title", "description", "license")}
        if any(about.values()):
            index["about"] = {k: v for k, v in about.items() if v}
    return index


def at_least(version: Any, major: int, minor: int) -> bool:
    found = re.match(r"^\s*(\d+)\.(\d+)", str(version or ""))
    return bool(found) and (int(found[1]), int(found[2])) >= (major, minor)


def _parse_log(body: str) -> dict[str, Any] | None:
    entries: list[dict[str, Any]] = []
    date: str | None = None
    for line in _strip_fences(body).splitlines():
        dated = _DATE_HEADING_RE.match(line)
        if dated:
            date = dated.group(1)
            continue
        if date is None or not line.lstrip().startswith(("*", "-", "+")):
            continue
        targets = [target for _text_, target in _LINK_RE.findall(line)]
        targets.extend(_BACKTICK_PATH_RE.findall(line))
        action = _ACTION_RE.match(line)
        entries.append(
            {
                "date": date,
                "action": action.group(1).strip() if action else None,
                "targets": _dedupe(targets),
            }
        )
        if len(entries) >= MAX_LIST_ITEMS:
            break
    if not entries:
        return None
    return {"role": "log", "parser": OKF_PARSER_VERSION, "entries": entries}


def normalize_verified(value: Any) -> list[dict[str, str | None]]:
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[dict[str, str | None]] = []
    for entry in value[:MAX_LIST_ITEMS]:
        if not isinstance(entry, dict):
            continue
        by = _text(entry.get("by"))
        if by is None:
            continue
        out.append({"by": by, "at": _text(entry.get("at"))})
    return out


def trust_tier(verified: list[dict[str, str | None]]) -> str:
    if not verified:
        return "unverified"
    if any(str(entry.get("by") or "").startswith("human:") for entry in verified):
        return "human-reviewed"
    return "machine-confirmed"


def moment(value: Any) -> datetime | None:
    text = str(value or "").strip()
    dated = re.fullmatch(r"\d{4}-\d{2}-\d{2}", text)
    try:
        found = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if found.tzinfo is None:
        return found.replace(tzinfo=UTC) if dated else None
    return found


def current_trust_tier(okf: dict[str, Any]) -> str:
    changed = moment((okf.get("generated") or {}).get("at"))
    current = []
    for event in okf.get("verified") or []:
        at = moment(event.get("at"))
        if at is not None and (changed is None or at >= changed):
            current.append(event)
    return trust_tier(current)


def _generated(frontmatter: dict[str, Any]) -> dict[str, str | None] | None:
    generated = frontmatter.get("generated")
    if isinstance(generated, dict) and _text(generated.get("by")):
        return {"by": _text(generated.get("by")), "at": _text(generated.get("at"))}
    legacy = _text(frontmatter.get("timestamp"))
    if legacy:
        return {"by": None, "at": legacy}
    return None


def _sources(value: Any, usage_window: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    shared_window = _window(usage_window)
    out: list[dict[str, Any]] = []
    for entry in value[:MAX_LIST_ITEMS]:
        if isinstance(entry, str):
            entry = {"resource": entry}
        if not isinstance(entry, dict):
            continue
        resource = _text(entry.get("resource"))
        if resource is None:
            continue
        usage_count = entry.get("usage_count")
        out.append(
            {
                "id": _text(entry.get("id")),
                "resource": resource,
                "title": _text(entry.get("title")),
                "author": _text(entry.get("author")),
                "usage_count": usage_count
                if isinstance(usage_count, int) and not isinstance(usage_count, bool)
                else None,
                "last_modified": _text(entry.get("last_modified")),
                "usage_window": _window(entry.get("usage_window")) or shared_window,
            }
        )
    return out


def _window(value: Any) -> dict[str, str | None] | None:
    if not isinstance(value, dict):
        return None
    window = {"from": _text(value.get("from")), "to": _text(value.get("to"))}
    return window if any(window.values()) else None


def _parameters(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in value[:MAX_LIST_ITEMS]:
        if not isinstance(entry, dict) or _text(entry.get("name")) is None:
            continue
        out.append(
            {
                "name": _text(entry.get("name")),
                "type": _text(entry.get("type")),
                "required": bool(entry.get("required", False)),
            }
        )
    return out


def _resource_block(value: Any, *, with_receipt: bool = False) -> dict[str, Any] | None:
    if isinstance(value, str):
        value = {"resource": value}
    if not isinstance(value, dict) or _text(value.get("resource")) is None:
        return None
    block: dict[str, Any] = {"resource": _text(value.get("resource"))}
    if with_receipt:
        receipt = value.get("receipt")
        block["receipt"] = (
            [str(item) for item in receipt[:MAX_LIST_ITEMS]] if isinstance(receipt, list) else []
        )
    return block


def _tags(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [part for part in re.split(r"[,\s]+", value) if part]
    if not isinstance(value, list):
        return []
    return _dedupe(str(tag).strip() for tag in value[:MAX_LIST_ITEMS] if str(tag).strip())


def _body_links(body: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for text, target in _LINK_RE.findall(_strip_fences(body)):
        target = target.strip()
        if not target or target.startswith("#") or target in seen:
            continue
        seen.add(target)
        out.append({"target": target, "text": text.strip()[:MAX_STRING_CHARS]})
        if len(out) >= MAX_LIST_ITEMS:
            break
    return out


def _citations(body: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for label in _FOOTNOTE_REF_RE.findall(_strip_fences(body)):
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items()))


def _strip_fences(body: str) -> str:
    return _FENCE_RE.sub("", body)


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text[:MAX_STRING_CHARS] if text else None


def _bounded(value: Any, depth: int = 0) -> Any:
    if depth >= MAX_DEPTH:
        return None
    if isinstance(value, dict):
        return {
            str(key)[:MAX_STRING_CHARS]: _bounded(item, depth + 1)
            for key, item in list(value.items())[:MAX_LIST_ITEMS]
        }
    if isinstance(value, (list, tuple)):
        return [_bounded(item, depth + 1) for item in value[:MAX_LIST_ITEMS]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:MAX_STRING_CHARS]


def _dedupe(values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out
