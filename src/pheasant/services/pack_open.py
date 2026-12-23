from __future__ import annotations

import base64
import binascii
import json
import logging
import shutil
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from pheasant.packs import EXTENSION, SOURCE_TYPE, container, envelope, keys, layers, opening, probe
from pheasant.packs.connector import opened_folder, stored_file
from pheasant.packs.faults import PackFault, Unverified
from pheasant.persistence import pack_tables
from pheasant.registry.kb_names import local_name, qualify
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, audit, pack_approvals, pack_follow, pack_index
from pheasant.services.errors import (
    InvalidRequest,
    PackAclUnmapped,
    PackAlreadyOpen,
    PackModeUnavailable,
    PackSignerUnknown,
    PackTooLarge,
    UnknownPack,
)
from pheasant.services.pack_errors import SubscriptionEnded, from_fault
from pheasant.services.packs import now, root

logger = logging.getLogger(__name__)

KIND = "pack_open"
INBOX = "inbox"
INBOX_HOURS = 24
STALE_MINUTES = 15
MAX_INLINE_BYTES = 32 * 1024 * 1024
WAIT_SECONDS = 6 * 3600
CHARACTERS_PER_TOKEN = 4


@dataclass
class OpenRequest:
    pack: str
    name: str | None = None
    mode: str = "copy"
    visibility: str | None = None
    again: bool = False
    workspace: str | None = None
    index: str = "region"
    feed: str | None = None
    updates: str = "auto"


@dataclass(frozen=True)
class Head:
    digest: str
    manifest: dict[str, Any]
    signer: keys.Signer
    path: Path
    sealed: bool


@contextmanager
def _faults() -> Iterator[None]:
    try:
        yield
    except PackFault as fault:
        raise from_fault(fault) from fault


def _inbox(context: ServiceContext) -> Path:
    return root(context) / INBOX


