from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from pheasant.services.guard_errors import ContentGuardBlocked
from pheasant_capture import agent_log, browser_pages, guide, rescue, service, trail


class HighlightBody(BaseModel):
    exact: str = ""
    text: str | None = None
    prefix: str = ""
    suffix: str = ""
    note: str = ""


class CaptureBody(BaseModel):
    url: str
    title: str = ""
    html: str | None = None
    markdown: str | None = None
    text: str | None = None
    note: str = ""
    highlights: list[HighlightBody] = Field(default_factory=list)
    origin: str = "capture"
    knowledge_base: str | None = None
    private: bool | None = None


class PatchBody(BaseModel):
    private: bool


class TrailBatch(BaseModel):
    origin: str
    events: list[dict[str, Any]]
    knowledge_base: str | None = None


class TrailNote(BaseModel):
    url: str | None = None
    path: str | None = None
    agent: str = "agent"
    task: str | None = None
    title: str = ""
    text: str | None = None
    knowledge_base: str | None = None


class AgentEvents(BaseModel):
    events: list[dict[str, Any]]
    knowledge_base: str | None = None


class RescuedPageBody(BaseModel):
    url: str
    html: str | None = None
    markdown: str | None = None
    text: str | None = None
    title: str = ""


class RescueItems(BaseModel):
    token: str
    items: list[RescuedPageBody]


class EverySync(BaseModel):
    every_sync: bool


class CheckBody(BaseModel):
    url: str


class BrowserPages(BaseModel):
    source: str
    site: str | None = None


class DismissPages(BrowserPages):
    drop_pages: bool = False


def guard_refusal(exc: ContentGuardBlocked) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content={
            "detail": str(exc),
            "code": exc.code,
            "retryable": False,
            "detectors": exc.detectors,
        },
    )


def register_capture_routes(app: FastAPI, *, services: Any) -> None:
    from pheasant_capture.ai_history.http import register_history_routes

    register_history_routes(app, services=services)
    register_rescue_routes(app, services=services)

    @app.post("/captures", description="Save a page, its note and highlights; one receipt.")
    def create_capture(body: CaptureBody) -> Any:
        request = service.CaptureRequest(
            url=body.url,
            title=body.title,
            html=body.html,
            markdown=body.markdown,
            text=body.text,
            note=body.note,
            highlights=service.highlights_of([h.model_dump() for h in body.highlights]),
            origin=body.origin,
            knowledge_base=body.knowledge_base,
            private=body.private,
        )
        try:
            return service.capture(services, request)
        except ContentGuardBlocked as exc:
            return guard_refusal(exc)

    @app.get(
        "/capture-guide",
        description="How to use captures, trail and agent research here, from your real state.",
    )
    def capture_guide(request: Request) -> dict:
        from pheasant.api.mcp_connect import request_origin

        origin = request_origin(request.headers, request.url.scheme, request.url.netloc)
        return guide.capture_guide(services, region_url=origin)

    @app.get("/captures", description="Your captures, newest first.")
    def list_captures(
        origin: str | None = None,
        url: str | None = None,
        knowledge_base: str | None = None,
        limit: int = 50,
    ) -> dict:
        return service.list_captures(
            services, origin=origin, url=url, knowledge_base=knowledge_base, limit=limit
        )

    @app.get("/captures/{capture_id}", description="One capture with highlights and versions.")
    def get_capture(capture_id: str) -> dict:
        return service.get_capture(services, capture_id)

    @app.patch("/captures/{capture_id}", description="Make a capture private or shared.")
    def patch_capture(capture_id: str, body: PatchBody) -> dict:
        return service.set_capture_private(services, capture_id, body.private)

    @app.delete("/captures/{capture_id}", description="Remove a capture from the index.")
    def delete_capture(capture_id: str) -> dict:
        return service.delete_capture(services, capture_id)

    @app.post("/trail/events", description="Report up to 500 trail events; the gates decide.")
    def trail_events(body: TrailBatch) -> dict:
        return trail.ingest(services, body.origin, body.events, body.knowledge_base)

    @app.post(
        "/trail/agent-events",
        description="Report agent searches, fetches and session events; replays never double.",
    )
    def agent_events(body: AgentEvents) -> dict:
        return agent_log.record(services, body.events, body.knowledge_base)

    @app.get("/agent-searches", description="Your agents' searches and fetches, newest first.")
    def list_agent_searches(
        session: str | None = None,
        agent: str | None = None,
        repo: str | None = None,
        knowledge_base: str | None = None,
        tool: str | None = None,
        query: str | None = None,
        kind: str | None = None,
        run: str | None = None,
        since: str | None = None,
        until: str | None = None,
        date: str | None = None,
        limit: int = 100,
    ) -> dict:
        return agent_log.list_searches(
            services,
            limit=limit,
            session=session,
            agent=agent,
            repo=repo,
            knowledge_base=knowledge_base,
            tool=tool,
            query=query,
            kind=kind,
            run=run,
            since=since,
            until=until,
            date=date,
        )

    @app.delete("/agent-searches", description="Delete your agent log by the same filters, or all.")
    def delete_agent_searches(
        session: str | None = None,
        agent: str | None = None,
        repo: str | None = None,
        knowledge_base: str | None = None,
        tool: str | None = None,
        query: str | None = None,
        kind: str | None = None,
        run: str | None = None,
        since: str | None = None,
        until: str | None = None,
        date: str | None = None,
        event_id: str | None = None,
        all: bool = False,  # noqa: A002 - the documented query parameter
    ) -> dict:
        return agent_log.delete_searches(
            services,
            everything=all,
            session=session,
            agent=agent,
            repo=repo,
            knowledge_base=knowledge_base,
            tool=tool,
            query=query,
            kind=kind,
            run=run,
            since=since,
            until=until,
            date=date,
            event_id=event_id,
        )

    @app.post("/trail/note", description="Report what an agent read; the same four gates.")
    def trail_note(body: TrailNote) -> dict:
        return trail.note(services, **body.model_dump())

    @app.get("/trail/settings", description="Your trail collectors, rules and retention.")
    def trail_settings() -> dict:
        return trail.get_settings(services)

    @app.put("/trail/settings", description="Change your trail settings; audited.")
    def put_trail_settings(body: dict[str, Any]) -> dict:
        return trail.put_settings(services, body)

    @app.get("/trail/sessions", description="Your trail by session, with uploads.")
    def trail_sessions(
        session: str | None = None,
        site: str | None = None,
        date: str | None = None,
        limit: int = 50,
    ) -> dict:
        return trail.list_sessions(services, limit=limit, session=session, site=site, date=date)

    @app.get("/trail", description="Your trail events with signals and score.")
    def list_trail(
        session: str | None = None,
        site: str | None = None,
        date: str | None = None,
        since: str | None = None,
        until: str | None = None,
        decision: str | None = None,
        limit: int = 100,
    ) -> dict:
        return trail.list_trail(
            services,
            limit=limit,
            session=session,
            site=site,
            date=date,
            since=since,
            until=until,
            decision=decision,
        )

    @app.post("/trail/{event_id}/remove", description="Mark a trail item as noise.")
    def remove_from_trail(event_id: str) -> dict:
        return trail.remove(services, event_id)

    @app.delete("/trail", description="Forget your trail by site, time range, url or all.")
    def forget_trail(
        site: str | None = None,
        since: str | None = None,
        until: str | None = None,
        url: str | None = None,
        all: bool = False,  # noqa: A002 - the documented query parameter
    ) -> dict:
        return trail.forget(services, site=site, since=since, until=until, url=url, everything=all)


