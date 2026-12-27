from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query
from pydantic import BaseModel

from pheasant.services import briefs, changes, findings, job_spaces, reliance


class BriefBody(BaseModel):
    task: str
    knowledge_base: str | None = None
    max_tokens: int = briefs.DEFAULT_TOKENS
    since: str | None = None
    session: str = ""
    agent: str = ""
    principal: str | None = None
    principal_groups: list[str] | None = None
    paths: list[str] = []


class HookBody(BaseModel):
    hook: str = "SessionStart"
    task: str
    knowledge_base: str | None = None
    since: str | None = None
    session: str = ""


class FindingsBody(BaseModel):
    findings: list[dict[str, Any]]
    agent: str = ""
    session: str = ""
    job: str | None = None
    knowledge_base: str | None = None
    principal: str | None = None


class FlagBody(BaseModel):
    reason: str
    agent: str = ""
    session: str = ""
    knowledge_base: str | None = None
    principal: str | None = None


class ReviewBody(BaseModel):
    action: str
    version: int
    reason: str = ""
    text: str | None = None
    knowledge_base: str | None = None
    principal: str | None = None


class JobBody(BaseModel):
    task: str = ""
    parts: list[str] = []
    job: str | None = None
    key: str = ""
    agent: str = ""
    session: str = ""
    knowledge_base: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


class ClaimBody(BaseModel):
    agent: str = ""
    part: int | None = None
    epoch: int | None = None
    done: bool = False
    result: str = ""
    knowledge_base: str | None = None
    principal: str | None = None


def register_work_routes(app: FastAPI, services: Any) -> None:
    @app.post(
        "/briefs",
        description=(
            "What this knowledge base already knows about a task, in about 1,500 tokens.\n"
            "No model writes it. An empty list comes with the reason."
        ),
    )
    def make_brief(body: BriefBody) -> dict:
        values = body.model_dump()
        return briefs.build(
            services, briefs.BriefRequest(**{**values, "paths": tuple(values["paths"])})
        )

    @app.post(
        "/briefs/hook",
        description="The same brief as the JSON a Claude Code hook prints.",
    )
    def brief_for_hook(body: HookBody) -> dict:
        return briefs.for_hook(
            services,
            body.hook,
            briefs.BriefRequest(
                body.task, body.knowledge_base, since=body.since, session=body.session
            ),
        )

    @app.get(
        "/artifacts/findings", description="Findings by state: proposed ones wait for a person."
    )
    def list_findings(
        state: str | None = "proposed",
        knowledge_base: str | None = None,
        principal: str | None = None,
        limit: int = 50,
    ) -> dict:
        return findings.list_findings(
            services,
            state=state or None,
            knowledge_base=knowledge_base,
            principal=principal,
            limit=limit,
        )

    @app.post(
        "/artifacts/findings",
        description="Leave findings that each cite a page. A person confirms them.",
    )
    def leave_findings(body: FindingsBody) -> dict:
        return findings.leave(
            services,
            findings.LeaveRequest(
                findings.parse(body.findings),
                body.agent,
                body.session,
                body.knowledge_base,
                body.principal,
                body.job,
            ),
        )

    @app.get("/artifacts/findings/{finding_id}")
    def get_finding(
        finding_id: str, knowledge_base: str | None = None, principal: str | None = None
    ) -> dict:
        return findings.get(
            services, finding_id, knowledge_base=knowledge_base, principal=principal
        )

    @app.post(
        "/artifacts/findings/{finding_id}/flag",
        description="Say a shared finding looks wrong. It leaves briefs until a person looks.",
    )
    def flag_finding(finding_id: str, body: FlagBody) -> dict:
        return findings.flag(services, finding_id, **body.model_dump())

    @app.post(
        "/artifacts/records/{finding_id}/review",
        description=(
            "Confirm or reject the version of a finding you read. A finding that changed\n"
            "since is refused, and a second press does nothing more."
        ),
    )
    def review_finding(finding_id: str, body: ReviewBody) -> dict:
        return findings.review(services, finding_id, **body.model_dump())

    @app.get(
        "/documents/{document_id:path}/reliance",
        description=(
            "What cites a document: drafts, watched questions, saved answers, findings and\n"
            "agent briefs. The document is its id, `source/path` or a file name."
        ),
    )
    def document_reliance(
        document_id: str,
        source_name: str | None = None,
        knowledge_base: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        return reliance.who_relies_on(
            services,
            document_id,
            source_name=source_name,
            knowledge_base=knowledge_base,
            principal=principal,
            principal_groups=principal_groups,
        )

    @app.get(
        "/changes",
        description="Changes to documents and findings the caller may open, from `cursor` on.",
    )
    def list_changes(
        cursor: str | None = None,
        kinds: list[str] | None = Query(default=None),
        knowledge_base: str | None = None,
        limit: int = changes.LIMIT,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        return changes.list_changes(
            services,
            cursor=cursor,
            kinds=kinds,
            knowledge_base=knowledge_base,
            limit=limit,
            principal=principal,
            principal_groups=principal_groups,
        )

    @app.post("/agent-jobs", description="Open a job several agents share, or join one by its id.")
    def open_agent_job(body: JobBody) -> dict:
        values = body.model_dump()
        return job_spaces.open_space(
            services, job_spaces.OpenRequest(**{**values, "parts": tuple(values["parts"])})
        )

    @app.get("/agent-jobs")
    def list_agent_jobs(
        knowledge_base: str | None = None, principal: str | None = None, limit: int = 50
    ) -> dict:
        return job_spaces.list_jobs(
            services, knowledge_base=knowledge_base, principal=principal, limit=limit
        )

    @app.get("/agent-jobs/{job_id}")
    def get_agent_job(
        job_id: str, knowledge_base: str | None = None, principal: str | None = None
    ) -> dict:
        return job_spaces.get(services, job_id, knowledge_base=knowledge_base, principal=principal)

    @app.post(
        "/agent-jobs/{job_id}/claim",
        description="Take the next open part, extend a claim, or finish a part and take the next.",
    )
    def claim_agent_work(job_id: str, body: ClaimBody) -> dict:
        return job_spaces.claim(services, job_spaces.ClaimRequest(job=job_id, **body.model_dump()))

    @app.post("/agent-jobs/{job_id}/close")
    def close_agent_job(
        job_id: str, knowledge_base: str | None = None, principal: str | None = None
    ) -> dict:
        return job_spaces.close(
            services, job_id, knowledge_base=knowledge_base, principal=principal
        )
