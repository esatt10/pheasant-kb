from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import PermissionDenied
from pheasant.services import ServiceContext, agent_scope, manage_hear, virtual_kbs
from pheasant.services.errors import InvalidRequest, ServiceError

logger = logging.getLogger(__name__)
WEB = "web"
WEB_SAYS = (
    "- web: search the internet for pages, with their exact address and what they say. Fields: "
    "query (use the words of the person)"
)
MOST_BASES = 25
MOST_GUIDED = 12
MOST_TOPICS = 8
MOST_TITLES = 6
MOST_ROWS = 25
MOST_PASSAGES = 5
MOST_TEXT = 500
MOST_SIZE = 14_000
CUTS = (30, 14, 7, 3)
RUN_SAYS = ("status", "finished_at", "indexed", "removed", "unreadable", "error")
_NOISE = frozenset({"principal", "generation", "digest", "portability", "settings", "pacing"})
Values = dict[str, Any]


@dataclass(frozen=True)
class Asked:
    context: ServiceContext
    scope: agent_scope.Scope
    principal: str | None = None
    until: float = float("inf")

    @property
    def late(self) -> bool:
        return time.monotonic() >= self.until


def _overview(asked: Asked, kb_id: str) -> dict[str, Any]:
    from pheasant.services import inventory

    return inventory.overview(asked.context, kb_id, asked.principal)


def _titles(asked: Asked, kb_id: str, **values: Any) -> list[dict[str, Any]]:
    from pheasant.services import inventory

    request = inventory.DocumentsRequest(
        knowledge_base=kb_id, principal=asked.principal, order="recent", **values
    )
    return inventory.documents(asked.context, request)["documents"]


def _topics(asked: Asked, kb_id: str, source: str) -> list[str]:
    from pheasant.services import source_guides

    found = source_guides.guide(asked.context, source, kb_id, asked.principal)
    half = MOST_TOPICS // 2
    named = [one.get("entity") for one in found["entities"][:half]]
    named += [one.get("heading") for one in found["headings"][:half]]
    return list(dict.fromkeys(str(one) for one in named if one))


def _failed(status: Any) -> bool:
    from pheasant.job_snapshots import FAILED_SYNC_STATUSES

    said = str(status or "")
    return said in FAILED_SYNC_STATUSES or "error" in said


def _contents(asked: Asked, kb_id: str, _values: Values) -> dict[str, Any]:
    held = _overview(asked, kb_id)
    ranked = sorted(
        held["sources"], key=lambda one: (not _failed(one["status"]), -one["documents"])
    )
    sources = []
    for at, one in enumerate(ranked):
        shown = {
            "source": local_name(one["name"]),
            "kind": one["type"],
            "documents": one["documents"],
            "status": one["status"],
            "readable_percent": one["health_percent"],
            "last_indexed_at": one["last_indexed_at"],
        }
        if at < MOST_GUIDED and one["documents"] and not asked.late:
            shown["about"] = _topics(asked, kb_id, one["name"])
        sources.append(shown)
    recent = _titles(asked, kb_id, limit=MOST_TITLES) if held["totals"]["documents"] else []
    return {
        "description": held["description"],
        "totals": held["totals"],
        "file_kinds": held["by_extension"],
        "last_indexed_at": held["last_indexed_at"],
        "sources": sources,
        "newest_documents": [one["path"] for one in recent],
    }


def _named_source(asked: Asked, kb_id: str, values: Values) -> str | None:
    said = str(values.get("source") or "").strip()
    if not said:
        return None
    found = manage_hear._source(asked.context, kb_id, said)
    if found is None:
        raise InvalidRequest(f"There is no source called {said} here.")
    return found


