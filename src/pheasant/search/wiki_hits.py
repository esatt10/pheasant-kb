from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.search.criteria import source_of

ARTIFACTS, FOLDER = "artifacts", "wiki/"
SHOWN = ("published", "held")


def _where(hit: dict[str, Any]) -> tuple[str, str] | None:
    source = source_of(hit)
    path = str(hit.get("relative_path") or hit.get("path") or "")
    if not path:
        node = str(hit.get("artifact_id") or hit.get("node_id") or "")
        parts = node.split(":", 2)
        if len(parts) == 3 and parts[0] in ("file", "chunk", "heading"):
            source, path = source or parts[1], parts[2]
    if not path.startswith(FOLDER) or local_name(source) != ARTIFACTS:
        return None
    return source, path[len(FOLDER) :].split("/", 1)[0]


def _pages(state: Any, keys: set[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
    pairs = sorted(keys)
    rows = state.rows(
        "SELECT p.source_id, p.slug, p.title, p.state, p.sources_json FROM wiki_pages p "
        "JOIN unnest(?::text[], ?::text[]) AS w(source, slug) "
        "ON p.source_id=w.source AND p.slug=w.slug "
        "LEFT JOIN wiki_work k ON k.kb_id=p.kb_id WHERE k.hidden_at IS NULL",
        ([source for source, _slug in pairs], [slug for _source, slug in pairs]),
    )
    return {(str(row["source_id"]), str(row["slug"])): dict(row) for row in rows}


def _acls(state: Any, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], Any]:
    asked = sorted(pairs)
    rows = state.rows(
        "SELECT a.source_id, a.relative_path, a.acl FROM artifacts a "
        "JOIN unnest(?::text[], ?::text[]) AS w(source, path) "
        "ON a.source_id=w.source AND a.relative_path=w.path",
        ([source for source, _path in asked], [path for _source, path in asked]),
    )
    return {(str(row["source_id"]), str(row["relative_path"])): row["acl"] for row in rows}


def settled(
    state: Any,
    groups: tuple[list[dict[str, Any]], ...],
    allowed: Callable[[Any], bool] | None = None,
) -> tuple[list[dict[str, Any]], ...]:
    found = {id(hit): key for group in groups for hit in group if (key := _where(hit))}
    if not found or state is None:
        return groups
    pages = _pages(state, set(found.values()))
    cited = {
        key: [(str(source), str(path)) for source, path in json.loads(page["sources_json"])]
        for key, page in pages.items()
        if page["state"] in SHOWN
    }
    acls = _acls(state, {pair for pairs in cited.values() for pair in pairs}) if allowed else {}

    def kept(hit: dict[str, Any]) -> bool:
        key = found.get(id(hit))
        if key is None:
            return True
        if key not in cited:
            return False
        if allowed and not all(pair not in acls or allowed(acls[pair]) for pair in cited[key]):
            return False
        hit["wiki"] = {
            "slug": key[1],
            "title": pages[key]["title"],
            "citations": [{"source": source, "path": path} for source, path in cited[key]],
        }
        return True

    return tuple([hit for hit in group if kept(hit)] for group in groups)
