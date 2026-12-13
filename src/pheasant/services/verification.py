"""Verified answers: a person vouches for a watched question's answer.

A verification is one ``answer_verifications`` row per question artifact: who
verified it, when, until when (30, 90 or 180 days, or open-ended) and which
answer version they read. It is never an access rule and changes no ranking;
an answer simply carries ``verification`` so a reader knows someone checked it.

It lapses by itself. The watch re-check (`services/watch_recheck.py`) calls
:func:`lapse` the moment the question's evidence moves -- a cited document
changed, a new one matched -- and the row turns ``needs_recheck`` with a
notice to the verifier, so a verification never outlives the sources it read.
One whose date passes reads ``expired`` without any write (:func:`state_of`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, audit
from pheasant.services.errors import ArtifactNotFound, InvalidRequest

#: The durations a verification may be given, in days (None: until it lapses).
DURATIONS = (30, 90, 180, None)
VERIFIED, NEEDS_RECHECK, EXPIRED = "verified", "needs_recheck", "expired"
LAPSED_REASON = "verification_lapsed"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _kb(context: ServiceContext) -> str:
    return context.config.knowledge_base_id


def state_of(row: dict[str, Any], now: datetime | None = None) -> str:
    """``verified``, ``needs_recheck`` or ``expired`` (a date is read, never written)."""

    if row.get("state") != VERIFIED:
        return str(row.get("state") or NEEDS_RECHECK)
    until = row.get("until_at")
    if until and str(until) <= _iso(now or _now()):
        return EXPIRED
    return VERIFIED


def _shape(row: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    return {
        "by": row["verified_by"],
        "at": row["verified_at"],
        "until": row.get("until_at"),
        "state": state_of(row, now),
        "version": int(row.get("answer_version") or 0),
        "lapsed_at": row.get("lapsed_at"),
        "reason": row.get("reason"),
    }


def blocks(state: Any, artifact_ids: list[str]) -> dict[str, dict[str, Any]]:
    """``{artifact_id: verification}`` for the ids that have one, in one statement."""

    if not artifact_ids:
        return {}
    marks = ",".join("?" for _ in artifact_ids)
    rows = state.rows(
        f"SELECT * FROM answer_verifications WHERE artifact_id IN ({marks})", tuple(artifact_ids)
    )
    now = _now()
    return {str(row["artifact_id"]): _shape(dict(row), now) for row in rows}


def _question(context: ServiceContext, watch_id: str, principal: str | None) -> dict[str, Any]:
    from pheasant.services import artifacts

    record = artifacts._load(context, watch_id, principal)
    if record.get("kind") != "question" or record.get("archived_at"):
        raise ArtifactNotFound(watch_id)
    return record


def verify(
    context: ServiceContext,
    watch_id: str,
    days: int | None = 90,
    principal: str | None = None,
) -> dict[str, Any]:
    """Vouch for a watched question's current answer for ``days`` (30, 90, 180 or None)."""

    require_permission("sources.manage")
    if days not in DURATIONS:
        raise InvalidRequest("days must be 30, 90, 180 or null (until the evidence changes)")
    record = _question(context, watch_id, principal)
    from pheasant.services.watches import _version, _who

    who = _who(principal)
    now = _now()
    until = _iso(now + timedelta(days=days)) if days else None
    version = _version(record)
    context.state.execute(
        "INSERT INTO answer_verifications(artifact_id, verified_by, verified_at, until_at, "
        "state, answer_version, lapsed_at, reason) VALUES(?,?,?,?,?,?,NULL,NULL) "
        "ON CONFLICT(artifact_id) DO UPDATE SET verified_by=excluded.verified_by, "
        "verified_at=excluded.verified_at, until_at=excluded.until_at, state=excluded.state, "
        "answer_version=excluded.answer_version, lapsed_at=NULL, reason=NULL",
        (str(record["id"]), who, _iso(now), until, VERIFIED, version),
    )
    audit.record(
        context.state,
        "answer.verified",
        "artifact",
        str(record["id"]),
        knowledge_base=_kb(context),
        details={"days": days, "version": version},
    )
    return {
        "artifact_id": record["id"],
        "verification": blocks(context.state, [record["id"]])[str(record["id"])],
    }


