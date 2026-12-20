from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query
from pydantic import BaseModel, ConfigDict, Field

from pheasant.services import ingest_monitor, sync_ledger, sync_pipelines


class PipelineSettings(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "The settings to change; a field left out is left as it is."
        }
    )

    schedule: str | None = None
    paused: bool | None = None
    pipeline: bool | None = None
    interval_seconds: int | None = None
    max_refresh_seconds: int | None = None
    max_items_per_run: int | None = None
    min_request_interval_seconds: float | None = None
    min_interval_seconds: int | None = None
    yield_to_content: bool | None = None
    respect_robots: bool | None = None
    on_startup: bool | None = None
    on_file_change: str | bool | None = None
    on_git_commit: bool | None = None
    fetch: str | None = None
    sync_now: bool = False


class Recheck(BaseModel):
    paths: list[str] = Field(default_factory=list)
    when: str = "now"


def register_sync_pipeline_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/sync/pipelines",
        description="One row per source: schedule, last and next run, health, quality, pacing.",
    )
    def list_pipelines() -> dict:
        return sync_pipelines.pipelines(services)

    @app.put(
        "/sync/pipelines/defaults",
        description=(
            "The region's default cadence (``default_source_interval_seconds``; null: every "
            "beat).\n"
            "\n"
            "Transport adapter. The operation is `services.sync_pipelines.set_defaults`."
        ),
    )
    def set_pipeline_defaults(body: dict[str, Any], principal: str | None = None) -> dict:
        return sync_pipelines.set_defaults(
            services, body.get("default_source_interval_seconds"), principal
        )

    @app.get(
        "/sync/pipelines/{source_name}",
        description=(
            "One pipeline in depth: stages, recent runs, failures by cause, pages due next."
        ),
    )
    def describe_pipeline(source_name: str) -> dict:
        return sync_pipelines.pipeline(services, source_name)

    @app.patch(
        "/sync/pipelines/{source_name}",
        description="Change a pipeline's settings (only the fields sent).",
    )
    def configure_pipeline(source_name: str, req: PipelineSettings) -> dict:
        settings = req.model_dump(exclude_unset=True, exclude={"sync_now"})
        return sync_pipelines.configure(
            services,
            sync_pipelines.PipelineChange(source_name, settings=settings, sync=req.sync_now),
        )

    @app.delete(
        "/sync/pipelines/{source_name}/schedule",
        description="Manual runs only from now on; the pipeline stays.",
    )
    def delete_schedule(source_name: str) -> dict:
        return sync_pipelines.delete(services, source_name, "schedule")

    @app.delete(
        "/sync/pipelines/{source_name}",
        description="Nothing syncs the source; its indexed documents stay until it is removed.",
    )
    def delete_pipeline(source_name: str) -> dict:
        return sync_pipelines.delete(services, source_name, "pipeline")

    @app.post(
        "/sync/pipelines/{source_name}/restore",
        description="A deleted pipeline back, on its automatic schedule.",
    )
    def restore_pipeline(source_name: str) -> dict:
        return sync_pipelines.restore(services, source_name)

    @app.get(
        "/sync/pipelines/{source_name}/documents",
        description="The document ledger: last read, last changed, next check, quality.",
    )
    def pipeline_documents(  # noqa: PLR0913 - one argument per filter
        source_name: str,
        state: str = "all",
        path_contains: str | None = None,
        limit: int = 100,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        return sync_ledger.documents(
            services,
            sync_ledger.DocumentsRequest(
                source_name=source_name,
                state=state,
                path_contains=path_contains,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    @app.get(
        "/sync/pipelines/{source_name}/documents/detail",
        description="One document's schedule, quality and the runs that could not read it.",
    )
    def pipeline_document(
        source_name: str,
        path: str,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        return sync_ledger.document(services, source_name, path, None, principal, principal_groups)

    @app.post(
        "/sync/pipelines/{source_name}/documents/recheck",
        description="Make these pages due now and start a sync.",
    )
    def recheck_documents(source_name: str, req: Recheck) -> dict:
        return sync_ledger.recheck(services, source_name, req.paths, when=req.when)

    @app.get(
        "/ingest/monitor",
        description="Each source's lane, freshness, link lag and unreadable items with fixes.",
    )
    def ingest_monitor_view(knowledge_base: str | None = None) -> dict:
        return ingest_monitor.monitor(services, knowledge_base)
