from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pheasant.persistence import job_space
from pheasant.security.authorization import require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, audit, briefs, findings, kb_scope
from pheasant.services.errors import ClaimLost, InvalidRequest, JobClosed, JobSpaceNotFound

MAX_PARTS = 50
MAX_TITLE = 300
MAX_RESULT = 2_000


@dataclass(frozen=True)
class OpenRequest:
    task: str = ""
    parts: tuple[str, ...] = ()
    job: str | None = None
    key: str = ""
    agent: str = ""
    session: str = ""
    knowledge_base: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


@dataclass(frozen=True)
class ClaimRequest:
    job: str
    agent: str = ""
    part: int | None = None
    epoch: int | None = None
    done: bool = False
    result: str = ""
    knowledge_base: str | None = None
    principal: str | None = None


def _who(principal: str | None) -> str:
    return effective_principal(principal) or ""


def _titles(parts: Any) -> list[str]:
    titles = [" ".join(str(part).split()) for part in parts or ()]
    if len(titles) > MAX_PARTS:
        raise InvalidRequest(f"a job has at most {MAX_PARTS} parts")
    if any(not title or len(title) > MAX_TITLE for title in titles):
        raise InvalidRequest(f"each part needs a title of at most {MAX_TITLE} characters")
    return titles


def _held(
    context: ServiceContext, job_id: str, kb_id: str, principal: str | None, *, live: bool = True
) -> dict[str, Any]:
    job = job_space.job(context.state, str(job_id or ""))
    if job is None or job["kb_id"] != kb_id or job["principal"] != _who(principal):
        raise JobSpaceNotFound(str(job_id))
    if live and job["closed_at"]:
        raise JobClosed(str(job_id))
    return job


def require_open(
    context: ServiceContext, job_id: str, kb_id: str, principal: str | None
) -> dict[str, Any]:
    return _held(context, job_id, kb_id, principal)


def _shape(context: ServiceContext, job: dict[str, Any], principal: str | None) -> dict[str, Any]:
    parts = job_space.parts(context.state, job["id"])
    return {
        "job": job["id"],
        "task": job["task"],
        "state": "closed" if job["closed_at"] else "open",
        "opened_by": job["agent"],
        "created_at": job["created_at"],
        "closed_at": job["closed_at"],
        "closed_reason": job["closed_reason"],
        "parts": parts,
        "left": sum(part["state"] != "done" for part in parts),
        "findings": findings.of_job(context, job["id"], job["kb_id"], principal),
    }


def open_space(context: ServiceContext, request: OpenRequest) -> dict[str, Any]:
    require_permission("knowledge.use")
    titles = _titles(request.parts)
    with kb_scope.bound(context.knowledge_base(request.knowledge_base)):
        kb_id = context.knowledge_base()
        if request.job:
            job = _held(context, request.job, kb_id, request.principal)
            opened = False
        else:
            task = str(request.task or "").strip()
            if not task or len(task) > briefs.MAX_TASK:
                raise InvalidRequest(
                    f"say what the job is, in at most {briefs.MAX_TASK} characters"
                )
            job_id, opened = job_space.open_job(
                context.state,
                kb_id=kb_id,
                principal=_who(request.principal),
                key=request.key.strip()[:400] or job_space.default_key(task, request.session),
                task=task,
                agent=request.agent.strip()[:120],
                parts=titles,
            )
            job = job_space.job(context.state, job_id)
            if opened:
                audit.record(
                    context.state,
                    "agent_job.opened",
                    "agent_job",
                    job_id,
                    knowledge_base=kb_id,
                    details={"agent": request.agent, "parts": len(titles)},
                )
        if titles and not opened:
            with context.state.conn:
                job_space.add_parts(context.state, job["id"], titles)
        brief = briefs.build(
            context,
            briefs.BriefRequest(
                task=job["task"],
                session=request.session,
                agent=request.agent,
                principal=request.principal,
                principal_groups=request.principal_groups,
            ),
        )
        return {
            "knowledge_base": kb_id,
            "opened": opened,
            **_shape(context, job, request.principal),
            "brief": brief["text"] or brief["reason"],
        }


def claim(context: ServiceContext, request: ClaimRequest) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(request.knowledge_base)
    job = _held(context, request.job, kb_id, request.principal)
    minutes = float(context.config.agents.claim_minutes)
    finished = None
    if request.epoch is not None:
        if request.part is None:
            raise InvalidRequest("name the part this epoch belongs to")
        if not request.done:
            renewed = job_space.extend(
                context.state, job["id"], int(request.part), int(request.epoch), minutes
            )
            if renewed is None:
                raise ClaimLost(job["id"], int(request.part))
            return {
                "knowledge_base": kb_id,
                "claimed": renewed,
                **_shape(context, job, request.principal),
            }
        if len(request.result) > MAX_RESULT:
            raise InvalidRequest(f"a result is at most {MAX_RESULT} characters")
        if not job_space.finish(
            context.state, job["id"], int(request.part), int(request.epoch), request.result.strip()
        ):
            raise ClaimLost(job["id"], int(request.part))
        finished = int(request.part)
    elif request.done:
        raise InvalidRequest("finishing a part needs the epoch its claim returned")
    mine = job_space.claim(
        context.state,
        job["id"],
        request.agent.strip()[:120],
        minutes,
        None if finished else request.part,
    )
    return {
        "knowledge_base": kb_id,
        "claimed": mine,
        "finished": finished,
        **_shape(context, job, request.principal),
    }


def close(
    context: ServiceContext,
    job_id: str,
    *,
    knowledge_base: str | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    job = _held(context, job_id, kb_id, principal, live=False)
    if job_space.close(context.state, job["id"], "done"):
        audit.record(
            context.state, "agent_job.closed", "agent_job", job["id"], knowledge_base=kb_id
        )
    return _shape(context, job_space.job(context.state, job["id"]), principal)


def get(
    context: ServiceContext,
    job_id: str,
    *,
    knowledge_base: str | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    return _shape(context, _held(context, job_id, kb_id, principal, live=False), principal)


def list_jobs(
    context: ServiceContext,
    *,
    knowledge_base: str | None = None,
    principal: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    rows = context.state.rows(
        "SELECT j.id AS job, j.task, j.agent, j.created_at, j.closed_at, j.closed_reason, "
        "COUNT(p.part) AS parts, COUNT(p.part) FILTER (WHERE p.state='done') AS done "
        "FROM agent_jobs j LEFT JOIN agent_job_parts p ON p.job_id=j.id "
        "WHERE j.kb_id=? AND j.principal=? GROUP BY j.id "
        "ORDER BY (j.closed_at IS NOT NULL), j.created_at DESC LIMIT ?",
        (kb_id, _who(principal), max(1, min(int(limit), 200))),
    )
    return {"knowledge_base": kb_id, "jobs": [dict(row) for row in rows]}
