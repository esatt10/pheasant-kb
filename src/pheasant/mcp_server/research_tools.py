from __future__ import annotations

import threading
from typing import Any

from pheasant.mcp_server.descriptions import TOOLS
from pheasant.security.authorization import background_target
from pheasant.telemetry.job_rows import job_target


def research_payload(result: dict) -> dict:
    return {
        "answer": result.get("answer") or "",
        "answer_mode": result.get("answer_mode"),
        "citations": [
            {
                "index": citation.get("index"),
                "source": citation.get("source_id") or citation.get("source"),
                "path": citation.get("relative_path")
                or citation.get("path")
                or citation.get("title"),
                "section": citation.get("heading_path") or citation.get("section"),
                **{k: citation[k] for k in ("chunk_id", "node_id") if k in citation},
            }
            for citation in result.get("citations") or []
        ],
        "steps": [
            {"name": step.get("name"), "detail": step.get("detail")}
            for step in result.get("steps") or []
            if isinstance(step, dict)
        ],
        "research": result.get("research"),
        "route": result.get("route"),
        "models": result.get("models"),
        "error": result.get("error"),
    }


class ResearchTools:
    jobs: Any

    def research_knowledge_base(
        self,
        knowledge_base: str,
        question: str,
        source_names: list[str] | None = None,
        source_name: str | None = None,
        history: list[dict] | None = None,
        wait: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        options: dict | None = None,
        session: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)  # type: ignore[attr-defined]
        from pheasant.services.errors import InvalidRequest

        if not str(question or "").strip():
            raise InvalidRequest("research_knowledge_base needs a question.")

        def research(on_step: Any = None) -> dict:
            return research_payload(
                self.ask_knowledge_base(  # type: ignore[attr-defined]
                    knowledge_base,
                    question,
                    depth="long",
                    source_names=source_names,
                    source_name=source_name,
                    history=list(history or []),
                    principal=principal,
                    principal_groups=principal_groups,
                    options=options,
                    conversation_id=session,
                    on_step=on_step,
                )
            )

        if wait:
            return research()
        from pheasant.services import assistant as assistant_service

        permit = assistant_service.acquire(
            self.services,  # type: ignore[attr-defined]
            assistant_service.AnswerRequest(question=question, depth="long"),
        )
        permit.release()
        job = self.jobs.create("research", f"Researching: {question.strip()[:60]}", ["research"])

        def step(done: Any) -> None:
            self.jobs.progress(
                job.id,
                phase=str(getattr(done, "name", "") or "researching"),
                detail=str(getattr(done, "detail", "") or "")[:200],
            )

        def run() -> None:
            self.jobs.progress(job.id, phase="researching", detail="planning, searching, reading")
            try:
                payload = research(step)
            except Exception as exc:
                self.jobs.finish(job.id, "failed", error=str(exc))
                return
            answered = bool(str(payload.get("answer") or "").strip())
            self.jobs.finish(
                job.id,
                "succeeded" if answered else "failed",
                error=None if answered else (payload.get("error") or "no answer was written"),
                result=payload,
            )

        target = job_target(
            run,
            "research_knowledge_base:job",
            jobs=self.jobs,
            job_id=job.id,
            query_text=question,
        )
        threading.Thread(
            target=background_target(target), name=f"pheasant-mcp-research-{job.id}", daemon=True
        ).start()
        return {
            **job.as_dict(),
            "job_id": job.id,
            "poll": "call wait_for_job(job_id) or get_job(job_id) until status is succeeded "
            "or failed; the answer is in result. Deep research takes a few minutes.",
        }


def register_research_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["research_knowledge_base"])
    @anticipated
    def research_knowledge_base(
        knowledge_base: str,
        question: str,
        source_names: list[str] | None = None,
        source_name: str | None = None,
        history: list[dict] | None = None,
        wait: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        options: dict | None = None,
        session: str | None = None,
    ) -> dict:
        return tools.research_knowledge_base(
            knowledge_base,
            question,
            source_names=source_names,
            source_name=source_name,
            history=history,
            wait=wait,
            principal=principal,
            principal_groups=principal_groups,
            options=options,
            session=session,
        )
