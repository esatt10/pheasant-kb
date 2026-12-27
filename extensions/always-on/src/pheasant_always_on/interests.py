from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from pheasant.persistence import change_events, prepared, reliance, workspace_scope
from pheasant.persistence.run_store import Offer
from pheasant.services.acting import ANONYMOUS
from pheasant.services.prepared import DRAFT_FIX, level

NEEDS_LOOK = "finding.needs_a_look"
DOCUMENTS = (change_events.ADDED, change_events.CHANGED, change_events.REMOVED)


def offers(context: Any, events: Sequence[dict[str, Any]]) -> list[Offer]:
    state, install = context.state, context.config.knowledge_base_id
    with workspace_scope.pool():
        found = [item for event in events for item in _of(context, event)]
        found += list(_pages(state, events))
        on = prepared.people_on(state, install, [offer.principal for offer in found])
    return [offer for offer in found if offer.principal in on]


def _of(context: Any, event: dict[str, Any]) -> Iterator[Offer]:
    state, kind = context.state, event["kind"]
    payload = event.get("payload") or {}
    if kind == change_events.DRAFT:
        who = str(payload.get("owner") or ANONYMOUS)
        at = level(state, str(event["kb_id"]), who, DRAFT_FIX)
        yield _offer(
            event,
            DRAFT_FIX,
            who,
            _title(state, event["item_id"]),
            {prepared.DIGEST: "less_used", prepared.QUIET: "quiet"}.get(at, ""),
            {"sentences": payload.get("sentences") or [], "kb": event["kb_id"]},
        )
    elif kind == change_events.WATCH:
        title = _title(state, event["item_id"])
        for row in state.rows(
            "SELECT principal FROM artifact_watchers WHERE artifact_id=? AND state='active'",
            (event["item_id"],),
        ):
            yield _offer(event, "watch_change", str(row["principal"]), title, "digest")
    elif kind == NEEDS_LOOK:
        for row in state.rows(
            "SELECT text, written_by FROM memory_candidates WHERE id=?", (event["item_id"],)
        ):
            who = str(row["written_by"] or ANONYMOUS)
            yield _offer(event, "finding_look", who, str(row["text"])[:200], "digest")
    elif kind == change_events.GAP and payload.get("action") == "assign" and payload.get("owner"):
        rows = state.rows("SELECT question FROM knowledge_gaps WHERE id=?", (event["item_id"],))
        title = str(rows[0]["question"]) if rows else "A question"
        yield _offer(event, "gap_assigned", str(payload["owner"]), title, "digest")


def _pages(state: Any, events: Sequence[dict[str, Any]]) -> Iterator[Offer]:
    changed = {str(e["item_id"]): e for e in events if e["kind"] in DOCUMENTS}
    if not changed:
        return
    for row in reliance.of_documents(state, sorted(changed)):
        if row["kind"] == reliance.ANSWER:
            event = changed[str(row["artifact_id"])]
            yield _offer(
                event,
                "page_changed",
                str(row["principal"] or ANONYMOUS),
                str(row["title"]),
                "quiet",
            )


def _offer(
    event: dict[str, Any],
    kind: str,
    who: str,
    title: str,
    reason: str = "",
    payload: dict[str, Any] | None = None,
) -> Offer:
    return Offer(
        trigger_id=f"{kind}:{who}",
        kind=kind,
        principal=who,
        item_id=str(event["item_id"]),
        version=str(event.get("version") or event["id"]),
        title=title,
        payload=payload or {},
        change=str(event["id"]),
        digest_reason=reason,
    )


def _title(state: Any, artifact_id: str) -> str:
    rows = state.rows("SELECT title FROM saved_artifacts WHERE id=?", (artifact_id,))
    return str(rows[0]["title"] or "Untitled") if rows else "Something you saved"
