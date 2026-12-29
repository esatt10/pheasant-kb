from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

import yaml

from pheasant.drafts import document as doc
from pheasant.services import wiki_store as store

OKF_VERSION = "0.2"
STALE_AFTER = timedelta(days=90)
TYPES = {"entity": "Entity", "type": "Concept type", "topic": "Topic"}
FOLDERS = {"entity": "entities", "type": "types", "topic": "topics"}


def _link_text(value: str) -> str:
    return re.sub(r"[\[\]]", "", " ".join(str(value).split()))


def _path(source: dict[str, Any]) -> str:
    return f"{source['source']}/{source['path']}"


def body(document: dict[str, Any], target: Any) -> str:
    cited = {n for _section, unit in doc.sentences(document) for n in unit["citations"]}
    lines: list[str] = []
    for section in document["sections"]:
        lines += [f"## {section['heading']}", "", doc.markdown_of(section).strip(), ""]
    named = [source for source in document["sources"] if source["index"] in cited]
    if named:
        lines += ["## Sources", ""]
        for source in named:
            label = _link_text(f"{source['source']} · {source['path']}")
            lines.append(f"{source['index']}. [{label}]({target(source)})")
        lines.append("")
    return "\n".join(lines)


def front(page: dict[str, Any], document: dict[str, Any], stale: int) -> dict[str, Any]:
    made = str(document.get("updated_at") or document["created_at"])
    until = (datetime.fromisoformat(made) + STALE_AFTER).date().isoformat()
    cited = {n for _section, unit in doc.sentences(document) for n in unit["citations"]}
    held = {
        "type": TYPES.get(page["kind"], "Topic"),
        "title": page["title"],
        "description": store.summary_of(document),
        "tags": ["wiki"],
        "status": "draft" if stale else "stable",
        "stale_after": until,
        "generated": {"by": "pheasant/wiki-writer", "at": made},
        "sources": [
            {"id": str(source["index"]), "resource": source.get("url") or _path(source)}
            for source in document["sources"]
            if source["index"] in cited
        ],
    }
    return {key: value for key, value in held.items() if value}


def _with_front(held: dict[str, Any], text: str) -> str:
    said = yaml.safe_dump(held, allow_unicode=True, sort_keys=False, width=1000)
    return f"---\n{said}---\n\n{text.rstrip()}\n"


def _stale(document: dict[str, Any]) -> int:
    return sum(1 for _section, unit in doc.sentences(document) if unit.get("stale"))


def concept(page: dict[str, Any], document: dict[str, Any], target: Any) -> str:
    text = f"# {_link_text(page['title'])}\n\n{body(document, target)}"
    return _with_front(front(page, document, _stale(document)), text)


def indexed(record: dict[str, Any]) -> str:
    from pheasant.services.artifact_evidence import target

    document = store.shown(record["payload"]) or record["payload"]["draft"]
    return concept(record["payload"]["wiki"], document, target)


def _resource(source: dict[str, Any]) -> str:
    return str(source.get("url") or f"pheasant://{quote(_path(source))}")


def files(title: str, pages: list[dict[str, Any]], plan: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    listed: dict[str, list[str]] = {}
    logged: dict[str, list[str]] = {}
    for page in pages:
        folder = FOLDERS.get(page["kind"], "topics")
        path = f"{folder}/{page['slug']}.md"
        found.append((path, concept(page, page["document"], _resource)))
        says = _link_text(store.summary_of(page["document"]))[:160]
        listed.setdefault(folder, []).append(
            f"* [{_link_text(page['title'])}]({path}) - {says or 'A page'}"
        )
        for entry in page["log"]:
            logged.setdefault(str(entry["at"])[:10], []).append(
                f"* **{str(entry['did']).capitalize()}** [{_link_text(page['title'])}]({path})"
            )
    lines = []
    for folder in sorted(listed):
        lines += [f"## {folder.capitalize()}", "", *sorted(listed[folder]), ""]
    index = f"# {_link_text(title)}\n\n" + "\n".join(lines)
    found.append(("index.md", _with_front({"okf_version": OKF_VERSION}, index)))
    log = ["# What changed", ""]
    for day in sorted(logged, reverse=True):
        log += [f"## {day}", "", *logged[day], ""]
    found.append(("log.md", "\n".join(log).rstrip() + "\n"))
    chosen = {
        "pinned": plan.get("pinned") or [],
        "dropped": plan.get("dropped") or [],
        "notes": plan.get("notes") or {},
    }
    found.append(("wiki.yaml", yaml.safe_dump(chosen, allow_unicode=True, sort_keys=False)))
    return found


def packed(found: list[tuple[str, str]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path, text in sorted(found):
            entry = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            bundle.writestr(entry, text.encode("utf-8"))
    return out.getvalue()
