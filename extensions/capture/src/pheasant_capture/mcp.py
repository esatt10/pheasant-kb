from __future__ import annotations

from typing import Any

from pheasant_capture import agent_log, guide, rescue, service, trail
from pheasant_capture.descriptions import TOOLS


def register_capture_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services
    from pheasant_capture.ai_history.mcp import register_history_tools

    register_history_tools(mcp, services, anticipated)

    @mcp.tool(description=TOOLS["get_capture_guide"])
    @anticipated
    def get_capture_guide() -> dict:
        return guide.capture_guide(services)

    @mcp.tool(description=TOOLS["list_browser_jobs"])
    @anticipated
    def list_browser_jobs(
        status: str | None = "open", knowledge_base: str | None = None, source: str | None = None
    ) -> dict:
        return rescue.list_jobs(
            services, status=status or None, knowledge_base=knowledge_base, source=source
        )

    @mcp.tool(description=TOOLS["describe_browser_job"])
    @anticipated
    def describe_browser_job(job_id: str) -> dict:
        return rescue.describe_job(services, job_id)

    @mcp.tool(description=TOOLS["capture_page"])
    @anticipated
    def capture_page(
        url: str,
        title: str = "",
        html: str | None = None,
        markdown: str | None = None,
        text: str | None = None,
        note: str = "",
        highlights: list[Any] | None = None,
        knowledge_base: str | None = None,
        private: bool | None = None,
    ) -> dict:
        return service.capture(
            services,
            service.CaptureRequest(
                url=url,
                title=title,
                html=html,
                markdown=markdown,
                text=text,
                note=note,
                highlights=service.highlights_of(highlights),
                knowledge_base=knowledge_base,
                private=private,
            ),
        )

    @mcp.tool(description=TOOLS["list_captures"])
    @anticipated
    def list_captures(
        origin: str | None = None,
        url: str | None = None,
        knowledge_base: str | None = None,
        limit: int = 50,
    ) -> dict:
        return service.list_captures(
            services, origin=origin, url=url, knowledge_base=knowledge_base, limit=limit
        )

    @mcp.tool(description=TOOLS["get_capture"])
    @anticipated
    def get_capture(capture_id: str) -> dict:
        return service.get_capture(services, capture_id)

    @mcp.tool(description=TOOLS["add_page"])
    @anticipated
    def add_page(
        url: str, markdown: str, knowledge_base: str | None = None, title: str = ""
    ) -> dict:
        return service.add_page(services, url, markdown, knowledge_base, title)

    @mcp.tool(description=TOOLS["trail_note"])
    @anticipated
    def trail_note(
        url: str | None = None,
        path: str | None = None,
        agent: str = "agent",
        task: str | None = None,
        title: str = "",
        text: str | None = None,
        knowledge_base: str | None = None,
    ) -> dict:
        return trail.note(
            services,
            url=url,
            path=path,
            agent=agent,
            task=task,
            title=title,
            text=text,
            knowledge_base=knowledge_base,
        )

    @mcp.tool(description=TOOLS["list_trail"])
    @anticipated
    def list_trail(
        session: str | None = None,
        site: str | None = None,
        date: str | None = None,
        since: str | None = None,
        until: str | None = None,
        decision: str | None = None,
        sessions: bool = False,
        limit: int = 100,
    ) -> dict:
        if sessions:
            return trail.list_sessions(services, limit=limit, session=session, site=site, date=date)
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

    @mcp.tool(description=TOOLS["remove_from_trail"])
    @anticipated
    def remove_from_trail(event_id: str) -> dict:
        return trail.remove(services, event_id)

    @mcp.tool(description=TOOLS["forget_trail"])
    @anticipated
    def forget_trail(
        site: str | None = None,
        since: str | None = None,
        until: str | None = None,
        url: str | None = None,
        all: bool = False,  # noqa: A002 - mirrors DELETE /trail?all=true
    ) -> dict:
        return trail.forget(services, site=site, since=since, until=until, url=url, everything=all)

    @mcp.tool(description=TOOLS["trail_settings"])
    @anticipated
    def trail_settings(settings: dict | None = None) -> dict:
        if settings:
            return trail.put_settings(services, settings)
        return trail.get_settings(services)

    @mcp.tool(description=TOOLS["log_agent_search"])
    @anticipated
    def log_agent_search(
        tool: str = "",
        query: str | None = None,
        url: str | None = None,
        results: Any = None,
        agent: str = "agent",
        session: str | None = None,
        repo: str | None = None,
        run: str | None = None,
        kind: str = "auto",
        idempotency_key: str | None = None,
        kept: list[str] | None = None,
        knowledge_base: str | None = None,
    ) -> dict:
        event = {
            "kind": kind,
            "tool": tool,
            "query": query,
            "url": url,
            "results": results,
            "agent": agent,
            "session": session,
            "repo": repo,
            "run": run,
            "idempotency_key": idempotency_key,
            "kept": kept,
        }
        return agent_log.record(services, [event], knowledge_base)

    @mcp.tool(description=TOOLS["prior_searches"])
    @anticipated
    def prior_searches(query: str, days: float = 7, limit: int = 10) -> dict:
        return agent_log.prior_searches(services, query, days=days, limit=limit)

    @mcp.tool(description=TOOLS["agent_searches"])
    @anticipated
    def agent_searches(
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
