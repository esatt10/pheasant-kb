from __future__ import annotations

from typing import Any

from pheasant.mcp_server.work_descriptions import WORK_TOOLS


def register_work_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    from pheasant.mcp_server import admin_tools, agent_session_tools, media_tools, wiki_tools

    agent_session_tools.register(mcp, tools, anticipated)
    admin_tools.register(mcp, tools, anticipated)
    media_tools.register(mcp, tools, anticipated)
    wiki_tools.register(mcp, tools, anticipated)
    from pheasant.services import (
        acting,
        agent_settings,
        briefs,
        changes,
        findings,
        job_spaces,
        prepared,
        reliance,
        schedules,
    )

    @mcp.tool(description=WORK_TOOLS["get_brief"])
    @anticipated
    def get_brief(
        task: str,
        knowledge_base: str | None = None,
        max_tokens: int = briefs.DEFAULT_TOKENS,
        since: str | None = None,
    ) -> dict:
        found = briefs.build(
            tools.services,
            briefs.BriefRequest(task, knowledge_base, max_tokens, since),
        )
        return {
            key: found[key]
            for key in ("knowledge_base", "id", "text", "items", "left_out", "reason")
        }

    @mcp.tool(description=WORK_TOOLS["leave_findings"])
    @anticipated
    def leave_findings(
        findings: list[dict[str, Any]],
        knowledge_base: str | None = None,
        agent: str = "",
        session: str = "",
        job: str | None = None,
    ) -> dict:
        return _findings.leave(
            tools.services,
            _findings.LeaveRequest(
                _findings.parse(findings), agent, session, knowledge_base, None, job
            ),
        )

    _findings = findings

    @mcp.tool(description=WORK_TOOLS["flag_finding"])
    @anticipated
    def flag_finding(
        finding: str, reason: str, knowledge_base: str | None = None, agent: str = ""
    ) -> dict:
        return _findings.flag(
            tools.services, finding, reason, agent=agent, knowledge_base=knowledge_base
        )

    @mcp.tool(description=WORK_TOOLS["open_job"])
    @anticipated
    def open_job(
        task: str = "",
        parts: list[str] | None = None,
        job: str | None = None,
        knowledge_base: str | None = None,
        agent: str = "",
        close: bool = False,
    ) -> dict:
        if close:
            return job_spaces.close(tools.services, job or "", knowledge_base=knowledge_base)
        return job_spaces.open_space(
            tools.services,
            job_spaces.OpenRequest(
                task=task,
                parts=tuple(parts or ()),
                job=job,
                agent=agent,
                knowledge_base=knowledge_base,
            ),
        )

    @mcp.tool(description=WORK_TOOLS["claim_work"])
    @anticipated
    def claim_work(
        job: str,
        agent: str = "",
        part: int | None = None,
        epoch: int | None = None,
        done: bool = False,
        result: str = "",
        knowledge_base: str | None = None,
    ) -> dict:
        return job_spaces.claim(
            tools.services,
            job_spaces.ClaimRequest(job, agent, part, epoch, done, result, knowledge_base),
        )

    @mcp.tool(description=WORK_TOOLS["list_changes"])
    @anticipated
    def list_changes(
        cursor: str | None = None,
        kinds: list[str] | None = None,
        knowledge_base: str | None = None,
        limit: int = changes.LIMIT,
    ) -> dict:
        return changes.list_changes(
            tools.services, cursor=cursor, kinds=kinds, knowledge_base=knowledge_base, limit=limit
        )

    @mcp.tool(description=WORK_TOOLS["who_relies_on"])
    @anticipated
    def who_relies_on(
        document: str, source_name: str | None = None, knowledge_base: str | None = None
    ) -> dict:
        return reliance.who_relies_on(
            tools.services, document, source_name=source_name, knowledge_base=knowledge_base
        )

    @mcp.tool(description=WORK_TOOLS["list_findings"])
    @anticipated
    def list_findings(
        state: str | None = "proposed", knowledge_base: str | None = None, limit: int = 50
    ) -> dict:
        return _findings.list_findings(
            tools.services, state=state, knowledge_base=knowledge_base, limit=limit
        )

    @mcp.tool(description=WORK_TOOLS["review_finding"])
    @anticipated
    def review_finding(
        finding: str,
        version: int,
        reason: str,
        action: str = "reject",
        knowledge_base: str | None = None,
    ) -> dict:
        return _findings.review(
            tools.services,
            finding,
            action,
            version,
            reason=reason,
            knowledge_base=knowledge_base,
            by_agent=True,
        )

    @mcp.tool(description=WORK_TOOLS["list_prepared"])
    @anticipated
    def list_prepared() -> dict:
        found = prepared.overview(tools.services)
        return {**found, "limits": agent_settings.describe(tools.services)}

    @mcp.tool(description=WORK_TOOLS["talk_to_agent"])
    @anticipated
    def talk_to_agent(
        text: str = "",
        history: list[dict[str, Any]] | None = None,
        tz: str = "UTC",
        knowledge_base: str | None = None,
        scope: str | None = None,
        session: str | None = None,
        settings: dict[str, Any] | None = None,
        page: str | None = None,
    ) -> dict:
        from pheasant.services import agent_talk

        said = agent_talk.Say(
            text,
            tz,
            tuple(history or ()),
            channel="mcp",
            by_agent=True,
            knowledge_base=knowledge_base,
            scope=scope,
            conversation=session,
            settings=settings,
            page=page,
        )
        return agent_talk.reply(tools.services, said)

    @mcp.tool(description=WORK_TOOLS["pause_agent"])
    @anticipated
    def pause_agent() -> dict:
        return agent_settings.pause_person(tools.services, acting.person(None), True)

    @mcp.tool(description=WORK_TOOLS["create_schedule"])
    @anticipated
    def create_schedule(
        ask: str,
        agent: str,
        tz: str = "UTC",
        sources: list[str] | None = None,
        confirm: str | None = None,
        steps: list[dict] | None = None,
        workspace: bool = False,
    ) -> dict:
        return schedules.create(
            tools.services,
            schedules.Ask(
                ask,
                tz=tz,
                sources=tuple(sources or ()),
                confirm=confirm,
                agent=agent or "an agent",
                steps=None if steps is None else tuple(steps),
                workspace=workspace,
            ),
        )

    @mcp.tool(description=WORK_TOOLS["list_schedules"])
    @anticipated
    def list_schedules(workspace: bool = False) -> dict:
        return schedules.listing(tools.services, workspace=workspace)

    @mcp.tool(description=WORK_TOOLS["update_schedule"])
    @anticipated
    def update_schedule(schedule: str, version: int) -> dict:
        return schedules.update(tools.services, schedule, version, action="pause")

    @mcp.tool(description=WORK_TOOLS["run_schedule"])
    @anticipated
    def run_schedule(schedule: str) -> dict:
        return schedules.run_now(tools.services, schedule)

    @mcp.tool(description=WORK_TOOLS["get_schedule_results"])
    @anticipated
    def get_schedule_results(schedule: str, limit: int = 5) -> dict:
        return schedules.results(tools.services, schedule, limit=limit, opened=False)

    @mcp.tool(description=WORK_TOOLS["read_aloud"])
    @anticipated
    def read_aloud(
        text: str = "", kind: str = "text", id: str = "", voice: str | None = None
    ) -> dict:
        from pheasant.services import speech
        from pheasant.services.identity import IdentityService

        base = IdentityService(tools.services.config, tools.services.state).public_url()
        return speech.link(tools.services, speech.Ask(kind, id, text, voice), base)

    @mcp.tool(description=WORK_TOOLS["list_voices"])
    @anticipated
    def list_voices() -> dict:
        from pheasant.services import speech

        return speech.voices(tools.services)