def _require_free(needed: int, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(folder).free
    if needed > free:
        raise PackTooLarge(needed, free, "the exports volume")


@contextmanager
def _stream(context: ServiceContext, path: Path) -> Iterator[BinaryIO]:
    with path.open("rb") as handle:
        if not envelope.is_sealed(handle):
            yield handle
            return
        pair = keys.region_key(context.config, context.state, keys.OPENING)
        yield envelope.SealedReader(handle, pair, pack_approvals.me())  # type: ignore[misc]


def _head(context: ServiceContext, path: Path) -> Head:
    with path.open("rb") as handle:
        sealed = envelope.is_sealed(handle)
    with _faults(), _stream(context, path) as stream:
        manifest, raw, signature = container.read_head(stream)
        signer = keys.verify(raw, signature)
    return Head(container.digest_of(raw), manifest, signer, path, sealed)


def receive(context: ServiceContext, handle: BinaryIO, size: int) -> dict[str, Any]:
    require_permission("sources.manage")
    folder = _inbox(context)
    _require_free(size, folder)
    partial = folder / f"{uuid.uuid4().hex}.partial"
    try:
        with partial.open("wb") as out:
            shutil.copyfileobj(handle, out, container.BLOCK)
        head = _head(context, partial)
        held = folder / f"{head.digest}{EXTENSION}"
        partial.replace(held)
    finally:
        partial.unlink(missing_ok=True)
    return _describe(context, Head(head.digest, head.manifest, head.signer, held, head.sealed))


def inspect(
    context: ServiceContext, pack: str | None = None, content_base64: str | None = None
) -> dict[str, Any]:
    if content_base64:
        from io import BytesIO

        if len(content_base64) > MAX_INLINE_BYTES * 4 // 3 + 4:
            raise InvalidRequest(
                "a pack sent as base64 is at most 32 MB; upload it to "
                "POST /knowledge-bases/packs/inspect and pass its digest"
            )
        try:
            data = base64.b64decode(content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise InvalidRequest("content_base64 is not base64") from None
        return receive(context, BytesIO(data), len(data))
    require_permission("sources.manage")
    if not pack:
        raise InvalidRequest("name a pack by its digest, or send its content")
    return _describe(context, _find(context, pack))


def _find(context: ServiceContext, pack: str) -> Head:
    digest = str(pack).strip().lower()
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise UnknownPack(str(pack)[:80])
    held = _inbox(context) / f"{digest}{EXTENSION}"
    if not held.is_file():
        held = root(context) / f"{digest}{EXTENSION}"
        rows = context.state.rows("SELECT kb_id FROM pack_versions WHERE digest=?", (digest,))
        if not rows or not held.is_file():
            raise UnknownPack(digest)
        from pheasant.services import packs

        held, _name = packs.download(context, str(rows[0]["kb_id"]), digest)
    head = _head(context, held)
    if head.digest != digest:
        raise UnknownPack(digest)
    return head


def _workspace(context: ServiceContext, requested: str | None = None) -> str:
    from pheasant.services.knowledge_bases import _workspace_for

    return _workspace_for(context, requested)


def _trusted(context: ServiceContext, workspace: str, signer: keys.Signer) -> str | None:
    mine = context.state.rows("SELECT public_key FROM pack_keys WHERE kind=?", (keys.SIGNING,))
    if mine and mine[0]["public_key"] == signer.public_key:
        return "this region"
    rows = context.state.rows(
        "SELECT public_key FROM pack_signers WHERE workspace_id=? AND fingerprint=?",
        (workspace, signer.fingerprint),
    )
    return "trusted" if rows and rows[0]["public_key"] == signer.public_key else None


def _embedder(context: ServiceContext) -> Any:
    if not context.config.search.embeddings.enabled:
        return None
    vector = getattr(context.searcher, "vector", None)
    return getattr(vector, "embedder", None)


def _model_check(context: ServiceContext, manifest: dict[str, Any]) -> dict[str, Any]:
    embedder = _embedder(context)
    ours = probe.measure(embedder) if embedder is not None else None
    passages = int((manifest.get("counts") or {}).get("passages") or 0)
    found: dict[str, Any] = {
        "usable": ours is not None,
        "model": context.config.search.embeddings.model if ours is not None else None,
        "layer": None,
        "passages": passages,
        "to_embed": passages if ours is not None else 0,
    }
    for space in manifest.get("spaces") or []:
        if probe.matches(space.get("probe"), ours):
            found["layer"] = space.get("layer")
            found["to_embed"] = max(0, passages - int(space.get("passages") or 0))
            break
    found["match"] = found["layer"] is not None
    found["cost_usd"] = _price(context, manifest, found["to_embed"], passages)
    return found


def _price(
    context: ServiceContext, manifest: dict[str, Any], to_embed: int, passages: int
) -> float | None:
    from pheasant.telemetry import spend

    if not to_embed:
        return 0.0
    price = spend.GUARD.prices().get(str(context.config.search.embeddings.model))
    characters = int((manifest.get("counts") or {}).get("characters") or 0)
    if price is None or price[0] is None or not characters:
        return None
    tokens = characters / CHARACTERS_PER_TOKEN * to_embed / max(1, passages)
    return round(tokens * price[0] / 1_000_000, 4)


def _open_already(context: ServiceContext, workspace: str, digest: str) -> str | None:
    for row in context.state.rows(
        "SELECT o.kb_id FROM opened_packs o JOIN knowledge_base_lifecycle l ON l.kb_id=o.kb_id "
        "WHERE o.workspace_id=? AND o.digest=? AND l.status<>'purged' ORDER BY o.opened_at",
        (workspace, digest),
    ):
        return str(row["kb_id"])
    return None


def _describe(context: ServiceContext, head: Head) -> dict[str, Any]:
    workspace = _workspace(context)
    manifest = head.manifest
    trust = _trusted(context, workspace, head.signer)
    unknown = [
        str(entry.get("name"))
        for entry in manifest.get("layers") or []
        if not container._KNOWN.match(str(entry.get("name")))
    ]
    base = {
        "digest": head.digest,
        "name": manifest.get("name"),
        "description": manifest.get("description"),
        "publisher": manifest.get("publisher"),
        "created": manifest.get("created"),
        "bytes": head.path.stat().st_size,
        "encrypted": head.sealed,
        "private": bool(manifest.get("private")),
        "partial": bool(manifest.get("partial")),
        "terms": manifest.get("terms") or {},
        "counts": manifest.get("counts") or {},
        "sources": [
            {
                "name": source.get("name"),
                "type": source.get("type"),
                "documents": source.get("documents"),
                "section": _label(manifest, source),
                "status": "needs connection" if source.get("needs_connection") else "included",
            }
            for source in manifest.get("sources") or []
        ],
        "signer": {
            "fingerprint": head.signer.fingerprint,
            "publisher": head.signer.publisher,
            "trust": trust or "unknown",
        },
        "skipped": unknown,
    }
    if trust is None:
        return {
            **base,
            "status": "needs you",
            "code": PackSignerUnknown.code,
            "next": {
                "action": "check the fingerprint with the publisher, then trust it",
                "who": "an Admin, signed in",
                "url": "/knowledge-bases/packs/signers",
            },
        }
    already = _open_already(context, workspace, head.digest)
    if manifest.get("update"):
        return {**base, "status": "ready", **_as_update(context, workspace, manifest)}
    check = _model_check(context, manifest)
    return {
        **base,
        "status": "ready",
        "version": (manifest.get("series") or {}).get("version"),
        "already_open": already,
        "model": check,
        "next": {
            "action": f"use {already}, where it is already open" if already else "open it",
            "who": "anyone who can add sources",
        },
    }


def _as_update(context: ServiceContext, workspace: str, manifest: dict[str, Any]) -> dict[str, Any]:
    from pheasant.persistence import pack_tables

    series = manifest.get("series") or {}
    follows = [
        kb
        for kb, row in pack_tables.followed(context.state).items()
        if row["workspace_id"] == workspace and row["detail"].get("series") == series.get("id")
    ]
    changed = manifest["update"]
    return {
        "version": series.get("version"),
        "update_for": follows,
        "changed": changed.get("changed"),
        "removed": changed.get("removed"),
        "next": {
            "action": f"update {follows[0]} with it"
            if follows
            else "ask for the whole pack: this holds only what changed since an earlier version",
            "who": "anyone who can add sources" if follows else "the publisher",
        },
    }


def _label(manifest: dict[str, Any], source: dict[str, Any]) -> str | None:
    return next(
        (
            str(section.get("label"))
            for section in manifest.get("sections") or []
            if section.get("key") == source.get("section")
        ),
        None,
    )


def open_pack(context: ServiceContext, jobs: Any, request: OpenRequest) -> dict[str, Any]:
    require_permission("sources.manage")
    followed = request.mode in pack_follow.FOLLOWED
    if request.mode != "copy" and not followed:
        raise PackModeUnavailable(request.mode)
    if request.updates not in ("auto", "manual"):
        raise InvalidRequest("updates is auto or manual")
    head = _find(context, request.pack)
    if head.manifest.get("update"):
        raise InvalidRequest(
            "this holds only what changed since an earlier version: update a knowledge base that "
            "follows this pack with it, or ask its publisher for the whole pack"
        )
    if pack_follow.over({"terms": head.manifest.get("terms") or {}}):
        raise SubscriptionEnded(
            str(head.manifest.get("name")), str(head.manifest["terms"]["ends_at"])
        )
    workspace = _workspace(context, request.workspace)
    if _trusted(context, workspace, head.signer) is None:
        raise PackSignerUnknown(head.signer.publisher, head.signer.fingerprint)
    already = _open_already(context, workspace, head.digest)
    if already and followed and _mode_of(context, already) in pack_follow.FOLLOWED:
        return {**(state(context, already) or {}), "already_open": already}
    if already and not request.again and not followed:
        raise PackAlreadyOpen(already)
    lists_apply = _access_lists_apply(context, head.manifest)
    total = container.total_bytes(head.manifest)
    _require_free(2 * total, root(context))
    folder, skipped = _stage(context, head, workspace)
    mine = _trusted(context, workspace, head.signer) == "this region"
    chosen, check = pack_index.choice(
        context, head.manifest, folder, head.digest, request.index if followed else "region", mine
    )
    kb_id, names = _create(context, head, request, workspace, chosen, lists_apply, mine)
    job = jobs.create(KIND, f"Opening {head.manifest.get('name')}", [f"pack-open:{kb_id}"])
    for name in names:
        context.indexing.start_sync(name)
    _watch(context, jobs, job.id, kb_id, names)
    return {
        **job.as_dict(),
        "job_id": job.id,
        "knowledge_base": kb_id,
        "digest": head.digest,
        "status": opening.OPENING,
        "model": check,
        "index": chosen["index"],
        "skipped": skipped,
        "sources": names,
    }


def _access_lists_apply(context: ServiceContext, manifest: dict[str, Any]) -> bool:
    directory = manifest.get("directory")
    if not directory:
        return False
    if str(directory) != str(context.config.security.entra.tenant_id or ""):
        raise PackAclUnmapped(
            "This pack keeps lists of who may read each document, written for another company's "
            "directory. Ask its publisher for one without them"
        )
    return True


def _mode_of(context: ServiceContext, kb_id: str) -> str:
    rows = context.state.rows("SELECT mode FROM opened_packs WHERE kb_id=?", (kb_id,))
    return str(rows[0]["mode"]) if rows else ""


def _stage(context: ServiceContext, head: Head, workspace: str) -> tuple[Path, list[str]]:
    final = opened_folder(context.config, stored_file(workspace, head.digest))
    work = final.with_name(f".{head.digest[:16]}-{uuid.uuid4().hex[:8]}")
    work.mkdir(parents=True)
    try:
        with _faults():
            with _stream(context, head.path) as stream:
                manifest, skipped = container.unpack(stream, work)
            _check_layers(work, manifest)
        if final.exists():
            shutil.rmtree(work)
        else:
            work.rename(final)
        return final, skipped
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _check_layers(folder: Path, manifest: dict[str, Any]) -> None:
    reader = layers.LayerReader(folder)
    try:
        held = reader.counts()
        listed = {
            str(source["key"]): int(source.get("documents") or 0)
            for source in manifest.get("sources") or []
            if not source.get("needs_connection")
        }
        if held != {key: count for key, count in listed.items() if count}:
            raise Unverified(container.DOCUMENTS, "it does not hold the documents it lists")
        for space in manifest.get("spaces") or []:
            layers.VectorReader(folder, space)
    finally:
        reader.close()


def sample_matches(
    embedder: Any, folder: Path, manifest: dict[str, Any], digest: str, layer: Any
) -> bool:
    space = next(s for s in manifest["spaces"] if s.get("layer") == layer)
    vectors = layers.VectorReader(folder, space)
    reader = layers.LayerReader(folder)
    try:
        held = []
        for text in reader.sample_texts(probe.SAMPLE * 2):
            vector = vectors.get(container.digest_of(text.encode("utf-8")))
            if vector is not None:
                held.append((text, vector))
    finally:
        reader.close()
    return bool(held) and probe.sample_matches(embedder, held, digest)


def _visibility(head: Head, requested: str | None) -> str:
    from pheasant.persistence import private_scope

    if not head.manifest.get("private"):
        return requested or "owner"
    if requested not in (None, "private", "owner"):
        raise InvalidRequest("a private knowledge base opens private; share it afterwards")
    return "private" if private_scope.enforced() else "owner"


def _create(
    context: ServiceContext,
    head: Head,
    request: OpenRequest,
    workspace: str,
    chosen: dict[str, Any],
    lists_apply: bool,
    mine: bool,
) -> tuple[str, list[str]]:
    from pheasant.registry.source_registry import SourceRegistry
    from pheasant.services import knowledge_bases

    manifest = head.manifest
    made = None
    wanted = (request.name or str(manifest.get("name") or "opened pack")).strip()
    wanted = wanted.replace("~", " ")[:44]
    if len(knowledge_bases.slug(wanted)) < 3:
        wanted = f"pack {wanted}".strip()
    for number in range(1, 50):
        name = wanted if number == 1 else f"{wanted} {number}"
        try:
            made = knowledge_bases.create(
                context,
                knowledge_bases.CreateRequest(
                    name=name,
                    description=str(manifest.get("description") or "")[:2000] or None,
                    ttl_days=0,
                    visibility=_visibility(head, request.visibility),
                    workspace=workspace,
                    opening=True,
                ),
            )
            break
        except knowledge_bases.KnowledgeBaseExists:
            continue
    if made is None:
        raise knowledge_bases.KnowledgeBaseExists(wanted)
    kb_id = str(made["id"])
    registry = SourceRegistry(context.config, context.state)
    file = stored_file(workspace, head.digest)
    payloads = source_payloads(context, kb_id, manifest, head.digest, file, mine)
    detail = {
        "knowledge_base": kb_id,
        "sources": [payload["name"] for payload in payloads],
        "publisher": manifest.get("publisher"),
        "signer": head.signer.fingerprint,
        "partial": bool(manifest.get("partial")),
        "mine": mine,
        **chosen,
        **_following(context, head, request),
        "access_lists": lists_apply,
        "needs_connection": [
            {"name": source.get("name"), "type": source.get("type")}
            for source in manifest.get("sources") or []
            if source.get("needs_connection")
        ],
    }
    context.state.execute(
        "INSERT INTO opened_packs(kb_id, workspace_id, digest, mode, file, status, detail_json, "
        "opened_by, opened_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            kb_id,
            workspace,
            head.digest,
            request.mode,
            file,
            opening.OPENING,
            json.dumps(detail),
            pack_approvals.me(),
            now(),
            now(),
        ),
    )
    if request.mode in pack_follow.FOLLOWED:
        context.state.execute(
            "INSERT INTO pack_held(kb_id, digest, version, held_at) VALUES(?,?,?,?)",
            (kb_id, head.digest, int(detail["version"]), now()),
        )
    pack_tables.forget_partial()
    for payload in payloads:
        registry.install(payload)
    audit.record(
        context.state,
        "pack.opened",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"digest": head.digest, "signer": head.signer.fingerprint},
    )
    return kb_id, detail["sources"]


