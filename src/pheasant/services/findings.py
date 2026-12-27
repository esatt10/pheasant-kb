from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import change_events, reliance
from pheasant.persistence.finding_columns import RULE
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import (
    FindingChanged,
    FindingNotFound,
    InvalidRequest,
)

KINDS = (
    "fact",
    "decision",
    "dead_end",
    "how_to",
    "alias",
    "preference",
    "exclusion",
)
RANKING_KINDS = frozenset({"alias", "preference", "exclusion"})
PROPOSED, SHARED, NEEDS_LOOK, EXPIRED, REJECTED = (
    "proposed",
    "shared",
    "needs_a_look",
    "expired",
    "rejected",
)
_STORED = {
    PROPOSED: "pending",
    SHARED: "admitted",
    NEEDS_LOOK: "needs_look",
    EXPIRED: "expired",
    REJECTED: "rejected",
}
STATES = tuple(_STORED)
_SHOWN = {stored: shown for shown, stored in _STORED.items()}
_MOVES = {
    "confirm": ((PROPOSED, NEEDS_LOOK, EXPIRED), SHARED),
    "reject": ((PROPOSED, SHARED, NEEDS_LOOK), REJECTED),
    "flag": ((SHARED,), NEEDS_LOOK),
    "expire": ((SHARED, NEEDS_LOOK), EXPIRED),
}
MAX_FINDINGS = 20
MAX_TEXT = 2_000
MAX_REASON = 600
MAX_PAGES = 12


@dataclass(frozen=True)
class Finding:
    text: str
    kind: str = "fact"
    evidence: tuple[dict[str, Any], ...] = ()
    reason: str = ""
    subject: str | None = None


