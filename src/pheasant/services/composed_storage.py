from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from pheasant.persistence import fluid as tables
from pheasant.registry import kb_names
from pheasant.services import kb_scope

logger = logging.getLogger(__name__)

KIND = kb_scope.COMPOSED_STORAGE


def _mapping(state: Any, actor: str, name: str) -> str | None:
    tables.initialize(state)
    rows = state.rows("SELECT kb_id FROM composed_storage WHERE owner=? AND id=?", (actor, name))
    return str(rows[0]["kb_id"]) if rows else None


def _fallback(actor: str, name: str) -> str:
    return f"{name[:39].rstrip('-')}-{hashlib.sha256(actor.encode()).hexdigest()[:8]}"


def _candidates(context: Any, actor: str, name: str) -> list[str]:
    taken = context.state.rows("SELECT 1 FROM knowledge_bases WHERE id=?", (name,))
    return [_fallback(actor, name)] if taken else [name, _fallback(actor, name)]


def _built_by(context: Any, name: str) -> str:
    from pheasant.services import fluid_cut
    from pheasant.services.errors import ReadOnlyComposition, UnknownKnowledgeBase

    fluid_cut.require_capability(name)
    if fluid_cut.is_task_name(name):
        raise ReadOnlyComposition(name)
    service, actor = fluid_cut.builder(context)
    with service.state.backend.conn as conn:
        if name not in service._heads(conn, actor):
            raise UnknownKnowledgeBase(name)
    return actor


def held(context: Any, actor: str, name: str) -> str | None:
    kb_id = _mapping(context.state, actor, name)
    row = kb_scope.lifecycle_row(context.state, kb_id) if kb_id else None
    return kb_id if row is not None and row["status"] == "active" else None


def ensure(context: Any, name: str) -> str:
    actor = _built_by(context, name)
    return held(context, actor, name) or _open(context, actor, name)


def _open(context: Any, actor: str, name: str) -> str:
    from pheasant.services import audit, knowledge_bases

    kb_id = _mapping(context.state, actor, name)
    if kb_id is None:
        kb_id = _create(context, actor, name)
        audit.record(
            context.state,
            "knowledge_base.storage_created",
            "knowledge_base",
            name,
            knowledge_base=kb_id,
        )
    else:
        knowledge_bases._set(context, kb_id, status="active", archived_at=None, purge_after=None)
        knowledge_bases._pause_sources(context, kb_id, paused=False)
    kb_scope.invalidate()
    return kb_id


def _create(context: Any, actor: str, name: str) -> str:
    from pheasant.services import knowledge_bases as kbs
    from pheasant.services.errors import KnowledgeBaseExists

    now, who = kbs._iso(kbs._now()), kbs._actor()
    workspace = kbs._workspace_for(context, None)
    with context.state.backend.conn as conn:
        tables.lock(conn, actor)
        found = conn.execute(
            "SELECT kb_id FROM composed_storage WHERE owner=? AND id=?", (actor, name)
        ).fetchone()
        if found:
            return str(found[0])
        for kb_id in _candidates(context, actor, name):
            made = conn.execute(
                "INSERT INTO knowledge_bases(id,name,description,config_hash,created_at,"
                "updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING RETURNING id",
                (kb_id, name, None, "pooled", now, now),
            ).fetchone()
            if not made:
                continue
            conn.execute(
                "INSERT INTO knowledge_base_lifecycle(kb_id,kind,status,visibility,owner,"
                "template,pinned,created_at,updated_at,updated_by,workspace_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (kb_id, KIND, "active", "owner", who, "empty", 0, now, now, who, workspace),
            )
            conn.execute(
                "INSERT INTO composed_storage(owner,id,kb_id,created_at) VALUES(?,?,?,?)",
                (actor, name, kb_id, now),
            )
            return kb_id
    raise KnowledgeBaseExists(name)