def _following(context: ServiceContext, head: Head, request: OpenRequest) -> dict[str, Any]:
    if request.mode not in pack_follow.FOLLOWED:
        return {}
    from pheasant.services import pack_updates

    series = head.manifest.get("series") or {}
    if request.mode == pack_follow.SUBSCRIBE and not series.get("id"):
        raise InvalidRequest(
            "this pack was exported once and is not published, so there is nothing to subscribe "
            "to. Mount it, or ask its publisher for a published one"
        )
    subscribed = request.mode == pack_follow.SUBSCRIBE
    return {
        "series": series.get("id"),
        "version": int(series.get("version") or 0),
        "terms": head.manifest.get("terms") or {},
        "recovery_key": head.manifest.get("recovery_key"),
        "updates": request.updates if subscribed else None,
        "feed": pack_updates.feed_for(context, str(series.get("id")), request.feed)
        if subscribed
        else {"kind": "file"},
        "checked_at": now(),
        "redacted": head.manifest.get("redactions") or [],
    }


def source_payloads(
    context: ServiceContext,
    kb_id: str,
    manifest: dict[str, Any],
    digest: str,
    file: str,
    mine: bool,
    taken: Iterable[str] = (),
) -> list[dict[str, Any]]:
    terms = dict(manifest.get("terms") or {})
    if mine and not manifest.get("sections"):
        terms["onward"] = True
    from pheasant.services.knowledge_bases import slug

    included = [s for s in manifest.get("sources") or [] if not s.get("needs_connection")]
    plain = [slug(str(source.get("name") or "")) or "documents" for source in included]
    used = {local_name(name) for name in taken} | {"artifacts"}
    payloads = []
    for source, base in zip(included, plain, strict=True):
        label = _label(manifest, source)
        name = f"{slug(label)}-{base}" if plain.count(base) > 1 and label else base
        unique, number = name, 1
        while unique in used:
            number += 1
            unique = f"{name}-{number}"
        used.add(unique)
        payloads.append(
            {
                "name": qualify(kb_id, unique, context.config.knowledge_base_id),
                "type": SOURCE_TYPE,
                "path": "/unused",
                "include": ["**/*"],
                "sync": {"schedule": "manual", "on_startup": False},
                "pack": {
                    "digest": digest,
                    "file": file,
                    "key": str(source["key"]),
                    "section": label,
                    "origin": source.get("origin") or {},
                    "terms": source.get("terms") or terms,
                },
            }
        )
    if not payloads:
        raise InvalidRequest("this pack holds no documents")
    return payloads