def register_rescue_routes(app: FastAPI, *, services: Any) -> None:
    @app.get("/me/browser-jobs", description="Sync rescues you may read with your browser.")
    def my_browser_jobs(
        status: str | None = "open", knowledge_base: str | None = None, source: str | None = None
    ) -> Any:
        return rescue.list_jobs(
            services, status=status or None, knowledge_base=knowledge_base, source=source
        )

    @app.post(
        "/browser-jobs/dismiss",
        description=(
            "Set a source's unread pages aside, all of them or one site's; "
            "drop_pages also takes them off the source's URL list."
        ),
    )
    def dismiss_browser_pages(body: DismissPages) -> Any:
        return browser_pages.dismiss(services, body.source, body.site, drop_pages=body.drop_pages)

    @app.post("/browser-jobs/reopen", description="Ask again for pages that were set aside.")
    def reopen_browser_pages(body: BrowserPages) -> Any:
        return browser_pages.reopen(services, body.source, body.site)

    @app.get("/browser-jobs/{job_id}", description="One sync rescue with its page list.")
    def browser_job(job_id: str) -> Any:
        return rescue.describe_job(services, job_id)

    @app.post(
        "/browser-jobs/{job_id}/token",
        description="A single-use token for this job, its pages and you, for 30 minutes.",
    )
    def browser_job_token(job_id: str) -> Any:
        return rescue.issue_token(services, job_id)

    @app.post("/browser-jobs/{job_id}/items", description="The pages your browser read.")
    def browser_job_items(job_id: str, body: RescueItems) -> Any:
        items = [rescue.RescuedItem(**item.model_dump()) for item in body.items]
        return rescue.submit_items(services, job_id, body.token, items)

    @app.post(
        "/browser-jobs/{job_id}/archive",
        description="One ZIP of the job's pages with a manifest.json; the token in a header.",
    )
    async def browser_job_archive(job_id: str, request: Request) -> Any:
        data = await request.body()
        token = request.headers.get("x-pheasant-rescue-token", "")
        name = request.headers.get("x-pheasant-archive-name", "rescue.zip")
        return rescue.submit_archive(services, job_id, token, data, name)

    @app.put("/browser-jobs/{job_id}/every-sync", description="Rescue on every scheduled sync.")
    def browser_job_every_sync(job_id: str, body: EverySync) -> Any:
        return rescue.set_every_sync(services, job_id, body.every_sync)

    @app.post("/browser-jobs/{job_id}/check", description="Share a page you read and checked.")
    def browser_job_check(job_id: str, body: CheckBody) -> Any:
        return rescue.check_page(services, job_id, body.url)