@dataclass(frozen=True)
class LeaveRequest:
    findings: tuple[Finding, ...]
    agent: str = ""
    session: str = ""
    knowledge_base: str | None = None
    principal: str | None = None
    job: str | None = None
    must_cite: bool = field(default=True, kw_only=True)
    carry: dict[str, Any] = field(default_factory=dict, kw_only=True)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _line(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def parse(raw: Any) -> tuple[Finding, ...]:
    if not isinstance(raw, list) or not raw:
        raise InvalidRequest("findings must be a list with at least one finding")
    if len(raw) > MAX_FINDINGS:
        raise InvalidRequest(f"at most {MAX_FINDINGS} findings in one call")
    found = []
    for item in raw:
        if not isinstance(item, dict):
            raise InvalidRequest("each finding is an object with text, kind, evidence and reason")
        evidence = item.get("evidence") or []
        if not isinstance(evidence, list) or not all(isinstance(e, dict) for e in evidence):
            raise InvalidRequest("evidence is a list of {source, path} objects")
        found.append(
            Finding(
                str(item.get("text") or "").strip(),
                str(item.get("kind") or "fact"),
                tuple(evidence),
                str(item.get("reason") or ""),
                item.get("subject"),
            )
        )
    return tuple(found)


def _pages(
    context: ServiceContext, evidence: tuple[dict[str, Any], ...], principal: str | None
) -> list[dict[str, Any]]:
    from pheasant.services.inventory_detail import _rows_for

    if len(evidence) > MAX_PAGES:
        raise InvalidRequest(f"a finding cites at most {MAX_PAGES} pages")
    kb_id, configured = context.knowledge_base(), context.config.knowledge_base_id
    cited = []
    for item in evidence:
        artifact_id = str(item.get("artifact_id") or item.get("id") or "")
        source = kb_scope.qualify(
            kb_id, str(item.get("source") or item.get("source_id") or ""), configured
        )
        path = str(item.get("path") or item.get("relative_path") or "")
        rows = context.state.rows(
            "SELECT id, source_id, relative_path, sha256 FROM artifacts WHERE id=? "
            "OR (source_id=? AND relative_path=?) LIMIT 1",
            (artifact_id, source, path),
        )
        row = rows[0] if rows else None
        if (
            row is None
            or kb_scope.owner_of(str(row["source_id"]), configured) != kb_id
            or not _rows_for(context, [str(row["id"])], principal, None)
        ):
            raise InvalidRequest(
                "cited page not found in this knowledge base: "
                f"{source or '?'}/{path or artifact_id}"
            )
        cited.append(
            {
                "artifact_id": str(row["id"]),
                "source": str(row["source_id"]),
                "path": str(row["relative_path"]),
                "sha256": str(row["sha256"] or ""),
                "chunk_id": str(item.get("chunk_id") or "") or None,
                "quote": _line(item.get("quote"), 300) or None,
            }
        )
    return cited


def leave(context: ServiceContext, request: LeaveRequest) -> dict[str, Any]:
    require_permission("knowledge.use")
    who = effective_principal(request.principal) or None
    with kb_scope.bound(kb_scope.required(context, request.knowledge_base)):
        kb_id = context.knowledge_base()
        if request.job:
            from pheasant.services import job_spaces

            job_spaces.require_open(context, request.job, kb_id, request.principal)
        ready = []
        for finding in request.findings:
            if not finding.text:
                raise InvalidRequest("a finding needs text")
            if len(finding.text) > MAX_TEXT:
                raise InvalidRequest(f"a finding is at most {MAX_TEXT} characters")
            if finding.kind not in KINDS:
                raise InvalidRequest(f"kind must be one of {', '.join(KINDS)}")
            pages = _pages(context, finding.evidence, request.principal)
            if request.must_cite and not pages:
                raise InvalidRequest("a finding must cite at least one page it rests on")
            ready.append((finding, pages))
        left = [_keep(context, kb_id, who, finding, pages, request) for finding, pages in ready]
    return {"knowledge_base": kb_id, "findings": left, "count": len(left)}


def _keep(
    context: ServiceContext,
    kb_id: str,
    who: str | None,
    finding: Finding,
    pages: list[dict[str, Any]],
    request: LeaveRequest,
) -> dict[str, Any]:
    agent, session = request.agent, request.session
    text = " ".join(finding.text.split())
    digest = hashlib.sha256(
        json.dumps([kb_id, who, finding.kind, finding.subject, text.casefold()]).encode()
    ).hexdigest()[:24]
    finding_id, now = f"fi-{digest}", _now()
    with context.state.conn:
        rows = context.state.rows(
            "INSERT INTO memory_candidates(id, rule_id, params_hash, scope, subject, kind, text, "
            "written_by, evidence_json, first_seen, last_seen, status, kb_id, agent, session, "
            "reason, job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen, "
            "observations=memory_candidates.observations+1, "
            "job_id=COALESCE(excluded.job_id, memory_candidates.job_id) "
            "RETURNING version, observations",
            (
                finding_id,
                RULE,
                "",
                "org",
                finding.subject,
                finding.kind,
                finding.text,
                who,
                json.dumps({"pages": pages, "record": request.carry}),
                now,
                now,
                kb_id,
                _line(agent, 120) or None,
                _line(session, 200) or None,
                _line(finding.reason, MAX_REASON) or None,
                request.job or None,
            ),
        )
        if int(rows[0]["observations"]) == 1:
            _announce(context, finding_id, PROPOSED, 1, kb_id)
            reliance.record(
                context.state,
                kb_id,
                reliance.FINDING,
                finding_id,
                reliance.pages_of(pages),
                principal=who,
                title=text,
            )
    if int(rows[0]["observations"]) == 1:
        _audit(context, "finding.proposed", finding_id, kb_id, agent=agent, session=session)
    return shape(_row(context, finding_id, kb_id))


def _announce(
    context: ServiceContext, finding_id: str, state: str, version: int, kb_id: str
) -> None:
    change_events.record(
        context.state,
        f"finding.{state}",
        finding_id,
        version=str(version),
        previous=str(version - 1) if version > 1 else "",
        kb_id=kb_id,
    )


def _audit(
    context: ServiceContext, action: str, finding_id: str, kb_id: str, **details: Any
) -> None:
    audit.record(
        context.state,
        action,
        "finding",
        finding_id,
        knowledge_base=kb_id,
        details={key: value for key, value in details.items() if value},
    )


def _row(context: ServiceContext, finding_id: str, kb_id: str) -> dict[str, Any]:
    rows = context.state.rows(
        "SELECT * FROM memory_candidates WHERE id=? AND rule_id=? AND kb_id=?",
        (finding_id, RULE, kb_id),
    )
    if not rows:
        raise FindingNotFound(finding_id)
    return dict(rows[0])


def _held(row: dict[str, Any]) -> dict[str, Any]:
    try:
        return dict(json.loads(row["evidence_json"] or "{}") or {})
    except ValueError:
        return {}


def _evidence(row: dict[str, Any]) -> list[dict[str, Any]]:
    return list(_held(row).get("pages") or [])


def shape(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "state": _SHOWN.get(str(row["status"]), str(row["status"])),
        "state_reason": row.get("state_reason"),
        "version": int(row.get("version") or 1),
        "kind": row["kind"],
        "text": row["text"],
        "subject": row["subject"],
        "reason": row.get("reason"),
        "evidence": _evidence(row),
        "written_by": row["written_by"],
        "agent": row.get("agent"),
        "session": row.get("session"),
        "job": row.get("job_id"),
        "times_left": int(row["observations"] or 1),
        "created_at": row["first_seen"],
        "decided_by": row["admitted_by"],
        "decided_at": row["decided_at"],
        "last_used_at": row.get("last_used_at"),
        "record_id": row["record_id"],
        "knowledge_base": row.get("kb_id"),
    }


def _readable(
    context: ServiceContext, rows: list[dict[str, Any]], principal: str | None
) -> list[dict[str, Any]]:
    from pheasant.services.inventory_detail import _rows_for

    cited = {str(page["artifact_id"]) for row in rows for page in _evidence(row)}
    existing = {
        str(row["id"])
        for row in context.state.rows(
            "SELECT id FROM artifacts WHERE id = ANY(?::text[])", (sorted(cited),)
        )
    }
    opened = set(_rows_for(context, sorted(cited), principal, None))
    return [
        row
        for row in rows
        if all(str(page["artifact_id"]) in opened for page in _evidence(row))
        or (
            effective_principal(principal) == row["written_by"]
            and not {str(p["artifact_id"]) for p in _evidence(row)} & (existing - opened)
        )
    ]


def visible(
    context: ServiceContext, rows: list[dict[str, Any]], principal: str | None, *, reviewing: bool
) -> list[dict[str, Any]]:
    who = effective_principal(principal) or None
    mine = [
        row
        for row in rows
        if row["written_by"] == who
        or _SHOWN.get(str(row["status"])) in (SHARED, NEEDS_LOOK, EXPIRED)
        or reviewing
    ]
    return _readable(context, mine, principal)


def list_findings(
    context: ServiceContext,
    *,
    state: str | None = PROPOSED,
    knowledge_base: str | None = None,
    principal: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if state is not None and state not in _STORED:
        raise InvalidRequest(f"state must be one of {', '.join(_STORED)}")
    kb_id = context.knowledge_base(knowledge_base)
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT * FROM memory_candidates WHERE rule_id=? AND kb_id=? "
            + ("AND status=? " if state else "")
            + "ORDER BY last_seen DESC, id LIMIT 500",
            (RULE, kb_id, *([_STORED[state]] if state else [])),
        )
    ]
    reviewing = allowed("artifacts.manage")
    seen = visible(context, rows, principal, reviewing=reviewing)
    return {
        "knowledge_base": kb_id,
        "findings": [shape(row) for row in seen[: max(1, min(int(limit), 200))]],
        "count": len(seen),
        "can_review": reviewing,
    }