def unverify(context: ServiceContext, watch_id: str, principal: str | None = None) -> dict:
    """Withdraw a verification. Whoever may verify may withdraw one."""

    require_permission("sources.manage")
    record = _question(context, watch_id, principal)
    removed = context.state.execute_returning(
        "DELETE FROM answer_verifications WHERE artifact_id=? RETURNING artifact_id",
        (str(record["id"]),),
    )
    if removed:
        audit.record(
            context.state,
            "answer.unverified",
            "artifact",
            str(record["id"]),
            knowledge_base=_kb(context),
        )
    return {"artifact_id": record["id"], "removed": bool(removed), "verification": None}


def list_verifications(
    context: ServiceContext, *, state: str | None = None, limit: int = 100
) -> dict[str, Any]:
    """Every verification in this knowledge base, those needing a re-check first."""

    require_permission("knowledge.use")
    if state not in (None, VERIFIED, NEEDS_RECHECK, EXPIRED):
        raise InvalidRequest("state must be verified, needs_recheck or expired")
    rows = context.state.rows(
        "SELECT v.*, a.title, a.payload_json FROM answer_verifications v "
        "JOIN saved_artifacts a ON a.id=v.artifact_id WHERE a.kb_id=? AND a.archived_at IS NULL "
        "ORDER BY v.verified_at DESC",
        (_kb(context),),
    )
    import json

    now = _now()
    items = []
    for row in rows:
        shaped = _shape(dict(row), now)
        if state and shaped["state"] != state:
            continue
        try:
            question = (json.loads(row["payload_json"] or "{}") or {}).get("question")
        except ValueError:
            question = None
        items.append(
            {
                "artifact_id": row["artifact_id"],
                "title": row["title"],
                "question": question,
                "verification": shaped,
            }
        )
    order = {NEEDS_RECHECK: 0, EXPIRED: 1, VERIFIED: 2}
    items.sort(key=lambda item: order.get(item["verification"]["state"], 3))
    limit = max(1, min(int(limit), 500))
    return {"verifications": items[:limit], "count": len(items)}


def lapse(context: ServiceContext, record: dict[str, Any], reason: str) -> bool:
    """The evidence moved: a live verification turns ``needs_recheck``; its verifier is told."""

    artifact_id = str(record["id"])
    lapsed = context.state.execute_returning(
        "UPDATE answer_verifications SET state=?, lapsed_at=?, reason=? "
        "WHERE artifact_id=? AND state=? RETURNING verified_by",
        (NEEDS_RECHECK, _iso(_now()), reason, artifact_id, VERIFIED),
    )
    if not lapsed:
        return False
    from pheasant.services.watches import MAX_ANSWER_CHARS, _ordered_id

    payload = record.get("payload") or {}
    context.state.execute(
        "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, question, title, "
        "reason, actor, batch_id, last_answer, restorable, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            _ordered_id("wn"),
            _kb(context),
            str(lapsed[0]["verified_by"]),
            artifact_id,
            payload.get("question"),
            record.get("title"),
            LAPSED_REASON,
            None,
            None,
            str(payload.get("answer") or "")[:MAX_ANSWER_CHARS],
            0,
            _iso(_now()),
        ),
    )
    audit.record(
        context.state,
        "answer.verification_lapsed",
        "artifact",
        artifact_id,
        knowledge_base=_kb(context),
        details={"reason": reason},
        actor="pheasant",
    )
    return True


def for_question(context: ServiceContext, question: str) -> dict[str, Any] | None:
    """The verification of a watched question asking exactly ``question``, if any.

    Reads only verified question artifacts (a handful), so an answer pays one
    small statement, and nothing when the region has none.
    """

    from pheasant.services.watches import _normalized

    wanted = _normalized(question or "")
    if not wanted:
        return None
    rows = context.state.rows(
        "SELECT v.*, a.payload_json FROM answer_verifications v JOIN saved_artifacts a "
        "ON a.id=v.artifact_id WHERE a.kb_id=? AND a.kind='question' AND a.archived_at IS NULL",
        (_kb(context),),
    )
    import json

    for row in rows:
        try:
            asked = (json.loads(row["payload_json"] or "{}") or {}).get("question") or ""
        except ValueError:
            continue
        if _normalized(str(asked)) == wanted:
            return {"artifact_id": row["artifact_id"], **_shape(dict(row))}
    return None
