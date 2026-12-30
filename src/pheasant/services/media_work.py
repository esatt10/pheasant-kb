from __future__ import annotations

import logging
from typing import Any

from pheasant.config.media import MediaSettings
from pheasant.media import kinds
from pheasant.persistence import media_tables as tables
from pheasant.registry.kb_names import local_name, owner_of
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, media_settings, media_view
from pheasant.services.errors import InvalidRequest, SourceNotFound

logger = logging.getLogger(__name__)

APPROVES, MARKS = "security.manage", "sources.manage"
NOT_READ = (
    tables.MEASURING,
    tables.MEASURED,
    tables.WAITING,
    tables.ASKING,
    tables.READING,
)
MOST_LISTED = 200


def _count(many: float, one: str, more: str) -> str:
    return f"{many:,.0f} {one if round(many) == 1 else more}"


def _length(milliseconds: int) -> str:
    minutes = milliseconds / 60_000
    if minutes < 1:
        return _count(max(1, milliseconds / 1000), "second", "seconds")
    if minutes < 90:
        return _count(minutes, "minute", "minutes")
    return f"{minutes / 60:,.1f} hours".replace(".0 ", " ")


def told(rows: list[dict[str, Any]]) -> str:
    pages = sum(r["pages"] for r in rows if r["kind"] in {kinds.PAGES, kinds.SLIDES})
    pictures = sum(r["files"] for r in rows if r["kind"] == kinds.PICTURE)
    parts = []
    if pages:
        parts.append(_count(pages, "page", "pages"))
    if pictures:
        parts.append(_count(pictures, "picture", "pictures"))
    for kind, word in ((kinds.VIDEO, "video"), (kinds.AUDIO, "sound")):
        length = sum(r["duration_ms"] for r in rows if r["kind"] == kind)
        if length:
            parts.append(f"{_length(length)} of {word}")
    if not parts:
        many = sum(r["files"] for r in rows)
        return _count(many, "file", "files") if many else ""
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _money(micros: int) -> str:
    dollars = micros / 1e6
    return "under 1 cent" if dollars < 0.01 else f"about ${dollars:,.2f}"


def _group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    waiting = [r for r in rows if r["state"] in NOT_READ]
    asking = [r for r in rows if r["state"] == tables.ASKING]
    left = sum(r["estimate_micros"] - r["spent_micros"] for r in waiting)
    says = told(waiting)
    measuring = any(r["state"] == tables.MEASURING for r in waiting)
    line = f"Waiting: {says}." if says else ""
    if line and not measuring:
        line += f" Reading them costs {_money(max(0, left))}."
    if asking:
        line += " This is above the limit, so an Admin must say yes first."
    return {
        "waiting": says,
        "says": line,
        "measuring": measuring,
        "needs_approval": bool(asking),
        "approval_dollars": round(sum(r["estimate_micros"] for r in asking) / 1e6, 4),
        "waiting_dollars": round(max(0, left) / 1e6, 4),
        "spent_dollars": round(sum(r["spent_micros"] for r in rows) / 1e6, 4),
        "read": sum(r["files"] for r in rows if r["state"] == tables.APPLIED),
        "saving": sum(r["files"] for r in rows if r["state"] == tables.READY),
        "unreadable": sum(r["files"] for r in rows if r["state"] == tables.UNREADABLE),
        "files": sum(r["files"] for r in rows),
        "read_ms": sum(
            r["duration_ms"]
            for r in rows
            if r["state"] in {tables.APPLIED, tables.READY} and r["kind"] in kinds.RECORDINGS_KINDS
        ),
        "total_ms": sum(r["duration_ms"] for r in rows if r["kind"] in kinds.RECORDINGS_KINDS),
    }


def who(actor: str | None) -> str:
    identity = current_identity()
    return actor or (identity.principal if identity is not None else "") or "the operator"


def _source_id(context: ServiceContext, kb_id: str, name: str | None) -> str | None:
    from pheasant.services import kb_scope

    if not name:
        return None
    found = kb_scope.require_source(context, kb_id, name)
    if not context.state.get_source(found):
        raise SourceNotFound(name)
    return found


def of_source(context: ServiceContext, source_id: str) -> dict[str, Any] | None:
    kb_id = owner_of(source_id, context.config.knowledge_base_id)
    rows = [r for r in tables.counts(context.state, kb_id) if r["source_id"] == source_id]
    if not rows:
        return None
    return {**_group(rows), "choices": tables.source_choices(context.state, source_id)}