def _documents(asked: Asked, kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import inventory

    contains = str(values.get("contains") or "").strip() or None
    request = inventory.DocumentsRequest(
        knowledge_base=kb_id,
        source_name=_named_source(asked, kb_id, values),
        path_contains=contains,
        order="path" if values.get("order") == "path" else "recent",
        limit=MOST_ROWS,
        principal=asked.principal,
    )
    found = inventory.documents(asked.context, request)
    return {"total": found["total"], "documents": found["documents"]}


def _syncs(asked: Asked, kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import sync_pipelines

    only = _named_source(asked, kb_id, values)
    status = {one["name"]: one["status"] for one in _overview(asked, kb_id)["sources"]}
    found = sync_pipelines.pipelines(asked.context, kb_id)
    rows = []
    for one in found["pipelines"]:
        if only not in (None, one["name"]):
            continue
        last, said = one["last_run"] or {}, status.get(one["name"])
        rows.append(
            {
                "source": local_name(one["name"]),
                "last_sync_failed": _failed(said),
                "status": said or "never read",
                "documents": int(one["documents"] or 0),
                "schedule": one["schedule"].get("label") or one["state"],
                "last_sync": {key: last.get(key) for key in RUN_SAYS},
                "running": bool(one["running"]),
                "waiting": len(one["queued"]),
                "next_sync": one["next_run"],
                "readable_percent": (one["health"] or {}).get("percent"),
            }
        )
    rows.sort(key=lambda row: not row["last_sync_failed"])
    failed = [row["source"] for row in rows if row["last_sync_failed"]]
    return {"failed_sources": failed or "none", "sources_checked": len(rows), "sources": rows}


def _problems(asked: Asked, kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import quality

    request = quality.QualityRequest(
        knowledge_base=kb_id,
        source_name=_named_source(asked, kb_id, values),
        limit=MOST_ROWS,
        principal=asked.principal,
    )
    found = quality.quality_issues(asked.context, request)
    return {"totals": found["totals"], "files": found["issues"]}


def _unanswered(asked: Asked, kb_id: str, _values: Values) -> dict[str, Any]:
    from pheasant.services import gaps

    found = gaps.list_gaps(asked.context, gaps.GapQuery(knowledge_base=kb_id, limit=MOST_ROWS))
    return {key: found[key] for key in ("enabled", "reason", "total", "window_days", "gaps")}


def _usage(asked: Asked, kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import document_uses

    days = values.get("days")
    query = document_uses.UseQuery(
        source_name=_named_source(asked, kb_id, values),
        days=int(days) if str(days or "").isdigit() else 30,
        sort="unused" if values.get("sort") in ("least", "never") else "cited",
        limit=MOST_ROWS,
        knowledge_base=kb_id,
        principal=asked.principal,
    )
    return document_uses.usage(asked.context, query)


def _watches(asked: Asked, _kb_id: str, _values: Values) -> dict[str, Any]:
    from pheasant.services import watches

    return watches.list_watches(asked.context, asked.principal, limit=MOST_ROWS)


def _reports(asked: Asked, _kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import artifacts

    said = str(values.get("contains") or "").strip() or None
    return artifacts.list_artifacts(asked.context, asked.principal, limit=MOST_ROWS, q=said)


def _tasks(asked: Asked, _kb_id: str, _values: Values) -> dict[str, Any]:
    from pheasant.services import schedules

    found = schedules.listing(asked.context, asked.principal)
    return {key: found[key] for key in ("available", "schedules")}


def _wiki(asked: Asked, _kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import agent_wiki

    return agent_wiki.look(asked.context, values)


def _media(asked: Asked, kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import agent_media

    named = _named_source(asked, kb_id, values)
    return agent_media.look(asked.context, kb_id, {**values, "source": named})


def _access(asked: Asked, kb_id: str, _values: Values) -> dict[str, Any]:
    from pheasant.services import kb_access

    return kb_access.access_of(asked.context, kb_id)


def _search(asked: Asked, kb_id: str, values: Values) -> dict[str, Any]:
    from pheasant.services import retrieval

    said = str(values.get("query") or "").strip()
    if not said:
        raise InvalidRequest("Say what to search for.")
    request = retrieval.SearchRequest(
        query=said,
        knowledge_base=kb_id,
        max_results=3 * MOST_PASSAGES,
        principal=asked.principal,
        source_name=_named_source(asked, kb_id, values),
    )
    found = retrieval.search(asked.context, request)["results"]
    passages = [
        {
            "document": one.get("relative_path") or one.get("title"),
            "text": next((c.get("text_preview") for c in one.get("chunks") or []), None),
        }
        for one in found
    ]
    return {"passages": [one for one in passages if one["text"]][:MOST_PASSAGES]}


@dataclass(frozen=True)
class Lookup:
    does: str
    run: Callable[[Asked, str, Values], dict[str, Any]]
    fields: str = ""


LOOKUPS: dict[str, Lookup] = {
    "contents": Lookup(
        "What a knowledge base holds and is about: description, sources, subjects, counts, "
        "newest documents, last read.",
        _contents,
    ),
    "documents": Lookup(
        "Documents by name or by date.", _documents, "source, contains, order (recent or path)"
    ),
    "syncs": Lookup(
        "How reading each source goes: running, waiting, last result, failures, next time.",
        _syncs,
        "source",
    ),
    "problems": Lookup(
        "Files that could not be read or have little text, and why.", _problems, "source"
    ),
    "unanswered": Lookup("Questions people asked that had no good answer.", _unanswered),
    "usage": Lookup(
        "How often sources, or documents of one source, are used.",
        _usage,
        "source, days, sort (most, least or never)",
    ),
    "watches": Lookup("Questions the person watches, and what changed.", _watches),
    "reports": Lookup("Saved reports and files made from answers.", _reports, "contains"),
    "tasks": Lookup("The person's scheduled tasks.", _tasks),
    "wiki": Lookup(
        "What the wiki of a knowledge base says: its pages, one page with its sentences and "
        "sources, or the pages waiting for a steward.",
        _wiki,
        "page, contains, held (true for the waiting ones)",
    ),
    "media": Lookup(
        "Pages, pictures, video and sound: what waits to be read and its cost, files that can't "
        "be read, one recording with its moments and sponsor segments, or videos found in pages.",
        _media,
        "document, source, found (true for videos found in web pages)",
    ),
    "access": Lookup("Who can open a knowledge base, its owner and members.", _access),
    "search": Lookup("Passages inside the documents.", _search, "query, source"),
}


def known(web: bool = False) -> frozenset[str]:
    return frozenset({*LOOKUPS, WEB}) if web else frozenset(LOOKUPS)


def described(web: bool = False) -> str:
    lines = [WEB_SAYS] if web else []
    for name, one in LOOKUPS.items():
        fields = f"{one.fields}, kb" if one.fields else "kb"
        lines.append(f"- {name}: {one.does} Fields: {fields}.")
    return "\n".join(lines)


def _cut(value: Any, most: int) -> Any:
    if isinstance(value, dict):
        kept = {
            str(key): _cut(one, most)
            for key, one in value.items()
            if one not in (None, "", [], {}) and key not in _NOISE and not str(key).endswith("_id")
        }
        return kept
    if isinstance(value, list | tuple):
        shown = [_cut(one, most) for one in value[:most]]
        return [*shown, f"and {len(value) - most} more"] if len(value) > most else shown
    if isinstance(value, str) and len(value) > MOST_TEXT:
        return value[:MOST_TEXT] + "…"
    return value


def fitted(value: Any, size: int = MOST_SIZE) -> str:
    said = ""
    for most in CUTS:
        said = json.dumps(_cut(value, most), ensure_ascii=False, default=str)
        if len(said) <= size:
            return said
    return said[:size]


def _bases_for(asked: Asked, values: Values) -> list[str]:
    said = str(values.get("kb") or "").strip()
    if said:
        found = manage_hear.find_base(asked.context, said, asked.scope)
        virtual = found is not None and asked.scope.wide and virtual_kbs.find(asked.context, found)
        if found is None or not (found in asked.scope.names or virtual):
            raise InvalidRequest(
                f"There is no knowledge base called {said} that you can open here."
            )
        return [found]
    return [asked.scope.here] if asked.scope.here else list(asked.scope.bases)


def look(asked: Asked, name: str, values: Values) -> dict[str, Any]:
    lookup = LOOKUPS[name]
    found: dict[str, Any] = {"lookup": name, "asked": values, "knowledge_bases": []}
    try:
        bases = _bases_for(asked, values)
    except ServiceError as exc:
        return {**found, "problem": str(exc)}
    skipped = [asked.scope.name(kb_id) for kb_id in bases[MOST_BASES:]]
    for kb_id in agent_scope.each(asked.scope, bases[:MOST_BASES]):
        one: dict[str, Any] = {"name": asked.scope.name(kb_id)}
        if asked.late:
            skipped.append(one["name"])
            continue
        try:
            one["found"] = lookup.run(asked, kb_id, values)
        except (ServiceError, PermissionDenied) as exc:
            one["problem"] = str(exc)
        except Exception:  # noqa: BLE001 - one failed lookup must not lose the others
            logger.warning("the agent could not look up %s", name, exc_info=True)
            one["problem"] = "This could not be looked up just now."
        found["knowledge_bases"].append(one)
    if skipped:
        found["not_looked_at"] = skipped
    return found
