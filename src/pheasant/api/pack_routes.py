from __future__ import annotations

from typing import Annotated, Any

from fastapi import FastAPI, File, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from pheasant.api.served_routes import register_served_routes
from pheasant.packs import MEDIA_TYPE
from pheasant.services import (
    pack_approvals,
    pack_attach,
    pack_keys,
    pack_open,
    pack_publish,
    pack_trust,
    pack_updates,
    pack_versions,
    packs,
    portability,
    served_grants,
)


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
    wait_for_meaning: bool = False
    licence: str | None = None
    publisher: str | None = None
    description: str | None = None
    preview: bool = False
    principal: str | None = None
    principal_groups: list[str] | None = None


class InspectBody(BaseModel):
    invitation: str


class OpenBody(BaseModel):
    pack: str
    name: str | None = None
    mode: str = "copy"
    visibility: str | None = None
    again: bool = False
    workspace: str | None = None
    index: str = "region"
    feed: str | None = None
    updates: str = "auto"


class TrustBody(BaseModel):
    pack: str
    fingerprint: str


class DecisionBody(BaseModel):
    source: str
    audience: str
    agree: bool


class PublishBody(BaseModel):
    recipients: list[str] | None = None
    vectors: bool | None = None
    keep_access_lists: bool | None = None
    onward: bool | None = None
    licence: str | None = None
    publisher: str | None = None
    description: str | None = None
    ends_at: str | None = None
    at_end: str | None = None
    confirm: bool = False


class RedactBody(BaseModel):
    source: str
    documents: list[str]
    reason: str = ""


class VersionBody(BaseModel):
    action: str
    pack: str | None = None
    version: int | None = None
    accept_worse: bool = False
    item: str | None = None


class FollowBody(BaseModel):
    updates: str | None = None
    feed: str | None = None
    questions: list[dict[str, Any]] | None = None


class KeyBody(BaseModel):
    withdraw: bool = False
    recovery_key: str | None = None


def _request(kb_id: str, body: ExportBody) -> packs.ExportRequest:
    return packs.ExportRequest(knowledge_base=kb_id, **body.model_dump(exclude={"preview"}))


def register_pack_routes(app: FastAPI, *, services: Any) -> None:
    register_served_routes(app, services=services)
    app.state.scheduler_upkeep = [
        *getattr(app.state, "scheduler_upkeep", []),
        lambda: pack_open.beat(services),
        lambda: pack_publish.beat(services),
        lambda: pack_updates.beat(services, app.state.jobs),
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
        "/knowledge-bases/grants/inspect",
        description=("Read an invitation without accepting it (`services.served_grants.inspect`)."),
    )
    def inspect_invitation(body: InspectBody) -> dict:
        return served_grants.inspect(services, body.invitation)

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
        description="Whose signatures this workspace trusts (`services.pack_trust.signers`).",
    )
    def pack_signers() -> dict:
        return pack_trust.signers(services)

    @app.post(
        "/knowledge-bases/packs/signers",
        description=(
            "Trust the signer of an inspected pack. An Admin, signed in, repeats the fingerprint "
            "they checked with the publisher. The operation is `services.pack_trust.trust_signer`."
        ),
    )
    def trust_pack_signer(body: TrustBody) -> dict:
        return pack_trust.trust_signer(services, body.pack, body.fingerprint)

    @app.delete(
        "/knowledge-bases/packs/signers/{fingerprint}",
        description="Stop trusting a signer (`services.pack_trust.forget_signer`).",
    )
    def forget_pack_signer(fingerprint: str) -> dict:
        return pack_trust.forget_signer(services, fingerprint)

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

    @app.post(
        "/knowledge-bases/packs/keys/rotate",
        description=(
            "Sign with a new key from now on. The old key introduces it to subscribers; with "
            "`withdraw`, only the recovery key can. The operation is `services.pack_keys.rotate`."
        ),
    )
    def rotate_pack_key(body: KeyBody) -> dict:
        return pack_keys.rotate(services, body.withdraw, body.recovery_key)

    @app.post(
        "/knowledge-bases/packs/keys/recovery",
        description=(
            "Make the offline recovery key and show it once (`services.pack_keys.make_recovery`)."
        ),
    )
    def make_pack_recovery_key(response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return pack_keys.make_recovery(services)

    @app.get(
        "/knowledge-bases/{kb_id}/versions",
        description=(
            "What this knowledge base publishes, and which version of a pack it follows "
            "(`services.pack_versions.describe`)."
        ),
    )
    def pack_versions_of(kb_id: str) -> dict:
        return pack_versions.describe(services, kb_id)

    @app.post(
        "/knowledge-bases/{kb_id}/versions",
        description=(
            "Change which version answers: `check`, `update`, `rollback`, or `keep_note` for a "
            "note whose source changed. The operation is `services.pack_versions.act`."
        ),
    )
    def act_on_version(kb_id: str, body: VersionBody) -> dict:
        return pack_versions.act(services, app.state.jobs, kb_id, **body.model_dump())

    @app.patch(
        "/knowledge-bases/{kb_id}/versions",
        description=(
            "How a mounted pack is kept current: `updates` auto or manual, its `feed`, and the "
            "`questions` an update may not answer worse (`services.pack_updates.settings`)."
        ),
    )
    def follow_settings(kb_id: str, body: FollowBody) -> dict:
        return pack_versions.settings(services, kb_id, **body.model_dump())

    @app.post(
        "/knowledge-bases/{kb_id}/publish",
        description=(
            "Publish the next version for subscribers, as a job. What was chosen last time is "
            "kept unless given again. The operation is `services.pack_publish.publish`."
        ),
    )
    def publish_pack(kb_id: str, body: PublishBody) -> dict:
        return pack_versions.publish(services, app.state.jobs, kb_id, **body.model_dump())

    @app.post(
        "/knowledge-bases/{kb_id}/redact",
        description=(
            "Withdraw documents from every version, here and at every subscriber "
            "(`services.pack_redact.redact`)."
        ),
    )
    def redact_documents(kb_id: str, body: RedactBody) -> dict:
        return pack_versions.redact(services, kb_id, body.source, body.documents, body.reason)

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
