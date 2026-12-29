from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import InvalidRequest

MOST = 25
READABLE, READING, UNREADABLE, GONE = "searchable", "reading", "unreadable", "removed"
SAID = {
    READABLE: "Searchable",
    READING: "Being read",
    UNREADABLE: "Could not be read",
    GONE: "Taken out",
}


def targets_of(raw: Any) -> list[dict[str, str]]:
    held = raw if isinstance(raw, list) else [raw]
    found: dict[str, dict[str, str]] = {}
    for one in held:
        given = one if isinstance(one, dict) else {"address": one}
        address = str(given.get("address") or "").strip()
        if not address or any(char.isspace() for char in address):
            raise InvalidRequest("Each source needs an exact address.")
        kept = {"address": address}
        for name, most in (("title", 200), ("why", 240)):
            if said := " ".join(str(given.get(name) or "").split())[:most]:
                kept[name] = said
        found.setdefault(address, kept)
    if not 0 < len(found) <= MOST:
        raise InvalidRequest(f"Name 1 to {MOST} addresses.")
    return list(found.values())


def _held(context: ServiceContext, kb_id: str) -> dict[str, str]:
    held: dict[str, str] = {}
    rows = context.state.rows("SELECT name, config_json FROM sources")
    for row in kb_scope.visible_rows(context, kb_id, list(rows), key="name"):
        if context.state.source_removed(row["name"]):
            continue
        config = json.loads(row["config_json"] or "{}")
        repo = config.get("repo") or {}
        cloned = None if repo.get("clone_ref") else repo.get("clone_url")
        for address in [*(config.get("urls") or []), cloned]:
            if address:
                held[_plain(address)] = str(row["name"])
    return held


def _plain(address: Any) -> str:
    return str(address).strip().rstrip("/").removesuffix(".git")


def files_in(context: ServiceContext, address: str) -> int | None:
    from pheasant.targets import TargetError, resolve_targets

    base = Path(context.config.pheasant.workspace_root)
    try:
        [target] = resolve_targets(
            [address], clone_root=base / "sources", workspace=base / "external"
        )
    except (TargetError, ValueError) as exc:
        raise InvalidRequest(f"{address}: {exc}") from exc
    return 1 if target.urls and str(target.type) in {"web_collection", "api"} else None


def cost_says(context: ServiceContext, addresses: Iterable[str]) -> str:
    from pheasant.services import address_check

    counts = [files_in(context, one) for one in addresses]
    pages = sum(one for one in counts if one)
    told = address_check.estimate(context, pages) if pages else None
    cost = told["cost"]["meaning"] if told else 0.0
    unknown = sum(1 for one in counts if one is None)
    if cost is None:
        said = "Not known: the embedding model has no price"
    elif cost < 0.01:
        said = "Under 1 cent"
    else:
        said = f"About ${cost:.2f}"
    if unknown:
        larger = "1 larger source" if unknown == 1 else f"{unknown} larger sources"
        said = f"{said} for the pages. {larger} cost more, by size" if pages else "Depends on size"
    return f"{said}, once, to index"


def card_rows(
    context: ServiceContext, kb_id: str, targets: list[dict[str, str]]
) -> tuple[list[dict[str, Any]], list[str]]:
    held = _held(context, kb_id)
    items, warnings = [], []
    for one in targets:
        there = held.get(_plain(one["address"]))
        item = {**one, **({"already_in": local_name(there)} if there else {})}
        items.append(item)
    if known := sum(1 for one in items if "already_in" in one):
        warnings.append(f"{known} of these are already there and stay as they are.")
    return items, warnings


def add(
    context: ServiceContext, kb_id: str, targets: list[dict[str, str]], from_web: bool
) -> dict[str, Any]:
    from pheasant.services import archive, quick_add

    before = _held(context, kb_id)
    names = {str(row["name"]) for row in context.state.rows("SELECT name FROM sources")}
    names = {name for name in names if not context.state.source_removed(name)}
    fresh = [one["address"] for one in targets if _plain(one["address"]) not in before]
    if not fresh:
        return {"says": "They were all there already, so nothing changed.", "added": []}
    request = quick_add.AddTargetRequest(target="", knowledge_base=kb_id, actor="chat")
    done = quick_add.add_many(context, request, fresh, count=False, allow_private=not from_web)
    refused = {str(one["address"]): str(one["message"] or "") for one in done["refused"]}
    extended = set(done["extended"])
    placed = done["placed"]
    added = [
        {"address": address, "source": source, "joined": source in extended}
        for address, source in placed.items()
        if source in extended or source not in names
    ]
    for source in dict.fromkeys(one["source"] for one in added):
        archive._indexing(context).start_sync(source)
    count = "1 source is" if len(added) == 1 else f"{len(added)} sources are"
    says = f"{count} added and being read now." if added else "Nothing was added."
    if len(added) < len(placed):
        says += " The rest were there already, so they stay as they are."
    if not added and placed and not refused:
        says = "They were all there already, so nothing changed."
    if refused:
        says += " Not added: " + "; ".join(f"{one}: {why}" for one, why in refused.items())
    return {"says": says, "added": added, "refused": refused}


def progress(context: ServiceContext, added: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for one in added:
        source, address = str(one["source"]), str(one["address"])
        rows.append({**one, "source_name": local_name(source), **_state(context, source, address)})
    return rows


def _state(context: ServiceContext, source: str, address: str) -> dict[str, str]:
    from pheasant.sync import health

    row = context.state.get_source(source)
    if row is None or context.state.source_removed(source):
        return {"state": GONE, "says": SAID[GONE]}
    config = json.loads(row["config_json"] or "{}")
    urls = config.get("urls") or []
    if urls and address not in urls:
        return {"state": GONE, "says": SAID[GONE]}
    found = context.state.rows(
        "SELECT COUNT(DISTINCT a.id) AS n FROM artifacts a JOIN chunks c ON c.artifact_id=a.id "
        "WHERE a.source_id=?" + (" AND a.path=?" if urls else ""),
        (source, address) if urls else (source,),
    )
    if int(found[0]["n"]):
        return {"state": READABLE, "says": SAID[READABLE]}
    failures = health.current_failures(context.state, dict(row))
    for path, (uri, error) in (failures.items if failures else {}).items():
        if address in (path, uri):
            return {
                "state": UNREADABLE,
                "says": f"{SAID[UNREADABLE]}: {error or 'no reason given'}",
            }
    return {"state": READING, "says": SAID[READING]}


def take_back(context: ServiceContext, kb_id: str, added: list[dict[str, Any]]) -> dict[str, Any]:
    from pheasant.services import manage_talk, source_urls

    left: list[str] = []
    gone = 0
    for source in dict.fromkeys(str(one["source"]) for one in added):
        mine = [str(one["address"]) for one in added if one["source"] == source]
        row = context.state.get_source(source)
        if row is None or context.state.source_removed(source):
            gone += len(mine)
            continue
        urls = [str(one) for one in json.loads(row["config_json"] or "{}").get("urls") or []]
        others = [one for one in urls if one not in mine]
        if others:
            source_urls.edit_urls(
                context,
                source_urls.UrlEditRequest(source, remove=mine, knowledge_base=kb_id),
            )
        elif urls or len(mine) == 1:
            manage_talk._drop(context, source)
        else:
            left += mine
            continue
        gone += len(mine)
    count = "1 source is" if gone == 1 else f"{gone} sources are"
    says = f"{count} taken out again. Everything else stays as it was."
    if left:
        says += f" Still there: {', '.join(left)}."
    return {"says": says}
