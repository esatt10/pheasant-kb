from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query
from pydantic import BaseModel, Field

from pheasant.services import archive, asking_first


class ArchiveDocumentsRequest(BaseModel):
    documents: list[str] = Field(default_factory=list)
    folders: list[str] = Field(default_factory=list)
    source_name: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


def register_archive_routes(app: FastAPI, *, services: Any) -> None:
    @app.post(
        "/documents/archive",
        description=(
            "Remove documents from the index and hold them out of every sync.\n"
            "\n"
            "A folder or connector document is archived and can be reinstated; an\n"
            "upload's bytes are deleted. On an api replica the removal is queued\n"
            "for the indexer (``status: queued``)."
        ),
    )
    def archive_documents(req: ArchiveDocumentsRequest) -> dict:
        request = _request(req, "http")
        asked = asking_first.documents(services, request, "api")
        return asked or archive.archive_documents(services, request)

    @app.post(
        "/documents/reinstate",
        description="Let archived documents back in; their sources sync to read them again.",
    )
    def reinstate_documents(req: ArchiveDocumentsRequest) -> dict:
        return archive.reinstate_documents(services, _request(req, "http"))

    @app.get(
        "/documents/archived",
        description="The documents held out of the index, by source then path, paged.",
    )
    def archived_documents(  # noqa: PLR0913 - one parameter per filter
        source_name: str | None = None,
        path_prefix: str | None = None,
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        return archive.archived_documents(
            services,
            archive.ArchivedRequest(
                source_name=source_name,
                path_prefix=path_prefix,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )


def _request(req: ArchiveDocumentsRequest, actor: str) -> archive.ArchiveRequest:
    return archive.ArchiveRequest(
        documents=list(req.documents),
        folders=list(req.folders),
        source_name=req.source_name,
        principal=req.principal,
        principal_groups=req.principal_groups,
        actor=req.principal or actor,
    )
