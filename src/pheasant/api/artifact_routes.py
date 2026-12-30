from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from pheasant.services import artifact_lifecycle, artifact_render, artifact_settings
from pheasant.services import artifacts as artifact_service


class SaveArtifactBody(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Keep an answer the stream kept (``answer_id``), given content, or a thread."
            )
        }
    )

    title: str | None = None
    kind: str | None = None
    answer_id: str | None = None
    markdown: str | None = None
    files: list[dict[str, Any]] | None = None
    summary: str | None = None
    principal: str | None = None
    conversation_id: str | None = None
    turns: list[dict[str, Any]] | None = None
    visual: dict[str, Any] | None = None
    citations: list[dict[str, Any]] | None = None
    published: bool = True
    replaces: str | None = None
    scope: str = "org"


class SelectionBody(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Artifacts by ids, or by a filter; ``dry_run`` says what a delete would take."
            )
        }
    )

    ids: list[str] | None = None
    owner: str | None = None
    conversation_id: str | None = None
    kind: str | None = None
    before: str | None = None
    seen: dict[str, str] | None = None
    dry_run: bool = False
    principal: str | None = None

    def selection(self) -> artifact_lifecycle.Selection:
        return artifact_lifecycle.Selection(
            ids=self.ids,
            owner=self.owner,
            conversation_id=self.conversation_id,
            kind=self.kind,
            before=self.before,
            seen=self.seen,
        )


def channel(request: Request) -> str:
    from pheasant.api.app import observed
    from pheasant.telemetry.surface import resolve_http

    event = observed(request)
    if event is not None:
        return str(event.modality)
    identity = getattr(request.state, "identity", None)
    surface, _ = resolve_http(request.url.path, request.headers, getattr(identity, "method", None))
    return surface.value


def _send(rendered: artifact_service.Rendered, *, attachment: bool) -> Response:
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
    if rendered.media_type.startswith("text/html"):
        headers["Content-Security-Policy"] = artifact_render.VIEW_HEADER_POLICY
    if attachment:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in rendered.filename)
        headers["Content-Disposition"] = f'attachment; filename="{safe}"'
    return Response(content=rendered.content, media_type=rendered.media_type, headers=headers)