def _watch(context: ServiceContext, jobs: Any, job_id: str, kb_id: str, names: list[str]) -> None:
    from pheasant.security.authorization import background_target

    def follow() -> None:
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            rows = context.state.rows(
                "SELECT status, detail_json FROM opened_packs WHERE kb_id=?", (kb_id,)
            )
            if not rows:
                jobs.finish(job_id, "failed", error="it was removed while it was opening")
                return
            status = str(rows[0]["status"])
            if status != opening.OPENING:
                jobs.finish(job_id, "succeeded", result=state(context, kb_id))
                return
            clause, params = context.state.dialect.in_clause("name", names)
            done = context.state.rows(
                f"SELECT COUNT(*) AS n FROM sources WHERE {clause} AND last_indexed_at IS NOT NULL",
                tuple(params),
            )
            jobs.progress(
                job_id,
                phase="opening",
                current=int(done[0]["n"]),
                total=len(names),
                detail="reading the pack",
            )
            time.sleep(1.0)
        jobs.finish(job_id, "failed", error="it is still opening; it continues in the background")

    threading.Thread(
        target=background_target(follow), name=f"pheasant-pack-open-{job_id}", daemon=True
    ).start()


def state(context: ServiceContext, kb_id: str) -> dict[str, Any] | None:
    rows = context.state.rows("SELECT * FROM opened_packs WHERE kb_id=?", (kb_id,))
    if not rows:
        return None
    row = rows[0]
    detail = json.loads(row["detail_json"] or "{}")
    status = str(row["status"])
    waiting = int(detail.get("passages_waiting") or 0)
    following: dict[str, Any] | None = None
    if status == opening.CATCHING_UP:
        following = {
            "action": f"wait: {waiting:,} passages are being prepared for meaning search",
            "who": "nobody",
        }
    elif status == opening.TEXT_ONLY:
        following = {
            "action": "connect an embedding model, then sync this knowledge base",
            "who": "an operator",
        }
    elif detail.get("needs_connection"):
        following = {
            "action": "add your own connection for the sources that did not travel",
            "who": "anyone who can add sources",
        }
    shown = pack_follow.status(context, dict(row), detail)
    if shown is not None and status != opening.OPENING:
        status, following = shown
    return {
        "knowledge_base": kb_id,
        **pack_follow.block(context, dict(row), detail),
        "status": status.replace("_", " "),
        "digest": row["digest"],
        "mode": row["mode"],
        "publisher": detail.get("publisher"),
        "signer": detail.get("signer"),
        "partial": bool(detail.get("partial")),
        "opened_at": row["opened_at"],
        "passages_waiting": waiting,
        "needs_connection": detail.get("needs_connection") or [],
        "next": following,
    }


