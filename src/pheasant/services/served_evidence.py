from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.services import ServiceContext, served, served_links
from pheasant.services.errors import (
    CitationGone,
    ServedNotKeepable,
    ServedOnlyAnswers,
    ServiceError,
)
from pheasant.services.served_projection import ticket_prefix

logger = logging.getLogger(__name__)

CONFIRMED = "confirmed"
CHANGED = "changed"
UNAVAILABLE = "unavailable"
ONCE = "read_once"
MAX_AGE = 900.0
BUDGET = 8.0
NO_ACCESS = "you no longer have access to it"

Key = tuple[str, str]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _said(moment: Any) -> str:
    return f"{str(moment or '')[:16].replace('T', ' ')} UTC"


def is_served(item: Any) -> bool:
    return isinstance(item, dict) and item.get("origin") == "served"


def items_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    draft = payload.get("draft")
    held = draft.get("sources") if draft else payload.get("citations")
    return [item for item in held or [] if is_served(item)]


def names(payload: dict[str, Any]) -> list[str]:
    draft = payload.get("draft") or {}
    found = {
        *(payload.get("served") or ()),
        *(draft.get("served") or ()),
        *(str(item.get("knowledge_base") or "") for item in items_of(payload)),
    }
    return sorted(name for name in found if name)


def personal(context: Any, name: str) -> bool:
    link = served_links.row(context.state, name)
    return link is None or bool(link["person"])


def scope_for(context: Any, found: list[str], scope: str, who: str | None) -> str:
    alone = [name for name in found if personal(context, name)] if scope == "org" else []
    if not alone:
        return scope
    if who and context.config.security.acl_enforced:
        return "user"
    raise ServedNotKeepable(
        alone[0],
        f"{alone[0]} is served to you alone or no longer served, so what it said can only be kept "
        "privately, and private artifacts are not available here",
    )


def _key(item: dict[str, Any]) -> Key:
    return str(item.get("knowledge_base") or ""), str(item.get("cite") or "")


def _look(context: ServiceContext, key: Key) -> tuple[str, str | None, str | None] | None:
    name, cite = key
    if not cite:
        return ONCE, None, None
    link = served_links.row(context.state, name)
    if link is None or not cite.startswith(ticket_prefix(str(link["grant_id"]))):
        return UNAVAILABLE, "GRANT_ENDED", NO_ACCESS
    if served_links.find(context, name) is None:
        return None
    try:
        served.open_passage(context, name, cite)
    except CitationGone as error:
        return CHANGED, error.code, None
    except ServedOnlyAnswers:
        return ONCE, None, None
    except ServiceError as error:
        return UNAVAILABLE, error.code, str(error)
    return CONFIRMED, None, None


def _note(item: dict[str, Any], state: str, at: str, last: str, reason: str | None) -> str:
    by = str(item.get("served_by") or item.get("knowledge_base") or "It")
    if state == CONFIRMED:
        return f"{by} still served this passage as quoted on {_said(at)}."
    if state == CHANGED:
        return (
            f"No longer provable: {by} changed or removed this passage. "
            f"It was last confirmed on {_said(last)}."
        )
    if state == ONCE:
        return (
            f"Read on {_said(item.get('read_at'))}. {by} gives written answers only, "
            "so this cannot be checked again."
        )
    said = str(reason or "it did not answer").rstrip(".")
    return f"Could not be checked on {_said(at)}: {said}. It was last confirmed on {_said(last)}."


def _validity(
    item: dict[str, Any], found: tuple[str, str | None, str | None], at: str
) -> dict[str, Any]:
    state, code, reason = found
    before = item.get("validity") or {}
    last = at if state == CONFIRMED else str(before.get("confirmed_at") or item.get("read_at"))
    if state == UNAVAILABLE and before.get("state") == CHANGED:
        return {**before, "checked_at": at}
    return {
        "state": state,
        "checked_at": at,
        "confirmed_at": None if state == ONCE else last,
        **({"code": code} if code else {}),
        "note": _note(item, state, at, last, reason),
    }


def _verdicts(
    context: ServiceContext, items: list[dict[str, Any]]
) -> dict[Key, tuple[str, str | None, str | None]]:
    until = time.monotonic() + BUDGET
    found: dict[Key, tuple[str, str | None, str | None]] = {}
    silent: dict[str, tuple[str, str | None, str | None]] = {}
    for key in dict.fromkeys(_key(item) for item in items):
        if key[0] in silent:
            found[key] = silent[key[0]]
            continue
        if time.monotonic() > until:
            break
        verdict = _look(context, key)
        if verdict is None:
            continue
        found[key] = verdict
        if verdict[1] == "SERVED_UNREACHABLE":
            silent[key[0]] = verdict
    return found


def capture(context: ServiceContext, payload: dict[str, Any]) -> None:
    items = [item for item in items_of(payload) if "validity" not in item]
    if not items:
        return
    at = _now()
    found = _verdicts(context, items)
    for item in items:
        passage = str(item.pop("passage", "") or "")
        item["read_at"] = item.get("read_at") or at
        item["snapshot"] = passage or None
        item["availability"] = "captured" if passage else "unavailable"
        if _key(item) in found:
            item["validity"] = _validity(item, found[_key(item)], at)


