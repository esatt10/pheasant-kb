from __future__ import annotations

from typing import Any

from pheasant.persistence import change_events
from pheasant.security.authorization import allowed, require_permission
from pheasant.services import ServiceContext, findings, kb_scope
from pheasant.services.errors import InvalidRequest

DOCUMENTS = (change_events.ADDED, change_events.CHANGED, change_events.REMOVED)
FINDINGS = tuple(f"finding.{state}" for state in findings.STATES)
KINDS = {"documents": DOCUMENTS, "findings": FINDINGS}
LIMIT, MAX_LIMIT, SCAN = 50, 200, 500


def _cursor(value: Any) -> tuple[int, int] | None:
    if value in (None, ""):
        return None
    try:
        txid, seq = str(value).split(".")
        return int(txid), int(seq)
    except ValueError:
        raise InvalidRequest("cursor must be the next value of an earlier call") from None


def _wanted(kinds: Any) -> tuple[str, ...]:
    asked = [kinds] if isinstance(kinds, str) else list(kinds or KINDS)
    unknown = [kind for kind in asked if kind not in KINDS]
    if unknown:
        raise InvalidRequest(f"kinds are {', '.join(KINDS)}")
    return tuple(name for kind in asked for name in KINDS[kind])


def list_changes(
    context: ServiceContext,
    *,
    cursor: str | None = None,
    kinds: Any = None,
    knowledge_base: str | None = None,
    limit: int = LIMIT,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    after, wanted = _cursor(cursor), _wanted(kinds)
    size = max(1, min(int(limit), MAX_LIMIT))
    with kb_scope.bound(context.knowledge_base(knowledge_base)):
        kb_id = context.knowledge_base()
        events = change_events.settled(context.state, after, SCAN, kinds=wanted)
        shown = _seen(context, kb_id, events, principal, principal_groups)
        changes: list[dict[str, Any]] = []
        last = after
        for event in events:
            if len(changes) >= size:
                break
            last = (int(event["txid"]), int(event["seq"]))
            if event["id"] in shown:
                changes.append(shown[event["id"]])
    behind = bool(events) and last != (int(events[-1]["txid"]), int(events[-1]["seq"]))
    return {
        "knowledge_base": kb_id,
        "changes": changes,
        "next": f"{last[0]}.{last[1]}" if last else None,
        "more": behind or len(events) == SCAN,
    }


def _seen(
    context: ServiceContext,
    kb_id: str,
    events: list[dict[str, Any]],
    principal: str | None,
    groups: list[str] | None,
) -> dict[str, dict[str, Any]]:
    from pheasant.services.inventory_detail import _rows_for

    configured = context.config.knowledge_base_id
    own = [
        event
        for event in events
        if (
            event["kb_id"] == kb_id
            if event["kind"] in FINDINGS
            else kb_scope.owner_of(str(event["source_id"] or ""), configured) == kb_id
        )
    ]
    pages = _rows_for(
        context,
        sorted({str(e["item_id"]) for e in own if e["kind"] in DOCUMENTS}),
        principal,
        groups,
    )
    notes = _notes(context, kb_id, own, principal)
    out = {}
    for event in own:
        base = {
            "kind": event["kind"],
            "at": event["recorded_at"],
            "by_agent": (event["cause"] or {}).get("agent") or None,
        }
        if event["kind"] in FINDINGS:
            note = notes.get(str(event["item_id"]))
            if note:
                out[event["id"]] = {**base, "finding": note["id"], "text": note["text"][:300]}
        elif str(event["item_id"]) in pages:
            row = pages[str(event["item_id"])]
            out[event["id"]] = {
                **base,
                "document": event["item_id"],
                "source": row["source_id"],
                "path": row["relative_path"],
            }
        elif event["kind"] == change_events.REMOVED and not context.config.security.acl_enforced:
            out[event["id"]] = {
                **base,
                "document": event["item_id"],
                "source": event["source_id"],
            }
    return out


def _notes(
    context: ServiceContext, kb_id: str, events: list[dict[str, Any]], principal: str | None
) -> dict[str, dict[str, Any]]:
    ids = sorted({str(e["item_id"]) for e in events if e["kind"] in FINDINGS})
    if not ids:
        return {}
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT * FROM memory_candidates WHERE id = ANY(?::text[]) AND rule_id=? AND kb_id=?",
            (ids, findings.RULE, kb_id),
        )
    ]
    seen = findings.visible(context, rows, principal, reviewing=allowed("artifacts.manage"))
    return {str(row["id"]): findings.shape(row) for row in seen}