def of_job(
    context: ServiceContext, job_id: str, kb_id: str, principal: str | None
) -> list[dict[str, Any]]:
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT * FROM memory_candidates WHERE job_id=? AND rule_id=? AND kb_id=? "
            "AND status <> 'rejected' ORDER BY first_seen, id LIMIT 200",
            (job_id, RULE, kb_id),
        )
    ]
    return [
        {
            "id": row["id"],
            "kind": row["kind"],
            "text": row["text"],
            "agent": row["agent"],
            "cites": [f"{page['source']}/{page['path']}" for page in _evidence(row)],
        }
        for row in visible(context, rows, principal, reviewing=False)
    ]


def get(
    context: ServiceContext,
    finding_id: str,
    *,
    knowledge_base: str | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _row(context, finding_id, context.knowledge_base(knowledge_base))
    if not visible(context, [row], principal, reviewing=allowed("artifacts.manage")):
        raise FindingNotFound(finding_id)
    return shape(row)


def _move(
    context: ServiceContext,
    row: dict[str, Any],
    action: str,
    version: int,
    who: str | None,
    *,
    reason: str = "",
    text: str | None = None,
    evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    allowed_from, target = _MOVES[action]
    changed = context.state.rows(
        "UPDATE memory_candidates SET status=?, state_reason=?, version=version+1, "
        "text=COALESCE(?, text), evidence_json=COALESCE(?, evidence_json), admitted_by=?, "
        "decided_at=? WHERE id=? AND version=? AND status = ANY(?::text[]) RETURNING version",
        (
            _STORED[target],
            _line(reason, MAX_REASON) or None,
            text,
            json.dumps({**_held(row), "pages": evidence}) if evidence is not None else None,
            who,
            _now(),
            row["id"],
            int(version),
            [_STORED[state] for state in allowed_from],
        ),
    )
    if not changed:
        raise FindingChanged(str(row["id"]))
    _announce(context, str(row["id"]), target, int(changed[0]["version"]), str(row["kb_id"]))
    return {**row, "version": int(changed[0]["version"])}


def review(
    context: ServiceContext,
    finding_id: str,
    action: str,
    version: int,
    *,
    reason: str = "",
    text: str | None = None,
    knowledge_base: str | None = None,
    principal: str | None = None,
    by_agent: bool = False,
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    if action not in ("confirm", "reject"):
        raise InvalidRequest("action must be confirm or reject")
    if action == "confirm" and by_agent:
        raise InvalidRequest("a person confirms a finding, in Artifacts or in Slack or Teams")
    if action == "reject" and not reason.strip():
        raise InvalidRequest("say why it is rejected; the agent reads the reason")
    with kb_scope.bound(context.knowledge_base(knowledge_base)):
        kb_id = context.knowledge_base()
        row = _row(context, finding_id, kb_id)
        if not _readable(context, [row], principal):
            raise FindingNotFound(finding_id)
        who = effective_principal(principal) or None
        pages = None
        if action == "confirm":
            pages = _pages(context, tuple(_evidence(row)), principal)
            if text is not None and not text.strip():
                raise InvalidRequest("a finding needs text")
        with context.state.conn:
            _move(context, row, action, version, who, reason=reason, text=text, evidence=pages)
        _audit(
            context,
            f"finding.{'confirmed' if action == 'confirm' else 'rejected'}",
            finding_id,
            kb_id,
            agent=row.get("agent"),
            session=row.get("session"),
            reason=reason,
            edited=text is not None and text != row["text"],
        )
        if action == "confirm":
            _write_record(context, finding_id, kb_id, who)
        else:
            _retire(context, row, principal)
        return shape(_row(context, finding_id, kb_id))


def flag(
    context: ServiceContext,
    finding_id: str,
    reason: str,
    *,
    agent: str = "",
    session: str = "",
    knowledge_base: str | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if not reason.strip():
        raise InvalidRequest("say what is wrong with it")
    kb_id = context.knowledge_base(knowledge_base)
    row = _row(context, finding_id, kb_id)
    if not visible(context, [row], principal, reviewing=allowed("artifacts.manage")):
        raise FindingNotFound(finding_id)
    if _SHOWN.get(str(row["status"])) != SHARED:
        return {**shape(row), "flagged": False}
    with context.state.conn:
        _move(
            context,
            row,
            "flag",
            int(row["version"]),
            effective_principal(principal) or None,
            reason=reason,
        )
    _audit(
        context, "finding.flagged", finding_id, kb_id, agent=agent, session=session, reason=reason
    )
    return {**shape(_row(context, finding_id, kb_id)), "flagged": True}


def _open_to_all(context: ServiceContext, pages: list[dict[str, Any]]) -> bool:
    from pheasant.security.acl import is_allowed

    security = context.config.security
    rows = context.state.rows(
        "SELECT id, acl FROM artifacts WHERE id = ANY(?::text[])",
        ([str(page["artifact_id"]) for page in pages],),
    )
    if len({str(row["id"]) for row in rows}) != len({str(p["artifact_id"]) for p in pages}):
        return False
    return not security.acl_enforced or all(
        is_allowed(row["acl"], frozenset(), default_public=security.default_visibility == "public")
        for row in rows
    )


def _write_record(context: ServiceContext, finding_id: str, kb_id: str, who: str | None) -> None:
    from pheasant.services import artifact_records

    row = _row(context, finding_id, kb_id)
    pages = _evidence(row)
    if row["record_id"] or not _open_to_all(context, pages):
        return
    source = "\n".join(f"- [{page['path']}]({page['path']})" for page in pages)
    if row["kind"] in RANKING_KINDS:
        source = ""
    carry = _held(row).get("record") or {}
    written = artifact_records.write(
        context,
        artifact_records.WriteRequest(
            text=str(row["text"]) + (f"\n\nRests on:\n{source}" if source else ""),
            scope="org",
            subject=row["subject"],
            kind=str(row["kind"]),
            tags=(*(carry.get("tags") or ()), "finding"),
            supersedes=carry.get("supersedes"),
            valid_until=carry.get("valid_until"),
            author=row["written_by"] if carry.get("supersedes") else None,
            principal=who,
            channel="review",
        ),
    )
    context.state.execute(
        "UPDATE memory_candidates SET record_id=? WHERE id=?", (written["artifact_id"], finding_id)
    )


def _retire(context: ServiceContext, row: dict[str, Any], principal: str | None) -> None:
    from pheasant.services import artifact_records
    from pheasant.services.errors import ArtifactNotFound

    if not row.get("record_id"):
        return
    try:
        artifact_records._retired(context, str(row["record_id"]), principal)
    except ArtifactNotFound:
        pass
    context.state.execute(
        "UPDATE memory_candidates SET record_id=NULL WHERE id=?", (str(row["id"]),)
    )


def used(context: ServiceContext, finding_ids: list[str]) -> None:
    if finding_ids:
        context.state.execute(
            "UPDATE memory_candidates SET last_used_at=? WHERE id = ANY(?::text[])",
            (_now(), finding_ids),
        )


def recheck(context: ServiceContext, *, unused_days: int, limit: int = 500) -> dict[str, int]:
    moved = {NEEDS_LOOK: 0, EXPIRED: 0}
    changed = context.state.rows(
        "SELECT c.*, p.page->>'path' AS page_path, a.id IS NULL AS gone "
        "FROM memory_candidates c "
        "CROSS JOIN LATERAL jsonb_array_elements(c.evidence_json::jsonb->'pages') AS p(page) "
        "LEFT JOIN artifacts a ON a.id = p.page->>'artifact_id' "
        "WHERE c.rule_id=? AND c.status='admitted' "
        "AND (a.id IS NULL OR a.sha256 IS DISTINCT FROM p.page->>'sha256') LIMIT ?",
        (RULE, int(limit)),
    )
    for row in {str(row["id"]): dict(row) for row in changed}.values():
        why = "was removed" if row["gone"] else "changed"
        if _system_move(context, row, "flag", f"the page {row['page_path']} {why}"):
            moved[NEEDS_LOOK] += 1
    cutoff = (datetime.now(UTC) - timedelta(days=unused_days)).isoformat()
    unused = context.state.rows(
        "SELECT * FROM memory_candidates WHERE rule_id=? AND status IN ('admitted','needs_look') "
        "AND COALESCE(last_used_at, decided_at, first_seen) < ? LIMIT ?",
        (RULE, cutoff, int(limit)),
    )
    for row in unused:
        if _system_move(context, dict(row), "expire", f"not used for {unused_days} days"):
            moved[EXPIRED] += 1
    return moved


def _system_move(context: ServiceContext, row: dict[str, Any], action: str, reason: str) -> bool:
    try:
        with context.state.conn:
            _move(context, row, action, int(row["version"]), "pheasant", reason=reason)
    except FindingChanged:
        return False
    if action == "expire":
        with kb_scope.bound(str(row["kb_id"])):
            _retire(context, row, None)
    audit.record(
        context.state,
        f"finding.{'expired' if action == 'expire' else 'needs_a_look'}",
        "finding",
        str(row["id"]),
        knowledge_base=str(row["kb_id"]),
        details={"reason": reason},
        actor="pheasant",
    )
    return True