def _apply(payload: dict[str, Any], found: dict[Key, Any], at: str) -> None:
    for item in items_of(payload):
        if _key(item) in found:
            item["validity"] = _validity(item, found[_key(item)], at)
    draft = payload.get("draft")
    if draft:
        from pheasant.drafts.document import refresh as recount

        for source in items_of(payload):
            gone = (source.get("validity") or {}).get("state") == CHANGED
            source["status"] = "changed" if gone else "current"
        recount(draft)


def _due(item: dict[str, Any], now: datetime) -> bool:
    checked = str((item.get("validity") or {}).get("checked_at") or "")
    if not checked:
        return True
    return (now - datetime.fromisoformat(checked)).total_seconds() > MAX_AGE


def refresh(
    context: ServiceContext, record: dict[str, Any], *, force: bool = False
) -> dict[str, Any]:
    items = items_of(record.get("payload") or {})
    moment = datetime.now(UTC)
    due = [item for item in items if force or _due(item, moment)]
    if not due or record.get("archived_at"):
        return record
    try:
        found = _verdicts(context, due)
        if not found:
            return record
        return {**record, "payload": _keep(context, str(record["id"]), found)}
    except Exception:
        logger.warning("could not check what %s quotes again", record.get("id"), exc_info=True)
        return record


def _keep(context: ServiceContext, artifact_id: str, found: dict[Key, Any]) -> dict[str, Any]:
    kb_id, at = context.knowledge_base(), _now()
    with context.state.conn:
        row = context.state.conn.execute(
            "SELECT payload_json FROM saved_artifacts WHERE id=? AND kb_id=? FOR UPDATE",
            (artifact_id, kb_id),
        ).fetchone()
        payload = json.loads(row["payload_json"])
        _apply(payload, found, at)
        context.state.conn.execute(
            "UPDATE saved_artifacts SET payload_json=? WHERE id=? AND kb_id=?",
            (json.dumps(payload, default=str), artifact_id, kb_id),
        )
    return payload


def changed(item: dict[str, Any]) -> bool:
    return is_served(item) and (item.get("validity") or {}).get("state") == CHANGED


def summary(payload: dict[str, Any]) -> dict[str, Any] | None:
    items = items_of(payload)
    if not items:
        return None
    states = [str((item.get("validity") or {}).get("state") or UNAVAILABLE) for item in items]
    worst = next(state for state in (CHANGED, UNAVAILABLE, ONCE, CONFIRMED) if state in states)
    checked = [str((item.get("validity") or {}).get("checked_at") or "") for item in items]
    return {
        "state": worst,
        "checked_at": min(checked) or None,
        "passages": len(items),
        "confirmed": states.count(CONFIRMED),
        "no_longer_provable": sorted(int(item["index"]) for item in items if changed(item)),
        "note": _summary_note(items, worst, min(checked)),
    }


def _summary_note(items: list[dict[str, Any]], worst: str, checked: str) -> str:
    total = len(items)
    quoted = f"{total} quoted passage{'s' if total != 1 else ''}"
    if worst == CONFIRMED:
        return f"{quoted} from a served knowledge base, still served as quoted on {_said(checked)}."
    if worst == CHANGED:
        gone = ", ".join(f"[{item['index']}]" for item in items if changed(item))
        return (
            f"Statements citing {gone} are no longer provable: the source changed or was removed."
        )
    if worst == ONCE:
        return f"{quoted} from a served knowledge base, true when read. It cannot be checked again."
    return f"{quoted} from a served knowledge base could not all be checked. See each source."


def label(item: dict[str, Any]) -> str:
    by = str(item.get("served_by") or "")
    name = str(item.get("knowledge_base") or item.get("source") or "")
    where = f"{name} · {item.get('path') or item.get('title') or ''}"
    return where + (f", served by {by}" if by and by != name else "")


def note(item: dict[str, Any]) -> str:
    return str((item.get("validity") or {}).get("note") or "") if is_served(item) else ""


def draft_source(
    context: ServiceContext, hit: dict[str, Any], text: str, *, fresh: bool
) -> dict[str, Any]:
    from pheasant.drafts.document import passage_hash

    at = _now()
    source: dict[str, Any] = {
        "source": str(hit.get("knowledge_base") or ""),
        "path": str(hit.get("title") or hit.get("path") or "Untitled"),
        "section": str(hit.get("heading_path") or hit.get("section") or "") or None,
        "chunk_id": None,
        "document_sha": None,
        "text": text,
        "hash": passage_hash(text),
        "status": "current",
        "availability": "captured",
        "origin": "served",
        "knowledge_base": str(hit.get("knowledge_base") or ""),
        "read_at": at,
    }
    for key in ("served_by", "part", "cite", "as_of"):
        if hit.get(key):
            source[key] = hit[key]
    if fresh and source.get("cite"):
        source["validity"] = _validity(source, (CONFIRMED, None, None), at)
    return source
