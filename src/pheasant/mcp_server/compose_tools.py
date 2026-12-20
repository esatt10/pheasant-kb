from __future__ import annotations

import threading
from typing import Any

from pheasant.assistant.artifact_files import (  # noqa: F401
    artifact_payload,
    artifact_text,
    declared_types,
)
from pheasant.mcp_server.artifact_tools import ArtifactTools
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.security.authorization import background_target
from pheasant.telemetry.job_rows import job_child, observed_job


class ComposeTools(ArtifactTools):
    jobs: Any

    def compose_artifact(
        self,
        knowledge_base: str,
        request: str,
        source_names: list[str] | None = None,
        source_name: str | None = None,
        history: list[dict] | None = None,
        wait: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        options: dict | None = None,
        previous_job: str | None = None,
        save: bool | None = None,
        session: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services.errors import InvalidRequest

        if not str(request or "").strip():
            raise InvalidRequest("compose_artifact needs a request: what to build, and from what.")
        settings = dict(options or {})
        previous: dict = {}
        if previous_job:
            earlier = self.jobs.get(previous_job)
            previous = (earlier or {}).get("result") or {}
            if (earlier or {}).get("kind") != "compose" or not previous.get("files"):
                raise InvalidRequest(
                    f"previous_job {previous_job} is not a finished composition this region "
                    "holds; send its files in history instead."
                )
            settings["compose_draft"] = artifact_text(previous)
        turns = list(history or [])
        if not previous_job and turns and "```" in str(turns[-1].get("answer") or ""):
            settings["compose_draft"] = str(turns.pop()["answer"])

        def compose(on_step: Any = None) -> dict:
            payload = artifact_payload(
                self.ask_knowledge_base(
                    knowledge_base,
                    request,
                    intent="compose",
                    source_names=source_names,
                    source_name=source_name,
                    history=turns,
                    principal=principal,
                    principal_groups=principal_groups,
                    options=settings or None,
                    save=save,
                    conversation_id=session,
                    on_step=on_step,
                )
            )
            if previous and payload.get("files"):
                payload["dropped_from_previous"] = sorted(
                    declared_types(previous) - declared_types(payload)
                )
            return payload

        if wait:
            return compose()
        job = self.jobs.create("compose", f"Composing: {request.strip()[:60]}", ["compose"])

        def step(done: Any) -> None:
            self.jobs.progress(
                job.id,
                phase=str(getattr(done, "name", "") or "composing"),
                detail=str(getattr(done, "detail", "") or "")[:200],
            )

        def run() -> None:
            self.jobs.progress(job.id, phase="composing", detail="planning, retrieving, writing")
            try:
                payload = compose(step)
            except Exception as exc:
                self.jobs.finish(job.id, "failed", error=str(exc))
                return
            written = payload.get("answer_mode") == "llm" and payload.get("files")
            self.jobs.finish(
                job.id,
                "succeeded" if written else "failed",
                error=None if written else (payload.get("error") or "no artifact was written"),
                result=payload,
            )

        child = job_child(
            "compose_artifact:job",
            job_id=job.id,
            query_text=request,
            attributes={
                "previous_job": previous_job,
                "source_names": list(source_names or ([source_name] if source_name else [])),
            },
        )
        target = observed_job(run, child, jobs=self.jobs, job_id=job.id)
        threading.Thread(
            target=background_target(target), name=f"pheasant-mcp-compose-{job.id}", daemon=True
        ).start()
        return {
            **job.as_dict(),
            "job_id": job.id,
            "poll": "call get_job(job_id) until status is succeeded or failed; the artifact "
            "is in result. A composition takes several minutes.",
        }


def register_compose_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["compose_artifact"])
    @anticipated
    def compose_artifact(
        knowledge_base: str,
        request: str,
        source_names: list[str] | None = None,
        source_name: str | None = None,
        history: list[dict] | None = None,
        wait: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        options: dict | None = None,
        previous_job: str | None = None,
        save: bool | None = None,
        session: str | None = None,
    ) -> dict:
        return tools.compose_artifact(
            knowledge_base,
            request,
            source_names=source_names,
            source_name=source_name,
            history=history,
            wait=wait,
            principal=principal,
            principal_groups=principal_groups,
            options=options,
            previous_job=previous_job,
            save=save,
            session=session,
        )