def register_artifact_routes(app: FastAPI, *, services: Any) -> None:
    from pheasant.api.action_set_routes import register_action_set_routes
    from pheasant.api.admin_routes import register_admin_routes
    from pheasant.api.agent_session_routes import register_agent_session_routes
    from pheasant.api.agent_work_routes import register_agent_work_routes
    from pheasant.api.approval_routes import register_approval_routes
    from pheasant.api.artifact_record_routes import register_record_routes
    from pheasant.api.learning_routes import register_learning_routes
    from pheasant.api.media_routes import register_media_routes
    from pheasant.api.schedule_routes import register_schedule_routes
    from pheasant.api.speech_routes import register_speech_routes
    from pheasant.api.step_list_routes import register_step_list_routes
    from pheasant.api.wiki_routes import register_wiki_routes
    from pheasant.api.work_routes import register_work_routes

    register_record_routes(app, services)
    register_work_routes(app, services)
    register_agent_work_routes(app, services)
    register_agent_session_routes(app, services)
    register_approval_routes(app, services)
    register_step_list_routes(app, services)
    register_action_set_routes(app, services)
    register_admin_routes(app, services)
    register_media_routes(app, services)
    register_wiki_routes(app, services)
    register_learning_routes(app, services=services)
    register_schedule_routes(app, services)
    register_speech_routes(app, services)

    @app.get(
        "/artifacts",
        description=(
            "Transport adapter. The operation is `services.artifacts.list_artifacts`. "
            "q matches title, kind, channel, owner, file paths and summary, "
            "case-insensitively; * is any run, ? one character, and a q with no "
            "wildcard is a substring match."
        ),
    )
    def list_artifacts(
        limit: int = 50,
        owner: str | None = None,
        conversation_id: str | None = None,
        kind: str | None = None,
        archived: bool = False,
        principal: str | None = None,
        q: str | None = None,
    ) -> dict:
        return artifact_service.list_artifacts(
            services,
            principal,
            limit=limit,
            owner_name=owner,
            conversation_id=conversation_id,
            kind=kind,
            archived=archived,
            q=q,
        )

    @app.post(
        "/artifacts", description="Transport adapter. The operation is `services.artifacts.save`."
    )
    def save_artifact(body: SaveArtifactBody, request: Request) -> dict:
        return artifact_service.save(
            services,
            artifact_service.SaveRequest(
                title=body.title,
                kind=body.kind,
                answer_id=body.answer_id,
                markdown=body.markdown,
                files=body.files,
                summary=body.summary,
                principal=body.principal,
                conversation_id=body.conversation_id,
                channel=channel(request),
                turns=body.turns,
                visual=body.visual,
                citations=body.citations,
                published=body.published,
                replaces=body.replaces,
                scope=body.scope,
            ),
        )

    @app.get(
        "/artifacts/settings",
        description="Transport adapter. The operation is `services.artifact_settings.describe`.",
    )
    def get_artifact_settings(knowledge_base: str | None = None) -> dict:
        return artifact_settings.describe(services, knowledge_base)

    @app.put(
        "/artifacts/settings",
        description="Transport adapter. The operation is `services.artifact_settings.update`.",
    )
    def configure_artifacts(
        body: dict[str, Any], principal: str | None = None, knowledge_base: str | None = None
    ) -> dict:
        return artifact_settings.update(
            services, body, artifact_service.owner(principal), knowledge_base
        )

    @app.post(
        "/artifacts/delete",
        description="Bulk delete (`services.artifact_lifecycle.delete_many`); ``dry_run`` first, "
        "then send its ``versions`` back as ``seen``: only those, unchanged, are deleted.",
    )
    def delete_artifacts(body: SelectionBody) -> dict:
        from pheasant.services import asking_first

        if not body.dry_run and asking_first.needed(services, "api"):
            chosen = artifact_lifecycle.select(services, body.selection())
            ids = [str(one["id"]) for one in chosen]
            return asking_first.saved(services, services.knowledge_base(), ids, "api") or {}
        return artifact_lifecycle.delete_many(
            services, body.selection(), principal=body.principal, dry_run=body.dry_run
        )

    @app.post(
        "/artifacts/archive",
        description="Transport adapter. The operation is `services.artifact_lifecycle.archive`.",
    )
    def archive_artifacts(body: SelectionBody) -> dict:
        return artifact_lifecycle.archive(services, body.selection(), principal=body.principal)

    @app.post(
        "/artifacts/restore",
        description="Transport adapter. The operation is `services.artifact_lifecycle.restore`.",
    )
    def restore_artifacts(body: SelectionBody) -> dict:
        return artifact_lifecycle.restore(services, body.selection(), principal=body.principal)

    @app.get(
        "/artifacts/{artifact_id}",
        description="Transport adapter. The operation is `services.artifacts.get`.",
    )
    def get_artifact(artifact_id: str, principal: str | None = None, recheck: bool = False) -> dict:
        return artifact_service.get(services, artifact_id, principal, recheck=recheck)

    @app.delete(
        "/artifacts/{artifact_id}",
        description="Transport adapter. The operation is `services.artifacts.delete`.",
    )
    def delete_artifact(artifact_id: str, principal: str | None = None) -> dict:
        from pheasant.services import asking_first

        asked = asking_first.saved(services, services.knowledge_base(), [artifact_id], "api")
        return asked or artifact_service.delete(services, artifact_id, principal)

    @app.get(
        "/artifacts/{artifact_id}/view",
        description=(
            "The artifact, or one file, as a pheasant-styled page (`services.artifacts.view`)."
        ),
    )
    def view_artifact(
        artifact_id: str,
        file: str | None = None,
        mode: str = "code",
        theme: str | None = None,
        principal: str | None = None,
    ) -> Response:
        rendered = artifact_service.view(
            services, artifact_id, principal, file=file, mode=mode, theme=theme
        )
        return _send(rendered, attachment=False)

    @app.get(
        "/artifacts/{artifact_id}/export",
        description=(
            "A file to save: ``html``, ``markdown`` or ``zip``, or one ``file`` as written."
        ),
    )
    def export_artifact(
        artifact_id: str,
        format: str = "html",  # noqa: A002 - the public parameter's name
        file: str | None = None,
        principal: str | None = None,
    ) -> Response:
        rendered = artifact_service.export(
            services, artifact_id, principal, format=format, file=file
        )
        return _send(rendered, attachment=True)