def status(
    context: ServiceContext, knowledge_base: str | None = None, source_name: str | None = None
) -> dict[str, Any]:
    from pheasant.services import kb_scope

    kb_id = context.knowledge_base(knowledge_base)
    source = _source_id(context, kb_id, source_name)
    rows = [r for r in tables.counts(context.state, kb_id) if source in (None, r["source_id"])]
    names = {str(r["source_id"]) for r in rows}
    seen = {
        str(r["name"])
        for r in kb_scope.visible_rows(context, kb_id, [{"name": name} for name in names])
    }
    rows = [r for r in rows if str(r["source_id"]) in seen]
    settings: MediaSettings = media_settings.current(context, kb_id)
    return {
        "knowledge_base": kb_id,
        "on": settings.on,
        "pages": settings.pages,
        "recordings": settings.recordings,
        "ask_above_dollars": settings.ask_above_dollars,
        **_group(rows),
        "sources": [
            {
                "source": name,
                "label": local_name(name),
                **_group([r for r in rows if r["source_id"] == name]),
                "choices": tables.source_choices(context.state, name),
            }
            for name in sorted(seen)
        ],
        "files_not_read": _files(context, sorted(seen)),
        "services": media_settings.connected(context),
    }


def _files(context: ServiceContext, sources: list[str]) -> list[dict[str, Any]]:
    from pheasant.services.inventory import reader

    admit = reader(context, None, None)
    acl = ", a.acl" if admit is not None else ""
    rows = context.state.rows(
        f"SELECT j.*, a.source_id AS source_id{acl} FROM media_jobs j "
        "JOIN artifacts a ON a.id=j.artifact_id WHERE j.source_id = ANY(?::text[]) "
        "AND j.state <> ? ORDER BY CASE j.state WHEN 'reading' THEN 0 WHEN 'unreadable' THEN 1 "
        "ELSE 2 END, j.created_at LIMIT ?",
        (sources, tables.APPLIED, MOST_LISTED),
    )
    kept = admit(rows) if admit is not None else rows
    return [
        {
            "document": str(row["artifact_id"]),
            "source": str(row["source_id"]),
            "path": str(row["relative_path"]),
            "kind": str(row["kind"]),
            **media_view.progress(dict(row)),
        }
        for row in kept
    ]


def _start(context: ServiceContext, source: str) -> None:
    if context.indexing is None:
        return
    try:
        context.indexing.start_sync(source)
    except Exception:  # noqa: BLE001 - the next scheduled sync picks it up
        logger.warning("could not start the sync of %s", source, exc_info=True)


def read_again(context: ServiceContext, kb_id: str) -> None:
    from pheasant.services import kb_scope
    from pheasant.sync.media_pass import FOLDER_TYPES

    configured = context.config.knowledge_base_id
    foreign = set(kb_scope.foreign_sources(context.state, configured))
    for row in context.state.rows("SELECT id, type FROM sources"):
        name = str(row["id"])
        mine = owner_of(name, configured) == kb_id and (kb_id != configured or name not in foreign)
        if mine and str(row["type"]) in FOLDER_TYPES | {"web_collection", "media_links"}:
            _start(context, name)


