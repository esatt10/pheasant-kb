from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pheasant.services.agent_act import (
    ARTIFACTS,
    LIST,
    NUMBER,
    SOURCES,
    USE,
    YES,
    Take,
    Values,
    act,
    back,
    choice,
    desk,
    pick,
    text,
)
from pheasant.services.errors import InvalidRequest

SAVED, WATCHES, LEARNING = "Saved work", "Watches", "What it learned"


def _saved(archived: bool) -> Callable[[Any, str, Any], Any]:
    def find(context: Any, _kb: str, value: Any) -> dict[str, Any]:
        from pheasant.services import artifacts

        rows = artifacts.list_artifacts(context, limit=200, archived=archived)["artifacts"]
        names = value if isinstance(value, list) else [value]
        held = [pick(rows, one, "saved report", "title", "id") for one in names]
        return {
            "_settled": {
                "ids": [str(one["id"]) for one in held],
                "titles": [str(one["title"]) for one in held],
            }
        }

    return find


def _saves(archived: bool, said: str = "the saved reports") -> Take:
    return Take("titles", said, LIST, label="Saved", find=_saved(archived), holds=("ids",))


def _save(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import artifacts

    done = artifacts.save(
        context,
        artifacts.SaveRequest(
            title=action["title"],
            kind="report",
            markdown=action["words"],
            knowledge_base=kb_id,
            channel="agent",
        ),
    )
    return f"{done.get('title') or action['title']} is saved."


def _put_away(on: bool) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        from pheasant.services import artifact_lifecycle as life

        chosen = life.Selection(ids=list(action["ids"]))
        (life.archive if on else life.restore)(context, chosen)
        count = len(action["ids"])
        said = "1 report is" if count == 1 else f"{count} reports are"
        return f"{said} {'put away' if on else 'back'}."

    return run


def _same_saves(do: str) -> Callable[[Any, str, Values], Values]:
    def undo(_context: Any, kb_id: str, action: Values) -> Values:
        return {
            "do": do,
            "knowledge_base": kb_id,
            "ids": action["ids"],
            "titles": action["titles"],
        }

    return undo


def _watched(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import watches

    rows = watches.list_watches(context, None)["watches"]
    held = pick(rows, value, "watch", "title", "question", "id")
    return {"_settled": {"watch": held["title"], "id": held["id"], "was": held["state"]}}


def _watch(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import watches

    watches.watch(
        context,
        watches.WatchRequest(
            question=action["question"], sources=list(action.get("sources") or [])
        ),
    )
    return "I check that after each sync and tell you when the answer changes."


def _watch_state(state: str, says: str) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        from pheasant.services import watches

        watches.update_watch(context, action["id"], None, watches.WatchUpdate(state=state))
        return says.format(action["watch"])

    return run


def _unwatch(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import watches

    watches.unwatch(context, action["id"], None)
    return f"{action['watch']} is no longer watched."


def _notices(context: Any, _kb: str, _action: Values) -> str:
    from pheasant.services import watch_notices

    watch_notices.mark_notices_read(context, None)
    return "Every notice is marked as read."


def _verify(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import verification

    if not action["vouch"]:
        verification.unverify(context, action["id"])
        return f"{action['watch']} is no longer marked as checked."
    days = int(action.get("days") or 90)
    verification.verify(context, action["id"], days)
    return f"{action['watch']} is marked as checked by you for {days} days."


def _record(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import artifact_records

    told = artifact_records.submit(
        context,
        artifact_records.WriteRequest(
            text=action["fact"], scope=action.get("who") or "user", channel="agent"
        ),
    )
    waits = str(told.get("status") or told.get("state") or "") in ("candidate", "proposed")
    return "It waits for someone to confirm it." if waits else "It is remembered."


def _records_on(context: Any, _kb: str, _action: Values) -> str:
    from pheasant.services import artifact_records

    artifact_records.source(context, create=True)
    return "Records are on. What you tell it to remember is kept here."


def _tidy(which: str, says: str) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, _action: Values) -> str:
        told = desk(context).do(which)
        return f"Nothing to do: {told['skipped']}." if told.get("skipped") else says

    return run


def _finding(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import findings

    rows = findings.list_findings(context, knowledge_base=kb_id)["findings"]
    held = pick(rows, value, "finding", "text", "id")
    return {"_settled": {"finding": held["text"], "id": held["id"], "version": held["version"]}}


def _review(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import findings

    findings.review(
        context,
        action["id"],
        action["decision"],
        int(action["version"]),
        reason=action.get("reason") or "",
        knowledge_base=kb_id,
    )
    return "The finding is confirmed." if action["decision"] == "confirm" else "It is turned down."


def _flag(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import findings

    findings.flag(context, action["id"], action["reason"], knowledge_base=kb_id)
    return "The finding is marked for a look."


def _proposal(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import proposals

    rows = proposals.list_proposals(context, knowledge_base=kb_id)["candidates"]
    held = pick(rows, value, "suggested record", "text", "id")
    return {"_settled": {"record": held["text"], "id": held["id"]}}


def _propose(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import proposals

    accept = action["decision"] == "accept"
    does = proposals.accept if accept else proposals.reject
    does(context, action["id"], channel="agent", knowledge_base=kb_id)
    return "The record is kept." if accept else "It is turned down and not suggested again."


def _gap(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import gaps

    rows = gaps.list_gaps(context, gaps.GapQuery(knowledge_base=kb_id, limit=500))["gaps"]
    held = pick(rows, value, "gap", "question", "title", "id")
    return {
        "_settled": {
            "gap": held.get("question") or held.get("title") or held["id"],
            "id": held["id"],
        }
    }


def _gap_do(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import gaps

    if action["decision"] == "check":
        gaps.recheck_gap(context, action["id"], kb_id)
        return "The gap is checked again."
    gaps.update_gap(
        context,
        gaps.GapAction(
            action["id"],
            action["decision"],
            owner=action.get("person"),
            reason=action.get("note"),
            text=action.get("note"),
            note=action.get("note"),
            knowledge_base=kb_id,
            transport="agent",
        ),
    )
    return f"Done. The gap “{action['gap']}” is updated."


def _conflict(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import conflicts

    rows = conflicts.list_conflicts(context, knowledge_base=kb_id, limit=200)["conflicts"]
    held = pick(rows, value, "disagreement", "claim", "id")
    return {"_settled": {"claim": held["claim"], "id": held["id"]}}


def _settle_conflict(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import conflicts

    conflicts.resolve(
        context,
        action["id"],
        action=action["decision"],
        side=action.get("side"),
        note=action.get("note"),
        knowledge_base=kb_id,
    )
    said = {"prefer": "One side is preferred.", "archive": "One side is taken out."}
    return said.get(action["decision"], "The disagreement is set aside.")


def _corrected(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import corrections

    query = corrections.CorrectionQuery(knowledge_base=kb_id, limit=200)
    rows = corrections.listing(context, query)["corrections"]
    held = pick(rows, value, "correction", "correct", "question", "id")
    return {"_settled": {"correction": held["correct"], "id": held["id"]}}


def _correction(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import corrections

    if action["decision"] == "undo":
        corrections.undo(context, action["id"], kb_id)
        return "The correction is taken back."
    corrections.decide(context, action["id"], action["decision"], kb_id)
    return "The correction counts now." if action["decision"] == "accept" else "It is turned down."


def _draft(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import draft_store, drafts, kb_scope

    caller = draft_store.Caller(jobs=getattr(desk(context), "jobs", None), channel="agent")
    with kb_scope.bound(kb_id):
        made = drafts.create(
            context,
            drafts.NewDraft(
                request=action["request"], title=action.get("title"), skip_questions=True
            ),
            caller,
        )
    held = made.get("draft") or made
    return f"The draft {held.get('title') or ''} is being written. Open it under Artifacts."


_WATCH = text("watch", "which watch", find=_watched, holds=("id", "was"))


def _leave(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import findings, inventory_detail

    cited = []
    for page in action["pages"]:
        rows = inventory_detail._find(context, str(page), None, None, None)
        if not rows:
            raise InvalidRequest(f"I found no document called “{page}”.")
        cited.append({"artifact_id": str(rows[0]["id"])})
    findings.leave(
        context,
        findings.LeaveRequest(
            (findings.Finding(action["finding"], evidence=tuple(cited)),),
            agent="pheasant",
            knowledge_base=kb_id,
        ),
    )
    return "It waits for someone to check it."


ACTIONS = (
    act(
        "saved.write",
        "Save a report with the words given.",
        "Save {title}",
        "Save it",
        _save,
        text("title", "a title"),
        text("words", "the text of the report, in Markdown", label="Text"),
        area=SAVED,
        level=3,
        right=ARTIFACTS,
        undo="Put it away",
        example="Save that as a report called Supplier risk",
        covers=("POST /artifacts", "save_artifact"),
    ),
    act(
        "saved.put_away",
        "Put saved reports away. They can be brought back.",
        "Put {titles} away",
        "Put away",
        _put_away(True),
        _saves(False),
        area=SAVED,
        level=3,
        right=ARTIFACTS,
        undo="Bring them back",
        example="Put the report Supplier risk away",
        covers=("POST /artifacts/archive", "archive_artifacts"),
        returns=_same_saves("saved.bring_back"),
    ),
    act(
        "saved.bring_back",
        "Bring back saved reports that were put away.",
        "Bring {titles} back",
        "Bring back",
        _put_away(False),
        _saves(True),
        area=SAVED,
        level=3,
        right=ARTIFACTS,
        undo="Put them away",
        example="Bring back the report Supplier risk",
        covers=("POST /artifacts/restore",),
        returns=_same_saves("saved.put_away"),
    ),
    act(
        "drafts.start",
        "Write a long document from the sources, with every sentence backed.",
        "Write a draft",
        "Write it",
        _draft,
        text("request", "what it should say"),
        text("title", "a title", needed=False),
        area=SAVED,
        level=2,
        right=ARTIFACTS,
        undo="Remove the draft",
        example="Draft a two page brief on supplier risk",
        covers=(
            "POST /drafts",
            "PATCH /drafts/{draft_id}",
            "POST /drafts/{draft_id}/brief",
            "PUT /drafts/{draft_id}/outline",
            "POST /drafts/{draft_id}/write",
            "POST /drafts/{draft_id}/check",
            "create_draft",
            "write_draft_section",
            "check_draft",
        ),
        cost="Uses the writing model",
    ),
    act(
        "watches.add",
        "Watch a question and tell the person when its answer changes.",
        "Watch a question",
        "Watch it",
        _watch,
        text("question", "the question"),
        Take("sources", "only these sources", LIST, needed=False, label="Sources"),
        area=WATCHES,
        level=3,
        right=USE,
        undo="Stop watching",
        example="Watch what our return policy says",
        covers=("POST /watches", "POST /artifacts/{artifact_id}/watch", "watch_question"),
        cost="Uses a model only when the evidence changed",
    ),
    act(
        "watches.pause",
        "Pause a watch.",
        "Pause {watch}",
        "Pause it",
        _watch_state("paused", "{} is paused."),
        _WATCH,
        area=WATCHES,
        level=3,
        right=USE,
        undo="Resume it",
        example="Pause the watch on the return policy",
        covers=("PATCH /watches/{watch_id}", "update_watch"),
        returns=back("watches.resume", "watch", "id"),
    ),
    act(
        "watches.resume",
        "Resume a paused watch.",
        "Resume {watch}",
        "Resume it",
        _watch_state("active", "{} is watched again."),
        _WATCH,
        area=WATCHES,
        level=3,
        right=USE,
        undo="Pause it",
        example="Resume the watch on the return policy",
        covers=(),
        returns=back("watches.pause", "watch", "id"),
    ),
    act(
        "watches.stop",
        "Stop watching a question or report.",
        "Stop watching {watch}",
        "Stop",
        _unwatch,
        _WATCH,
        area=WATCHES,
        level=3,
        right=USE,
        undo="Watch it again",
        example="Stop watching the return policy",
        covers=(
            "DELETE /watches/{watch_id}",
            "DELETE /artifacts/{artifact_id}/watch",
            "unwatch",
        ),
    ),
    act(
        "watches.read",
        "Mark every notice as read.",
        "Mark your notices as read",
        "Mark them",
        _notices,
        area=WATCHES,
        level=3,
        right=USE,
        undo="No undo: the notices stay in the list",
        example="Mark my notices as read",
        covers=("POST /watches/notices/read", "mark_watch_notices_read"),
        whole=True,
    ),
    act(
        "watches.vouch",
        "Mark a watched answer as checked by the person, or take that mark back.",
        "Say whether you vouch for {watch}",
        "Do it",
        _verify,
        _WATCH,
        Take("vouch", "whether you vouch for it", YES, label="Checked by you"),
        Take("days", "for how many days", NUMBER, needed=False),
        area=WATCHES,
        level=4,
        right=SOURCES,
        undo="Take the mark back",
        example="Vouch for the return policy answer for 30 days",
        covers=(
            "POST /watches/{watch_id}/verify",
            "DELETE /watches/{watch_id}/verify",
            "verify_answer",
        ),
        schedulable=False,
    ),
    act(
        "records.remember",
        "Remember a fact, for the person alone or for everyone here.",
        "Remember a fact",
        "Remember it",
        _record,
        text("fact", "the fact as a full sentence"),
        choice("who", "user for only them, org for everyone", "user", "org", needed=False),
        area=LEARNING,
        level=4,
        right=ARTIFACTS,
        undo="Correct it with another fact",
        example="Remember that our fiscal year starts in July",
        covers=(
            "POST /artifacts/records",
            "record_artifact",
        ),
    ),
    act(
        "records.turn_on",
        "Turn records on, so facts can be remembered here.",
        "Turn records on",
        "Turn on",
        _records_on,
        area=LEARNING,
        level=3,
        right=ARTIFACTS,
        undo="Remove the records source",
        example="Turn on records",
        covers=("POST /artifacts/records/enable",),
        whole=True,
    ),
    act(
        "records.tidy",
        "Fold repeated records together and put old ones aside.",
        "Tidy the records",
        "Tidy them",
        _tidy("consolidate", "The records are tidied."),
        area=LEARNING,
        level=4,
        right=ARTIFACTS,
        undo="No undo: records put aside can still be read by date",
        example="Tidy the records",
        covers=("POST /artifacts/consolidate", "consolidate_artifacts"),
        whole=True,
    ),
    act(
        "records.synthesize",
        "Write short summaries from the records.",
        "Summarise the records",
        "Summarise",
        _tidy("synthesize", "The summaries are written."),
        area=LEARNING,
        level=4,
        right=ARTIFACTS,
        undo="Remove the summaries",
        example="Summarise what the records say",
        covers=("POST /artifacts/synthesize", "synthesize_artifacts"),
        cost="Uses the writing model",
        whole=True,
    ),
    act(
        "records.decide",
        "Keep or turn down a record pheasant suggests.",
        "Decide on a suggested record",
        "Decide",
        _propose,
        text("record", "the suggested record", find=_proposal, holds=("id",)),
        choice("decision", "accept or reject", "accept", "reject"),
        area=LEARNING,
        level=4,
        right=ARTIFACTS,
        undo="Correct it with another record",
        example="Accept the suggested record about the fiscal year",
        covers=(
            "POST /artifacts/candidates/{candidate_id}/promote",
            "POST /artifacts/candidates/{candidate_id}/reject",
            "promote_artifact_candidate",
            "reject_artifact_candidate",
        ),
        schedulable=False,
    ),
    act(
        "findings.leave",
        "Leave something learned for others to check, with the pages it rests on.",
        "Leave a finding for others",
        "Leave it",
        _leave,
        text("finding", "what was learned"),
        Take("pages", "the documents it rests on", LIST, label="Rests on"),
        area=LEARNING,
        level=3,
        right=USE,
        undo="Turn the finding down",
        example="Leave a finding that the limit is 40 a minute, from limits.md",
        covers=("POST /artifacts/findings", "leave_findings"),
    ),
    act(
        "findings.decide",
        "Confirm or turn down a finding an agent left.",
        "Decide on a finding",
        "Decide",
        _review,
        text("finding", "the finding", find=_finding, holds=("id", "version")),
        choice("decision", "confirm or reject", "confirm", "reject"),
        text("reason", "why, when turning it down", needed=False),
        area=LEARNING,
        level=4,
        right=ARTIFACTS,
        undo="Flag it",
        example="Confirm the finding about the retry limit",
        covers=("POST /artifacts/records/{finding_id}/review", "review_finding"),
        schedulable=False,
    ),
    act(
        "findings.flag",
        "Mark a finding as wrong or out of date.",
        "Mark a finding for a look",
        "Mark it",
        _flag,
        text("finding", "the finding", find=_finding, holds=("id", "version")),
        text("reason", "what is wrong with it"),
        area=LEARNING,
        level=3,
        right=USE,
        undo="Confirm it again",
        example="Flag the finding about the retry limit as out of date",
        covers=("POST /artifacts/findings/{finding_id}/flag", "flag_finding"),
    ),
    act(
        "gaps.decide",
        "Work on a question that had no good answer: assign it, close it or check it again.",
        "Work on a gap",
        "Do it",
        _gap_do,
        text("gap", "the question", find=_gap, holds=("id",)),
        choice("decision", "what to do", "assign", "fix_applied", "reject", "reopen", "check"),
        text("person", "who takes it", needed=False),
        text("note", "a note", needed=False),
        area=LEARNING,
        level=3,
        right=ARTIFACTS,
        undo="Reopen it",
        example="Assign the gap about refunds to ann@example.com",
        covers=(
            "POST /gaps/{gap_id}/actions",
            "POST /gaps/{gap_id}/recheck",
            "update_gap",
            "recheck_gap",
        ),
        returns=lambda c, kb, a: (
            back("gaps.decide", "gap", "id", decision="reopen")(c, kb, a)
            if a["decision"] in ("reject", "fix_applied")
            else {}
        ),
    ),
    act(
        "conflicts.decide",
        "Settle a disagreement between two documents.",
        "Settle a disagreement",
        "Settle it",
        _settle_conflict,
        text("claim", "the disagreement", find=_conflict, holds=("id",)),
        choice("decision", "prefer, archive or dismiss", "prefer", "archive", "dismiss"),
        choice("side", "which side, a or b", "a", "b", needed=False),
        text("note", "a note", needed=False),
        area=LEARNING,
        level=4,
        right=ARTIFACTS,
        undo="No undo: a document taken out can be brought back",
        example="Prefer the handbook on the refund period",
        covers=("POST /conflicts/{conflict_id}/resolve", "conflicts"),
        schedulable=False,
    ),
    act(
        "corrections.decide",
        "Accept, turn down or take back a correction.",
        "Decide on a correction",
        "Decide",
        _correction,
        text("correction", "the correction", find=_corrected, holds=("id",)),
        choice("decision", "accept, reject or undo", "accept", "reject", "undo"),
        area=LEARNING,
        level=4,
        right=ARTIFACTS,
        undo="Say the fact again",
        example="Take back the correction about Acme's website",
        covers=(
            "POST /corrections/{correction_id}/undo",
            "POST /corrections/{correction_id}/decision",
        ),
        schedulable=False,
    ),
)
