from __future__ import annotations

from typing import Any

from pheasant.persistence import prepared as store
from pheasant.services import acting, draft_proposals, kb_scope, schedule_runs, watch_notices
from pheasant.services.errors import ArtifactNotFound
from pheasant.services.prepared import DRAFT_FIX, Prepared, place_for, put


def draft_fix(context: Any, work: Any) -> Any:
    claim = work.claim
    try:
        with (
            kb_scope.bound_owner(context.state, str(claim.payload.get("kb") or claim.kb_id)),
            acting.as_person(context, claim.principal),
        ):
            return _draft_fix(context, work)
    except acting.AccessLost:
        watch_notices.pause_principal(context, claim.principal)
        return lambda: {"stopped": "access_lost"}


def _draft_fix(context: Any, work: Any) -> Any:
    claim = work.claim
    kb = str(claim.payload.get("kb") or claim.kb_id)
    try:
        document = draft_proposals.read(context, claim.item_id, acting.asserted(claim.principal))
    except ArtifactNotFound:
        return lambda: {"nothing": "the draft is gone"}
    waiting = [unit["id"] for unit in draft_proposals.stale(document)]
    if not waiting:
        return lambda: {"nothing": "no sentence needs a change now"}
    count = f"{len(waiting)} sentence{'' if len(waiting) == 1 else 's'}"

    def item(edits: list[dict[str, Any]], summary: str) -> Prepared:
        return Prepared(
            person=claim.principal,
            kind=DRAFT_FIX,
            subject=claim.item_id,
            subject_version=str(document["revision"]),
            title=f"{count} to update in “{document['title']}”",
            summary=summary,
            why="You wrote this draft, and a page it cites changed.",
            request={
                "revision": document["revision"],
                "sentences": waiting,
                "edits": [
                    {key: edit[key] for key in ("sentence", "before", "text", "seen")}
                    for edit in edits
                ],
            },
            sources=[source for edit in edits for source in edit["sources"]],
            job_id=claim.id,
        )

    def keep(wanted: Prepared, place: str) -> Any:
        def save() -> dict[str, Any]:
            with kb_scope.bound_owner(context.state, kb):
                return put(context, wanted, place)

        return save

    bare = item([], f"{count} no longer match the page they cite.")
    place = place_for(context, bare)
    if place != store.READY:
        return keep(bare, place)
    edits = draft_proposals.propose(context, document, work.check)
    if not edits:
        return keep(bare, store.DIGEST)
    return keep(item(edits, "New wording from the changed pages, for you to check."), store.READY)


HANDLERS = {
    DRAFT_FIX: draft_fix,
    schedule_runs.KIND: schedule_runs.run,
    schedule_runs.FAST: schedule_runs.run,
}
