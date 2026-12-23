from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.registry.kb_names import owner_of
from pheasant.security.authorization import allowed, require_permission
from pheasant.services import ServiceContext, audit, composed_storage
from pheasant.services.errors import InvalidRequest, ServiceError

EXPIRE_DAYS = 14
SET_ASIDE = ("dismissed", "expired")
ITEM = "pages:"
SITE_SEPARATOR = "|"
MAX_SITES = 200
_BATCH = 500


def parse(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def pages_of(row: Any) -> list[dict[str, Any]]:
    return json.loads(row["pages_json"] or "[]")


def reason_text(reasons: dict[str, int]) -> str:
    refused = reasons.get("http_401", 0) + reasons.get("http_403", 0)
    signs, shells = reasons.get("sign_in_page", 0), reasons.get("script_shell", 0)
    parts = []
    if refused:
        codes = [c[5:] for c in ("http_401", "http_403") if reasons.get(c)]
        parts.append(f"{refused} refused the region (HTTP {' or '.join(codes)})")
    if signs:
        parts.append(f"{signs} answered with a sign-in page")
    if shells:
        parts.append(f"{shells} {'is' if shells == 1 else 'are'} drawn by scripts")
    return ", ".join(parts)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def may_manage(context: ServiceContext, kb_id: str) -> bool:
    from pheasant.services import private_visibility

    return allowed("sources.manage") or private_visibility.owns_private_kb(context, kb_id)


def groups(
    context: ServiceContext,
    knowledge_base: str | None = None,
    *,
    statuses: tuple[str, ...] = ("open",),
    source: str | None = None,
) -> list[dict[str, Any]]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    marks = ",".join("?" for _ in statuses)
    params: list[Any] = [kb_id, *statuses]
    only = ""
    if source:
        only = " AND source_id=?"
        params.append(source)
    rows = context.state.rows(
        f"SELECT * FROM browser_jobs WHERE kb_id=? AND status IN ({marks}){only}"
        " ORDER BY source_id, site",
        tuple(params),
    )
    if not rows:
        return []
    manage = may_manage(context, kb_id)
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        pages = pages_of(row)
        reasons: dict[str, int] = {}
        for page in pages:
            reasons[page["reason"]] = reasons.get(page["reason"], 0) + 1
        group = found.setdefault(
            str(row["source_id"]),
            {
                "source": str(row["source_id"]),
                "knowledge_base": kb_id,
                "pages": 0,
                "site_count": 0,
                "reasons": {},
                "sites": [],
                "opened_at": str(row["opened_at"]),
                "can_dismiss": manage,
            },
        )
        group["pages"] += len(pages)
        group["site_count"] += 1
        for reason, count in reasons.items():
            group["reasons"][reason] = group["reasons"].get(reason, 0) + count
        group["opened_at"] = min(group["opened_at"], str(row["opened_at"]))
        group["sites"].append(
            {
                "job_id": str(row["job_id"]),
                "site": str(row["site"]),
                "pages": len(pages),
                "reasons": reasons,
                "why": reason_text(reasons),
                "status": str(row["status"]),
                "opened_at": str(row["opened_at"]),
            }
        )
    for group in found.values():
        opened = parse(group["opened_at"])
        group["why"] = reason_text(group["reasons"])
        group["expires_at"] = _iso(opened + timedelta(days=EXPIRE_DAYS)) if opened else None
        group["sites"].sort(key=lambda s: (-s["pages"], s["site"]))
        group["sites"] = group["sites"][:MAX_SITES]
    return sorted(found.values(), key=lambda g: (-g["pages"], g["source"]))


def _rows(
    context: ServiceContext, source: str, site: str | None, statuses: tuple[str, ...]
) -> tuple[str, list[dict[str, Any]]]:
    if not str(source or "").strip():
        raise InvalidRequest("name the source whose pages these are")
    kb_id = owner_of(source, context.config.knowledge_base_id)
    with composed_storage.as_owner(context, kb_id):
        kb_id = context.knowledge_base(kb_id)
    marks = ",".join("?" for _ in statuses)
    rows = context.state.rows(
        f"SELECT * FROM browser_jobs WHERE source_id=? AND status IN ({marks})",
        (source, *statuses),
    )
    return kb_id, [dict(r) for r in rows if site is None or str(r["site"]) == site]


def dismiss(
    context: ServiceContext, source: str, site: str | None = None, *, drop_pages: bool = False
) -> dict[str, Any]:
    from pheasant_capture.service import _owner_acting, _principal

    require_permission("knowledge.use")
    kb_id, rows = _rows(context, source, site, ("open", "expired"))
    with _owner_acting(context, kb_id):
        require_permission("sources.manage")
        dropped = _drop(context, kb_id, source, rows) if drop_pages and rows else None
        now = _iso(datetime.now(UTC))
        for row in rows:
            context.state.execute(
                "UPDATE browser_jobs SET status='dismissed', closed_at=?, closed_by=?, updated_at=?"
                " WHERE job_id=? AND status IN ('open','expired')",
                (now, _principal(), now, row["job_id"]),
            )
    pages = sum(len(pages_of(r)) for r in rows)
    if rows:
        audit.record(
            context.state,
            "browser_job.dismissed",
            "source",
            source,
            knowledge_base=kb_id,
            details={
                "sites": sorted(str(r["site"]) for r in rows)[:50],
                "pages": pages,
                "dropped": len((dropped or {}).get("removed") or ()),
            },
        )
    return {
        "source": source,
        "site": site,
        "dismissed": len(rows),
        "pages": pages,
        **({"dropped": dropped} if dropped is not None else {}),
    }


def _drop(
    context: ServiceContext, kb_id: str, source: str, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    from pheasant.services import source_urls

    urls = sorted({page["url"] for row in rows for page in pages_of(row)})
    answer = source_urls.edit_urls(
        context,
        source_urls.UrlEditRequest(source_name=source, remove=urls, knowledge_base=kb_id),
    )
    return {"removed": answer["removed"], "not_listed": answer["not_listed"]}


def reopen(context: ServiceContext, source: str, site: str | None = None) -> dict[str, Any]:
    from pheasant_capture.service import _owner_acting

    require_permission("knowledge.use")
    kb_id, rows = _rows(context, source, site, SET_ASIDE)
    now = _iso(datetime.now(UTC))
    by_site: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_site.setdefault(str(row["site"]), []).append(row)
    with _owner_acting(context, kb_id):
        require_permission("sources.manage")
        for name, held in by_site.items():
            live = context.state.rows(
                "SELECT * FROM browser_jobs WHERE source_id=? AND site=? AND status='open'",
                (source, name),
            )
            keep = dict(live[0]) if live else held[0]
            pages = {p["url"]: p for row in [*held, keep] for p in pages_of(row)}
            for row in held:
                if row["job_id"] != keep["job_id"]:
                    _close(context.state, row["job_id"], "resolved", now)
            context.state.execute(
                "UPDATE browser_jobs SET status='open', pages_json=?, opened_at=?, updated_at=?,"
                " closed_at=NULL, closed_by=NULL WHERE job_id=?",
                (json.dumps(list(pages.values())), now, now, keep["job_id"]),
            )
    if rows:
        audit.record(
            context.state,
            "browser_job.reopened",
            "source",
            source,
            knowledge_base=kb_id,
            details={"sites": sorted(by_site)[:50]},
        )
    return {"source": source, "site": site, "reopened": len(by_site)}


def _close(state: Any, job_id: str, status: str, now: str) -> None:
    state.execute(
        "UPDATE browser_jobs SET status=?, closed_at=?, updated_at=? WHERE job_id=?",
        (status, now, now, job_id),
    )


def set_aside(state: Any, source_id: str, site: str) -> set[str]:
    rows = state.rows(
        "SELECT pages_json FROM browser_jobs WHERE source_id=? AND site=?"
        " AND status IN ('dismissed','expired')",
        (source_id, site),
    )
    return {page["url"] for row in rows for page in pages_of(row)}


def sweep(state: Any, now: datetime | None = None) -> dict[str, int]:
    from pheasant.persistence import workspace_scope

    moment = now or datetime.now(UTC)
    stamp = _iso(moment)
    done = {"resolved": 0, "trimmed": 0, "expired": 0}
    with workspace_scope.system():
        by_source: dict[str, list[dict[str, Any]]] = {}
        for row in state.rows("SELECT * FROM browser_jobs WHERE status='open'"):
            by_source.setdefault(str(row["source_id"]), []).append(dict(row))
        for source_id, rows in by_source.items():
            source = None if state.source_removed(source_id) else state.get_source(source_id)
            listed = _listed(source) if source else set()
            read = _read_since(state, source_id, rows) if source else {}
            for row in rows:
                pages = pages_of(row)
                left = [
                    p
                    for p in pages
                    if (listed is None or p["url"] in listed)
                    and not (
                        p["reason"] != "script_shell"
                        and read.get(p["path"], "") > str(row["updated_at"])
                    )
                ]
                opened = parse(row["opened_at"])
                if not left:
                    _close(state, row["job_id"], "resolved", stamp)
                    done["resolved"] += 1
                elif (
                    opened
                    and moment - opened >= timedelta(days=EXPIRE_DAYS)
                    and not int(row["every_sync"] or 0)
                ):
                    _close(state, row["job_id"], "expired", stamp)
                    done["expired"] += 1
                elif len(left) < len(pages):
                    state.execute(
                        "UPDATE browser_jobs SET pages_json=? WHERE job_id=?",
                        (json.dumps(left), row["job_id"]),
                    )
                    done["trimmed"] += 1
    return done


def _listed(source: Any) -> set[str] | None:
    from pheasant.sync.health import URL_SOURCE_TYPES

    record = dict(source)
    if str(record.get("type")) not in URL_SOURCE_TYPES:
        return None
    raw = record.get("config_json")
    config = json.loads(raw) if isinstance(raw, str) and raw else record.get("config") or {}
    if (config.get("connector") or {}).get("crawl"):
        return None
    return {str(url) for url in config.get("urls") or ()}


def _read_since(state: Any, source_id: str, rows: list[dict[str, Any]]) -> dict[str, str]:
    paths = sorted({p["path"] for row in rows for p in pages_of(row)})
    found: dict[str, str] = {}
    for start in range(0, len(paths), _BATCH):
        batch = paths[start : start + _BATCH]
        marks = ",".join("?" for _ in batch)
        for row in state.rows(
            "SELECT relative_path, last_indexed_at FROM artifacts WHERE source_id=?"
            f" AND relative_path IN ({marks})",
            (source_id, *batch),
        ):
            at = parse(row["last_indexed_at"])
            if at:
                found[str(row["relative_path"])] = _iso(at)
    return found


def label(group: dict[str, Any]) -> str:
    sites = _plural(group["site_count"], "site")
    return f"{_plural(group['pages'], 'page')} of {group['source']} on {sites} could not be read"


def activity(
    context: ServiceContext, knowledge_base: str | None, limit: int
) -> list[dict[str, Any]]:
    try:
        waiting = groups(context, knowledge_base)
        kb_id = context.knowledge_base(knowledge_base)
    except ServiceError:
        return []
    entries: list[dict[str, Any]] = [
        {
            "id": f"{ITEM}{group['source']}",
            "kind": "browser_job",
            "label": label(group),
            "source": group["source"],
            "state": "attention",
            "detail": f"Not running. {group['why']}.",
            "started_at": group["opened_at"],
            "clearable": group["can_dismiss"],
            "attention": {
                key: group[key]
                for key in ("source", "pages", "site_count", "why", "sites", "expires_at")
            },
        }
        for group in waiting
    ]
    read = context.state.rows(
        "SELECT job_id, source_id, site, pages_read, read_by_name, opened_at, read_at"
        " FROM browser_jobs WHERE kb_id=? AND status='done' ORDER BY updated_at DESC LIMIT ?",
        (kb_id, max(1, min(int(limit or 20), 100))),
    )
    entries += [
        {
            "id": str(row["job_id"]),
            "kind": "browser_job",
            "label": f"{_plural(int(row['pages_read'] or 0), 'page')} of {row['site']} read by "
            f"{row['read_by_name'] or 'someone'}'s browser",
            "source": row["source_id"],
            "state": "done",
            "outcome": "succeeded",
            "clearable": False,
            "started_at": row["opened_at"],
            "finished_at": row["read_at"],
        }
        for row in read
    ]
    return entries


def clear_activity(context: ServiceContext, knowledge_base: str | None, entry: str | None) -> int:
    if entry is None:
        return 0
    if not entry.startswith(ITEM):
        raise InvalidRequest(f"Activity item cannot be cleared: capture:{entry}")
    source, _, site = entry.removeprefix(ITEM).partition(SITE_SEPARATOR)
    return int(dismiss(context, source, site or None)["dismissed"])