def beat(context: ServiceContext) -> list[str]:
    resumed: list[str] = []
    cutoff = (datetime.now(UTC) - timedelta(minutes=STALE_MINUTES)).isoformat(timespec="seconds")
    for row in context.state.rows(
        "SELECT o.kb_id, o.status, o.detail_json FROM opened_packs o "
        "JOIN knowledge_base_lifecycle l ON l.kb_id=o.kb_id "
        "WHERE o.updated_at < ? AND l.status IN ('active','opening') "
        "AND o.status IN ('opening','catching_up','text_only')",
        (cutoff,),
    ):
        if row["status"] == opening.TEXT_ONLY and _embedder(context) is None:
            continue
        detail = json.loads(row["detail_json"] or "{}")
        context.state.execute(
            "UPDATE opened_packs SET updated_at=? WHERE kb_id=?", (now(), row["kb_id"])
        )
        for name in detail.get("sources") or []:
            held = context.state.get_source(name)
            if held and (row["status"] != opening.OPENING or not held.get("last_indexed_at")):
                context.indexing.start_sync(name)
                resumed.append(str(name))
                if row["status"] != opening.OPENING:
                    break
    _clear_inbox(context)
    return resumed


def _clear_inbox(context: ServiceContext) -> None:
    folder = _inbox(context)
    if not folder.is_dir():
        return
    oldest = time.time() - INBOX_HOURS * 3600
    for path in folder.iterdir():
        if path.is_file() and path.stat().st_mtime < oldest:
            path.unlink(missing_ok=True)


def forget(context: ServiceContext, kb_id: str) -> None:
    rows = context.state.rows("SELECT * FROM opened_packs WHERE kb_id=?", (kb_id,))
    if not rows:
        return
    row = rows[0]
    workspace = str(row["workspace_id"])
    held = {str(row["file"])} | {
        stored_file(workspace, str(kept["digest"]))
        for kept in context.state.rows("SELECT digest FROM pack_held WHERE kb_id=?", (kb_id,))
    }
    for table in ("opened_packs", "pack_held", "pack_flags"):
        context.state.execute(f"DELETE FROM {table} WHERE kb_id=?", (kb_id,))
    pack_tables.forget_partial()
    for file in held:
        drop_folder(context, workspace, file)


def drop_folder(context: ServiceContext, workspace: str, file: str) -> None:
    if context.state.rows("SELECT 1 FROM opened_packs WHERE file=?", (file,)):
        return
    if context.state.rows(
        "SELECT 1 FROM pack_held h JOIN opened_packs o ON o.kb_id=h.kb_id "
        "WHERE o.workspace_id=? AND h.digest=?",
        (workspace, file.rpartition("/")[2]),
    ):
        return
    shutil.rmtree(opened_folder(context.config, file), ignore_errors=True)
