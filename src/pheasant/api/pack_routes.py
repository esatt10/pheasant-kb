from __future__ import annotations

from typing import Annotated, Any

from fastapi import FastAPI, File, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from pheasant.packs import MEDIA_TYPE
from pheasant.services import pack_approvals, pack_attach, pack_open, packs, portability


class SharingBody(BaseModel):
    pack: str | None = None
    serve: str | None = None
    knowledge_base: str | None = None


class AttachBody(BaseModel):
    path: str | None = None
    urls: list[str] = Field(default_factory=list)
    connection: str | None = None


class ExportBody(BaseModel):
    recipients: list[str] = Field(default_factory=list)
    vectors: bool = True
    keep_access_lists: bool = False
    onward: bool = False
    licence: str | None = None
    publisher: str | None = None
    description: str | None = None
    preview: bool = False
    principal: str | None = None
    principal_groups: list[str] | None = None


class OpenBody(BaseModel):
    pack: str
    name: str | None = None
    mode: str = "copy"
    visibility: str | None = None
    again: bool = False
    workspace: str | None = None


class TrustBody(BaseModel):
    pack: str
    fingerprint: str


class DecisionBody(BaseModel):
    source: str
    audience: str
    agree: bool


def _request(kb_id: str, body: ExportBody) -> packs.ExportRequest:
    return packs.ExportRequest(knowledge_base=kb_id, **body.model_dump(exclude={"preview"}))


def register_pack_routes(app: FastAPI, *, services: Any) -> None:
    app.state.scheduler_upkeep = [
        *getattr(app.state, "scheduler_upkeep", []),
        lambda: pack_open.beat(services),
    ]

    @app.put(
        "/sources/{name}/sharing",
        description=(
            "Whether a source may travel in a pack or be served to another company (`auto`, "
            "`yes`, `no`). Its owner or an Admin decides. The operation is "
            "`services.portability.set_sharing`."
        ),
    )
    def set_source_sharing(name: str, body: SharingBody) -> dict:
        return portability.set_sharing(
            services,
            name,
            pack=body.pack,
            serve=body.serve,
            knowledge_base=body.knowledge_base,
        )

    @app.post(
        "/sources/{name}/attach",
        description=(
            "Point a source opened from a pack at its place here (`path`, `urls` or "
            "`connection`). Its first sync removes nothing without a yes. The operation is "
            "`services.pack_attach.attach`."
        ),
    )
    def attach_source(name: str, body: AttachBody) -> dict:
        return pack_attach.attach(
            services,
            pack_attach.AttachRequest(
                source=name, path=body.path, urls=tuple(body.urls), connection=body.connection
            ),
        )

    @app.post(
        "/sources/{name}/attach/confirm",
        description=(
            "Remove the documents an attached source no longer has "
            "(`services.pack_attach.confirm`)."
        ),
    )
    def confirm_attached_source(name: str) -> dict:
        return pack_attach.confirm(services, name)

    @app.get(
        "/knowledge-bases/packs/address",
        description=(
            "This region's pack address, which others encrypt to, and the fingerprint its own "
            "packs are signed with. The operation is `services.packs.address`."
        ),
    )
    def pack_address() -> dict:
        return packs.address(services)

    @app.post(
        "/knowledge-bases/packs/inspect",
        description=(
            "Read a pack without opening it: who signed it, what it holds, whether its vectors "
            "work here and what opening it costs. Send the file, or a digest as `pack`. The "
            "operation is `services.pack_open.inspect`."
        ),
    )
    def inspect_pack(
        file: Annotated[UploadFile | None, File()] = None, pack: str | None = None
    ) -> dict:
        if file is not None:
            return pack_open.receive(services, file.file, int(file.size or 0))
        return pack_open.inspect(services, pack)

    @app.post(
        "/knowledge-bases/packs/open",
        description=(
            "Open an inspected pack as a new knowledge base, as a job. The operation is "
            "`services.pack_open.open_pack`."
        ),
    )
    def open_pack(body: OpenBody) -> dict:
        return pack_open.open_pack(
            services, app.state.jobs, pack_open.OpenRequest(**body.model_dump())
        )

    @app.get(
        "/knowledge-bases/packs/signers",
        description="Whose signatures this workspace trusts (`services.pack_open.signers`).",
    )
    def pack_signers() -> dict:
        return pack_open.signers(services)

    @app.post(
        "/knowledge-bases/packs/signers",
        description=(
            "Trust the signer of an inspected pack. An Admin, signed in, repeats the fingerprint "
            "they checked with the publisher. The operation is `services.pack_open.trust_signer`."
        ),
    )
    def trust_pack_signer(body: TrustBody) -> dict:
        return pack_open.trust_signer(services, body.pack, body.fingerprint)

    @app.delete(
        "/knowledge-bases/packs/signers/{fingerprint}",
        description="Stop trusting a signer (`services.pack_open.forget_signer`).",
    )
    def forget_pack_signer(fingerprint: str) -> dict:
        return pack_open.forget_signer(services, fingerprint)

    @app.get(
        "/knowledge-bases/packs/requests",
        description=(
            "Requests to share a part you own, and the ones you made "
            "(`services.pack_approvals.listing`)."
        ),
    )
    def pack_requests() -> dict:
        return pack_approvals.listing(services)

    @app.post(
        "/knowledge-bases/packs/requests",
        description=(
            "Agree or decline to share a part with one audience. Its owner, signed in. The "
            "operation is `services.pack_approvals.decide`."
        ),
    )
    def decide_pack_request(body: DecisionBody) -> dict:
        return pack_approvals.decide(services, body.source, body.audience, body.agree)

    @app.get(
        "/knowledge-bases/{kb_id}/packs",
        description="The packs exported from a knowledge base (`services.packs.versions`).",
    )
    def list_packs(kb_id: str) -> dict:
        return packs.versions(services, kb_id)

    @app.post(
        "/knowledge-bases/{kb_id}/packs",
        description=(
            "Export a knowledge base as one signed file, as a job. With `preview`, only say what "
            "would leave and what would not. The operation is `services.packs.start_export`."
        ),
    )
    def export_pack(kb_id: str, body: ExportBody) -> dict:
        request = _request(kb_id, body)
        if body.preview:
            return packs.preview(services, request)
        return packs.start_export(services, app.state.jobs, request)

    @app.post(
        "/knowledge-bases/{kb_id}/packs/requests",
        description=(
            "Ask the owner of each part that would be left out to share it with this audience "
            "(`services.packs.ask_owners`)."
        ),
    )
    def ask_pack_owners(kb_id: str, body: ExportBody) -> dict:
        return packs.ask_owners(services, _request(kb_id, body))

    @app.get(
        "/knowledge-bases/{kb_id}/packs/{digest}/download",
        description="Transport adapter. The operation is `services.packs.download`.",
        response_class=FileResponse,
    )
    def download_pack(kb_id: str, digest: str) -> FileResponse:
        path, name = packs.download(services, kb_id, digest)
        return FileResponse(
            path, media_type=MEDIA_TYPE, filename=name, headers={"Cache-Control": "no-store"}
        )

    @app.delete(
        "/knowledge-bases/{kb_id}/packs/{digest}",
        description="Delete an exported pack's file here (`services.packs.delete`).",
    )
    def delete_pack(kb_id: str, digest: str) -> dict:
        return packs.delete(services, kb_id, digest)
