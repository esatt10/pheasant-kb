from __future__ import annotations

import base64
import json
import secrets
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.drafts import document as doc
from pheasant.persistence import reliance
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import ArtifactNotFound, DraftChanged, InvalidRequest

KIND = "draft"
UNDO_BYTES = 600_000
UNDO_STEPS = 40
KEPT_FOR_UNDO = ("title", "brief", "questions", "sections", "status", "written_for", "added_why")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def kb_name(context: ServiceContext) -> str:
    return kb_scope.storage_name() or context.knowledge_base()


def pack(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def unpack(value: str) -> Any:
    return json.loads(zlib.decompress(base64.b64decode(value)))


def citations_of(document: dict[str, Any]) -> list[dict[str, Any]]:
    cited = {n for _section, unit in doc.sentences(document) for n in unit["citations"]}
    return [
        {
            key: source.get(key)
            for key in ("index", "source", "path", "section", "url", "availability")
            if source.get(key) is not None
        }
        for source in document.get("sources") or []
        if source["index"] in cited
    ]


def insert(
    context: ServiceContext,
    document: dict[str, Any],
    who: str | None,
    *,
    scope: str = "org",
    conversation_id: str | None = None,
    channel: str | None = None,
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    from pheasant.services import artifact_settings, artifacts

    if not artifact_settings.current(context).enabled:
        raise InvalidRequest(
            "saving artifacts is turned off in this region (artifacts.enabled); "
            "turn it on from the Artifacts panel or configure_artifacts"
        )
    check_scope(context, scope, who)
    created = document["created_at"]
    payload = {
        "draft": document,
        "scope": scope,
        "question": document.get("request") or "",
        "folder": artifacts.folder_for(
            who, created, document["title"], document["id"], conversation_id
        ),
        "evidence_numbering": "artifact-v1",
        "citations": citations_of(document),
        "undo": [],
    }
    encoded = _encoded(payload)
    with context.state.conn:
        context.state.conn.execute(
            "INSERT INTO saved_artifacts(id, kb_id, owner, kind, title, payload_json, created_at, "
            "updated_at, session_id, channel, publication_state) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                document["id"],
                context.knowledge_base(),
                who,
                KIND,
                document["title"],
                encoded,
                created,
                created,
                conversation_id,
                channel,
                "draft",
            ),
        )
        reliance.of_saved(
            context.state,
            context.knowledge_base(),
            document["id"],
            KIND,
            who,
            document["title"],
            payload,
        )
    return load(context, document["id"], who)


def check_scope(context: ServiceContext, scope: str, who: str | None) -> None:
    if scope not in {"org", "user", "session"}:
        raise InvalidRequest("a draft's scope must be org, user or session")
    if scope != "org" and (not who or not context.config.security.acl_enforced):
        raise InvalidRequest("a private draft requires a writer and security.acl_enforced")


def new_id() -> str:
    return secrets.token_hex(12)


def load(context: ServiceContext, draft_id: str, principal: str | None = None) -> dict[str, Any]:
    from pheasant.services import artifacts

    record = artifacts._load(context, str(draft_id), principal)
    if record.get("kind") != KIND:
        raise ArtifactNotFound(draft_id)
    return record


def document_of(record: dict[str, Any]) -> dict[str, Any]:
    return record["payload"]["draft"]


def change(
    context: ServiceContext,
    draft_id: str,
    principal: str | None,
    apply: Callable[[dict[str, Any], dict[str, Any]], Any],
    *,
    expected: int | None = None,
    undo: str | None = None,
    quiet: bool = False,
) -> tuple[dict[str, Any], Any]:
    require_permission("artifacts.manage")
    load(context, draft_id, principal)
    kb_id = context.knowledge_base()
    with context.state.conn:
        rows = context.state.conn.execute(
            "SELECT payload_json, archived_at, owner FROM saved_artifacts WHERE id=? AND kb_id=? "
            "FOR UPDATE",
            (draft_id, kb_id),
        ).fetchall()
        if not rows:
            raise ArtifactNotFound(draft_id)
        if rows[0]["archived_at"]:
            raise InvalidRequest("this draft is archived; restore it before changing it")
        payload = json.loads(rows[0]["payload_json"])
        document = payload["draft"]
        if expected is not None and int(expected) != int(document["revision"]):
            raise DraftChanged(int(document["revision"]))
        if undo:
            _remember(payload, document, undo)
        outcome = apply(document, payload)
        doc.refresh(document)
        if not quiet:
            document["revision"] = int(document["revision"]) + 1
        document["updated_at"] = now()
        payload["citations"] = citations_of(document)
        context.state.conn.execute(
            "UPDATE saved_artifacts SET payload_json=?, title=?, updated_at=? "
            "WHERE id=? AND kb_id=?",
            (_encoded(payload), document["title"], document["updated_at"], draft_id, kb_id),
        )
        reliance.of_saved(
            context.state, kb_id, draft_id, KIND, rows[0]["owner"], document["title"], payload
        )
    return load(context, draft_id, principal), outcome


def _remember(payload: dict[str, Any], document: dict[str, Any], label: str, **more: Any) -> None:
    kept = {**{key: document.get(key) for key in KEPT_FOR_UNDO}, **more}
    history = payload.setdefault("undo", [])
    history.append({"label": label, "at": now(), "state": pack(kept)})
    del history[:-UNDO_STEPS]
    while len(history) > 1 and sum(len(step["state"]) for step in history) > UNDO_BYTES:
        history.pop(0)


def step_back(document: dict[str, Any], payload: dict[str, Any]) -> str:
    history = payload.get("undo") or []
    if not history:
        raise InvalidRequest("there is nothing to undo in this draft")
    step = history.pop()
    for key, value in unpack(step["state"]).items():
        if value is None:
            document.pop(key, None)
        else:
            document[key] = value
    moved = {s["index"] for s in document["sources"] if s.get("status") != "current"}
    for _section, unit in doc.sentences(document):
        if moved & set(unit["citations"]):
            unit["stale"] = True
    return str(step["label"])


def _encoded(payload: dict[str, Any]) -> str:
    from pheasant.services.artifacts import MAX_BYTES

    encoded = json.dumps(payload, default=str)
    while len(encoded.encode("utf-8")) > MAX_BYTES and payload.get("undo"):
        payload["undo"].pop(0)
        encoded = json.dumps(payload, default=str)
    if len(encoded.encode("utf-8")) > MAX_BYTES:
        raise InvalidRequest(
            f"a draft holds at most {MAX_BYTES // 1_000_000} MB; split it into two drafts"
        )
    return encoded


@dataclass(frozen=True)
class Caller:
    principal: str | None = None
    groups: list[str] | None = None
    credential: Any = None
    jobs: Any = None
    channel: str | None = None
