from __future__ import annotations

import base64
import json
from functools import cache
from pathlib import Path
from typing import Any

from pheasant.mcp_server.descriptions import RESOURCES, TOOLS
from pheasant.mcp_server.draft_tools import DraftTools

ARTIFACT_APP_URI = "ui://pheasant/artifact-view.html"
ARTIFACT_APP_MIME = "text/html;profile=mcp-app"
ARTIFACT_APP_PATH = Path(__file__).parent / "apps" / "artifact_view.html"


@cache
def artifact_app_html() -> str:
    return ARTIFACT_APP_PATH.read_text(encoding="utf-8")


class ArtifactTools(DraftTools):
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def list_memory_candidates(
        self,
        knowledge_base: str,
        status: str = "pending",
        rule_id: str | None = None,
        principal: str | None = None,
        max_results: int = 50,
    ) -> dict:
        from pheasant.services import proposals

        self._require_knowledge_base(knowledge_base)
        return proposals.list_proposals(
            self.services,
            status=status,
            rule_id=rule_id,
            principal=principal,
            limit=min(int(max_results), 200),
            knowledge_base=knowledge_base,
        )

    def promote_memory_candidate(
        self, knowledge_base: str, candidate_id: str, principal: str | None = None
    ) -> dict:
        return self._decide("accept", knowledge_base, candidate_id, principal)

    def reject_memory_candidate(
        self, knowledge_base: str, candidate_id: str, principal: str | None = None
    ) -> dict:
        return self._decide("reject", knowledge_base, candidate_id, principal)

    def _decide(
        self, action: str, knowledge_base: str, candidate_id: str, principal: str | None
    ) -> dict:
        from pheasant.services import proposals

        self._require_knowledge_base(knowledge_base)
        decide = proposals.accept if action == "accept" else proposals.reject
        return decide(
            self.services,
            candidate_id,
            principal=principal,
            channel="mcp",
            knowledge_base=knowledge_base,
        )

    def list_artifacts(
        self,
        knowledge_base: str,
        limit: int = 50,
        owner: str | None = None,
        principal: str | None = None,
        conversation_id: str | None = None,
        kind: str | None = None,
        archived: bool = False,
        q: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifacts

        return artifacts.list_artifacts(
            self.services,
            principal,
            limit=limit,
            owner_name=owner,
            conversation_id=conversation_id,
            kind=kind,
            archived=archived,
            q=q,
        )

    def get_artifact(
        self,
        knowledge_base: str,
        artifact_id: str,
        principal: str | None = None,
        recheck: bool = False,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifacts

        return artifacts.get(self.services, artifact_id, principal, recheck=recheck)

    def save_artifact(
        self,
        knowledge_base: str,
        title: str | None = None,
        markdown: str | None = None,
        files: list[dict] | None = None,
        summary: str | None = None,
        kind: str | None = None,
        principal: str | None = None,
        conversation_id: str | None = None,
        turns: list[dict] | None = None,
        visual: dict | None = None,
        citations: list[dict] | None = None,
        published: bool = True,
        replaces: str | None = None,
        scope: str = "org",
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifacts

        return artifacts.save(
            self.services,
            artifacts.SaveRequest(
                title=title,
                kind=kind,
                markdown=markdown,
                files=files,
                summary=summary,
                principal=principal,
                conversation_id=conversation_id,
                channel="mcp",
                turns=turns,
                visual=visual,
                citations=citations,
                published=published,
                replaces=replaces,
                scope=scope,
            ),
        )

    def view_artifact(
        self,
        knowledge_base: str,
        artifact_id: str,
        file: str | None = None,
        mode: str = "code",
        theme: str | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifacts

        rendered = artifacts.view(
            self.services, artifact_id, principal, file=file, mode=mode, theme=theme
        )
        return {"html": rendered.content, "filename": rendered.filename}

    def export_artifact(
        self,
        knowledge_base: str,
        artifact_id: str,
        format: str = "markdown",  # noqa: A002 - the public parameter's name
        file: str | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifacts

        rendered = artifacts.export(self.services, artifact_id, principal, format=format, file=file)
        content = rendered.content
        if isinstance(content, bytes):
            return {
                "filename": rendered.filename,
                "media_type": rendered.media_type,
                "base64": base64.b64encode(content).decode("ascii"),
            }
        return {
            "filename": rendered.filename,
            "media_type": rendered.media_type,
            "content": content,
        }

    def delete_artifact(
        self, knowledge_base: str, artifact_id: str, principal: str | None = None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifacts, asking_first

        asked = asking_first.saved(self.services, knowledge_base, [artifact_id])
        return asked or artifacts.delete(self.services, artifact_id, principal)

    def artifacts_lifecycle(
        self, knowledge_base: str, action: str, *, dry_run: bool = False, **selection: Any
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifact_lifecycle as lifecycle

        principal = selection.pop("principal", None)
        chosen = lifecycle.Selection(**selection)
        if action == "delete":
            from pheasant.services import asking_first

            if not dry_run and asking_first.needed(self.services, "mcp"):
                ids = [str(one["id"]) for one in lifecycle.select(self.services, chosen)]
                return asking_first.saved(self.services, knowledge_base, ids) or {}
            return lifecycle.delete_many(
                self.services, chosen, principal=principal, dry_run=dry_run
            )
        operation = lifecycle.archive if action == "archive" else lifecycle.restore
        return operation(self.services, chosen, principal=principal)

    def artifact_settings(
        self, knowledge_base: str, changes: dict | None = None, principal: str | None = None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import artifact_settings
        from pheasant.services.artifacts import owner

        if not changes:
            return artifact_settings.describe(self.services, knowledge_base)
        return artifact_settings.update(self.services, changes, owner(principal), knowledge_base)


def register_artifact_tools(
    mcp: Any, tools: Any, anticipated: Any, anticipated_resource: Any
) -> None:
    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/artifact-records",
        description=RESOURCES["artifact_records_resource"],
    )
    @anticipated_resource
    def artifact_records_resource(kb_id: str) -> str:
        from pheasant.services.artifact_records import list_records

        tools._require_knowledge_base(kb_id)
        return json.dumps(list_records(tools.services), default=str)

    @mcp.tool(description=TOOLS["save_retrieval_baseline"])
    @anticipated
    def save_retrieval_baseline(knowledge_base: str, name: str) -> dict:
        from pheasant.services.retrieval_configurations import save_base

        tools._require_knowledge_base(knowledge_base)
        return save_base(tools.services, name)

    @mcp.tool(description=TOOLS["delete_evaluation_run"])
    @anticipated
    def delete_evaluation_run(knowledge_base: str, run_id: str) -> dict:
        from pheasant.services.job_history import delete_evaluation

        tools._require_knowledge_base(knowledge_base)
        return delete_evaluation(tools.services, run_id)

    @mcp.tool(description=TOOLS["delete_tuning_experiment"])
    @anticipated
    def delete_tuning_experiment(knowledge_base: str, experiment_id: str) -> dict:
        from pheasant.services.job_history import delete_tuning

        tools._require_knowledge_base(knowledge_base)
        return delete_tuning(tools.services, experiment_id)

    @mcp.tool(description=TOOLS["record_artifact"])
    @anticipated
    def record_artifact(
        knowledge_base: str,
        text: str,
        scope: str = "user",
        subject: str | None = None,
        supersedes: str | None = None,
        tags: list[str] | None = None,
        sync: bool = True,
        kind: str = "fact",
        principal: str | None = None,
        valid_until: str | None = None,
        evidence: list[dict[str, Any]] | None = None,
        reason: str = "",
    ) -> dict:
        from pheasant.services.artifact_records import WriteRequest, submit

        tools._require_knowledge_base(knowledge_base)
        return submit(
            tools.services,
            WriteRequest(
                text,
                scope,
                subject,
                supersedes,
                tags or (),
                sync,
                kind,
                principal,
                valid_until,
                channel="mcp",
                evidence=evidence or (),
                reason=reason,
                knowledge_base=knowledge_base,
            ),
        )

    @mcp.tool(description=TOOLS["list_artifact_records"])
    @anticipated
    def list_artifact_records(
        knowledge_base: str,
        scope: str | None = None,
        current_only: bool = True,
        principal: str | None = None,
    ) -> dict:
        from pheasant.services import kb_scope
        from pheasant.services.artifact_records import list_records

        tools._require_knowledge_base(knowledge_base)
        with kb_scope.bound(knowledge_base):
            return list_records(tools.services, principal, scope=scope, current_only=current_only)

    @mcp.tool(description=TOOLS["list_artifact_candidates"])
    @anticipated
    def list_artifact_candidates(
        knowledge_base: str,
        status: str = "pending",
        rule_id: str | None = None,
        principal: str | None = None,
        max_results: int = 50,
    ) -> dict:
        return tools.list_memory_candidates(knowledge_base, status, rule_id, principal, max_results)

    @mcp.tool(description=TOOLS["promote_artifact_candidate"])
    @anticipated
    def promote_artifact_candidate(
        knowledge_base: str, candidate_id: str, principal: str | None = None
    ) -> dict:
        return tools.promote_memory_candidate(knowledge_base, candidate_id, principal)

    @mcp.tool(description=TOOLS["reject_artifact_candidate"])
    @anticipated
    def reject_artifact_candidate(
        knowledge_base: str, candidate_id: str, principal: str | None = None
    ) -> dict:
        return tools.reject_memory_candidate(knowledge_base, candidate_id, principal)

    @mcp.tool(description=TOOLS["consolidate_artifacts"])
    @anticipated
    def consolidate_artifacts(knowledge_base: str) -> dict:
        return tools.memory_consolidate(knowledge_base)

    @mcp.tool(description=TOOLS["synthesize_artifacts"])
    @anticipated
    def synthesize_artifacts(knowledge_base: str) -> dict:
        return tools.memory_synthesize(knowledge_base)

    @mcp.resource(
        ARTIFACT_APP_URI,
        name="pheasant-artifact-view",
        description="Shows a kept pheasant artifact: its files, rendered or as source.",
        mime_type=ARTIFACT_APP_MIME,
        meta={"ui": {"prefersBorder": True, "csp": {"connectDomains": [], "resourceDomains": []}}},
    )
    @anticipated_resource
    def artifact_view() -> str:
        return artifact_app_html()

    @mcp.tool(description=TOOLS["list_artifacts"])
    @anticipated
    def list_artifacts(
        knowledge_base: str,
        limit: int = 50,
        owner: str | None = None,
        principal: str | None = None,
        conversation_id: str | None = None,
        kind: str | None = None,
        archived: bool = False,
        q: str | None = None,
    ) -> dict:
        return tools.list_artifacts(
            knowledge_base,
            limit=limit,
            owner=owner,
            principal=principal,
            conversation_id=conversation_id,
            kind=kind,
            archived=archived,
            q=q,
        )

    @mcp.tool(
        meta={"ui": {"resourceUri": ARTIFACT_APP_URI}, "ui/resourceUri": ARTIFACT_APP_URI},
        description=TOOLS["get_artifact"],
    )
    @anticipated
    def get_artifact(
        knowledge_base: str,
        artifact_id: str,
        principal: str | None = None,
        recheck: bool = False,
    ) -> dict:
        return tools.get_artifact(knowledge_base, artifact_id, principal=principal, recheck=recheck)

    @mcp.tool(description=TOOLS["save_artifact"])
    @anticipated
    def save_artifact(
        knowledge_base: str,
        title: str | None = None,
        markdown: str | None = None,
        files: list[dict] | None = None,
        summary: str | None = None,
        kind: str | None = None,
        principal: str | None = None,
        session: str | None = None,
        turns: list[dict] | None = None,
        visual: dict | None = None,
        citations: list[dict] | None = None,
        published: bool = True,
        replaces: str | None = None,
        scope: str = "org",
    ) -> dict:
        return tools.save_artifact(
            knowledge_base,
            title=title,
            markdown=markdown,
            files=files,
            summary=summary,
            kind=kind,
            principal=principal,
            conversation_id=session,
            turns=turns,
            visual=visual,
            citations=citations,
            published=published,
            replaces=replaces,
            scope=scope,
        )

    @mcp.tool(description=TOOLS["view_artifact"])
    @anticipated
    def view_artifact(
        knowledge_base: str,
        artifact_id: str,
        file: str | None = None,
        mode: str = "code",
        theme: str | None = None,
        principal: str | None = None,
    ) -> dict:
        return tools.view_artifact(
            knowledge_base, artifact_id, file=file, mode=mode, theme=theme, principal=principal
        )

    @mcp.tool(description=TOOLS["export_artifact"])
    @anticipated
    def export_artifact(
        knowledge_base: str,
        artifact_id: str,
        format: str = "markdown",  # noqa: A002 - the public parameter's name
        file: str | None = None,
        principal: str | None = None,
    ) -> dict:
        return tools.export_artifact(
            knowledge_base, artifact_id, format=format, file=file, principal=principal
        )

    @mcp.tool(description=TOOLS["delete_artifact"])
    @anticipated
    def delete_artifact(
        knowledge_base: str, artifact_id: str, principal: str | None = None
    ) -> dict:
        return tools.delete_artifact(knowledge_base, artifact_id, principal=principal)

    @mcp.tool(description=TOOLS["delete_artifacts"])
    @anticipated
    def delete_artifacts(
        knowledge_base: str,
        ids: list[str] | None = None,
        owner: str | None = None,
        session: str | None = None,
        kind: str | None = None,
        before: str | None = None,
        dry_run: bool = True,
        principal: str | None = None,
        seen: dict[str, str] | None = None,
    ) -> dict:
        return tools.artifacts_lifecycle(
            knowledge_base,
            "delete",
            dry_run=dry_run,
            seen=seen,
            ids=ids,
            owner=owner,
            conversation_id=session,
            kind=kind,
            before=before,
            principal=principal,
        )

    @mcp.tool(description=TOOLS["archive_artifacts"])
    @anticipated
    def archive_artifacts(
        knowledge_base: str,
        ids: list[str] | None = None,
        owner: str | None = None,
        session: str | None = None,
        kind: str | None = None,
        before: str | None = None,
        restore: bool = False,
        principal: str | None = None,
    ) -> dict:
        return tools.artifacts_lifecycle(
            knowledge_base,
            "restore" if restore else "archive",
            ids=ids,
            owner=owner,
            conversation_id=session,
            kind=kind,
            before=before,
            principal=principal,
        )

    @mcp.tool(description=TOOLS["get_artifact_settings"])
    @anticipated
    def get_artifact_settings(knowledge_base: str) -> dict:
        return tools.artifact_settings(knowledge_base)

    @mcp.tool(description=TOOLS["configure_artifacts"])
    @anticipated
    def configure_artifacts(
        knowledge_base: str, changes: dict, principal: str | None = None
    ) -> dict:
        return tools.artifact_settings(knowledge_base, changes, principal=principal)