def locate(context: Any, name: str, *, writing: bool) -> str:
    from pheasant.security.authorization import allowed

    actor = _built_by(context, name)
    found = held(context, actor, name)
    if found:
        return found
    if writing and (allowed("artifacts.manage") or allowed("sources.manage")):
        return _open(context, actor, name)
    return _mapping(context.state, actor, name) or _candidates(context, actor, name)[0]


@contextmanager
def opened(context: Any, knowledge_base: str | None, *, writing: bool = False) -> Iterator[None]:
    from pheasant.services import fluid_cut

    name = (knowledge_base or "").strip() or kb_scope.requested() or ""
    if not fluid_cut.is_virtual(context, name):
        yield
        return
    with kb_scope.bound_storage(locate(context, name, writing=writing), name):
        yield


def own_sources(context: Any) -> list[str] | None:
    kb_id = kb_scope.storing()
    if kb_id is None:
        return None
    return kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)


@contextmanager
def as_owner(context: Any, kb_id: str) -> Iterator[None]:
    from pheasant.services import fluid_cut
    from pheasant.services.errors import UnknownKnowledgeBase

    if not kb_scope.is_storage(kb_scope.lifecycle_row(context.state, kb_id)):
        yield
        return
    _, actor = fluid_cut.builder(context)
    if not context.state.rows(
        "SELECT 1 FROM composed_storage WHERE owner=? AND kb_id=?", (actor, kb_id)
    ):
        raise UnknownKnowledgeBase(kb_id)
    with kb_scope.bound_storage(kb_id):
        yield


@contextmanager
def for_answer(context: Any, request: Any, union: Any) -> Iterator[bool]:
    from pheasant.services import artifact_settings

    if union is None:
        yield True
        return
    if union.native or len(union.cuts) != 1 or union.cuts[0].kind != "composition":
        yield False
        return
    name = union.cuts[0].kb_id
    with opened(context, name):
        wanted = artifact_settings.current(context).auto_save
    if not (wanted if request.save is None else request.save):
        yield False
        return
    with opened(context, name, writing=True):
        yield True


def contents(context: Any, actor: str, name: str) -> tuple[str | None, list[str], list[dict]]:
    from pheasant.ingestion.content_types import MEMORY_ARTIFACT_TYPE
    from pheasant.security.identity import effective_principal
    from pheasant.services import inventory

    kb_id = held(context, actor, name)
    if kb_id is None:
        return None, [], []
    sources = kb_names.owned_source_names(context.state, kb_id, context.config.knowledge_base_id)
    rows = context.state.rows(
        "SELECT a.id,a.source_id,a.relative_path,a.sha256,a.acl FROM artifacts a "
        f"WHERE {inventory.ARTIFACT_SCOPE} AND a.source_id = ANY(?::text[])",
        (MEMORY_ARTIFACT_TYPE, sources),
    )
    admit = inventory.reader(context, effective_principal(None), None)
    documents = [
        {
            "id": row["id"],
            "origin": name,
            "source": row["source_id"],
            "path": row["relative_path"],
            "sha256": row["sha256"],
        }
        for row in (admit(rows) if admit is not None else rows)
    ]
    return kb_id, sources, documents


def retire(context: Any, actor: str, name: str) -> str | None:
    from pheasant.services import knowledge_bases as kbs

    kb_id = held(context, actor, name)
    if kb_id is None:
        return None
    now = kbs._now()
    after = kbs._iso(now + timedelta(hours=int(kbs._settings(context).purge_grace_hours)))
    kbs._set(context, kb_id, status="purge_scheduled", purge_after=after, archived_at=kbs._iso(now))
    kbs._pause_sources(context, kb_id, paused=True)
    return after


def purged(state: Any, kb_id: str) -> None:
    with state.conn:
        for table in (
            "artifact_outbox",
            "artifact_versions",
            "artifact_publications",
            "saved_artifacts",
        ):
            state.conn.execute(f"DELETE FROM {table} WHERE kb_id=?", (kb_id,))