def approve(
    context: ServiceContext,
    knowledge_base: str | None = None,
    source_name: str | None = None,
    most_dollars: float | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    require_permission(APPROVES)
    kb_id = context.knowledge_base(knowledge_base)
    source = _source_id(context, kb_id, source_name)
    rows = [
        r
        for r in tables.counts(context.state, kb_id)
        if r["state"] == tables.ASKING and source in (None, r["source_id"])
    ]
    total = sum(r["estimate_micros"] for r in rows) / 1e6
    if not rows:
        raise InvalidRequest("Nothing waits for a yes.")
    if most_dollars is not None and total > float(most_dollars) + 0.005:
        raise InvalidRequest(
            f"Reading them now costs about ${total:.2f}, more than the ${float(most_dollars):.2f} "
            "you agreed to. Look at the new cost and say yes again."
        )
    said_by = who(actor)
    context.state.execute(
        "UPDATE media_jobs SET state=?, approved_by=?, updated_at=? WHERE kb_id=? AND state=? "
        "AND (CAST(? AS TEXT) IS NULL OR source_id=?)",
        (tables.WAITING, said_by, tables.now(), kb_id, tables.ASKING, source, source),
    )
    audit.record(
        context.state,
        "media.approve",
        "media",
        source or kb_id,
        knowledge_base=kb_id,
        details={"dollars": round(total, 4), "files": sum(r["files"] for r in rows)},
        actor=actor,
    )
    return status(context, kb_id, source_name)


def retry(
    context: ServiceContext, request: media_view.PlaceRequest, actor: str | None = None
) -> dict[str, Any]:
    require_permission(MARKS)
    row = media_view.resolve(context, request)
    job = tables.job(context.state, str(row["id"]))
    if job is None:
        raise InvalidRequest(f"{row['relative_path']} is not a file that is read this way")
    if job["state"] not in {tables.UNREADABLE, tables.WAITING}:
        raise InvalidRequest(f"{row['relative_path']} is already {job['state'].replace('_', ' ')}")
    tables.change(
        context.state,
        str(row["id"]),
        state=tables.MEASURING if job["estimate_micros"] is None else tables.WAITING,
        reason=None,
        code=None,
        attempts=0,
        next_try_at=None,
    )
    audit.record(
        context.state,
        "media.retry",
        "document",
        str(row["id"]),
        knowledge_base=str(job["kb_id"]),
        actor=actor,
    )
    now = tables.job(context.state, str(row["id"])) or job
    return {"document": str(row["id"]), **media_view.progress(now)}


def choose(
    context: ServiceContext,
    source_name: str,
    changes: dict[str, Any],
    knowledge_base: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    require_permission(MARKS)
    kb_id = context.knowledge_base(knowledge_base)
    source = _source_id(context, kb_id, source_name)
    if source is None:
        raise InvalidRequest("name a source")
    values: dict[str, Any] = {}
    for name, value in changes.items():
        if value is None:
            continue
        if name == "needs_speakers":
            values[name] = bool(value)
        elif name == "sponsors" and value in {"auto", "on", "off"}:
            values[name] = value
        else:
            raise InvalidRequest(
                "a source takes needs_speakers (true or false) and sponsors (auto, on, off)"
            )
    if not values:
        raise InvalidRequest("say what to change: needs_speakers or sponsors")
    held = tables.source_choices(context.state, source)
    tables.choose_source(context.state, source, values, who(actor))
    if values.get("sponsors") not in (None, held["sponsors"]):
        _look_again(context, source, ("sponsors", "record"))
    if values.get("needs_speakers") and not held["needs_speakers"]:
        _look_again(context, source, ("words", "heard", "sponsors", "record"), "speakers_missing")
    audit.record(
        context.state,
        "media.source",
        "source",
        source,
        knowledge_base=kb_id,
        details=values,
        actor=actor,
    )
    return {"source": source, "choices": tables.source_choices(context.state, source)}


def _look_again(
    context: ServiceContext, source: str, steps: tuple[str, ...], noted: str | None = None
) -> None:
    rows = context.state.rows(
        "SELECT artifact_id, content_id FROM media_jobs WHERE source_id=? AND state=? "
        "AND kind = ANY(?::text[])",
        (source, tables.APPLIED, sorted(kinds.RECORDINGS_KINDS)),
    )
    for row in rows:
        content = str(row["content_id"])
        notes = (tables.part(context.state, content, "record") or {}).get("notes") or []
        if noted and noted not in notes:
            continue
        tables.drop_parts(context.state, content, steps)
        tables.change(context.state, str(row["artifact_id"]), state=tables.MEASURING)


def mark(
    context: ServiceContext,
    request: media_view.PlaceRequest,
    start_ms: int,
    end_ms: int,
    verdict: str,
    actor: str | None = None,
) -> dict[str, Any]:
    require_permission(MARKS)
    if verdict not in {"ad", "not_an_ad"}:
        raise InvalidRequest("verdict must be ad or not_an_ad")
    if not 0 <= int(start_ms) < int(end_ms):
        raise InvalidRequest("the segment must end after it starts")
    row = media_view.resolve(context, request)
    artifact = str(row["id"])
    job = tables.job(context.state, artifact)
    if job is None or job["kind"] not in kinds.RECORDINGS_KINDS:
        raise InvalidRequest(f"{row['relative_path']} is not a recording")
    tables.mark(context.state, job["content_id"], start_ms, end_ms, verdict, who(actor))
    moved = []
    for place in tables.of_artifact(context.state, artifact):
        if place.get("kind") != "moment":
            continue
        found = tables.with_mark(
            place, [{"start_ms": start_ms, "end_ms": end_ms, "verdict": verdict}]
        )
        if found is not place:
            moved.append((place["chunk_id"], found["sponsor"]))
    tables.mark_places(context.state, moved)
    audit.record(
        context.state,
        "media.sponsor",
        "document",
        artifact,
        knowledge_base=str(job["kb_id"]),
        details={"start_ms": start_ms, "end_ms": end_ms, "verdict": verdict},
        actor=actor,
    )
    return media_view.record(context, request)
