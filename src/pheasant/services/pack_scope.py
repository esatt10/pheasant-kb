from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Container, Iterable
from dataclasses import dataclass, field
from typing import Any

from pheasant.ingestion.content_types import MEMORY_ARTIFACT_TYPE
from pheasant.security.authorization import PermissionDenied, allowed, require_permission
from pheasant.services import ServiceContext, inventory, kb_scope, pack_approvals, portability
from pheasant.services.errors import PackPrivate, TaskNotShareable

NEEDS_APPROVAL = "ORIGIN_NEEDS_APPROVAL"
NOT_SHAREABLE = "ORIGIN_NOT_SHAREABLE"
PRIVATE = "PACK_PRIVATE"
ACL_UNMAPPED = "PACK_ACL_UNMAPPED"
HELD = "HELD_FOR_REVIEW"
UNSOURCED = "ORIGIN_NOT_INCLUDED"
_SAVED = re.compile(r"--([0-9a-f]{16,40})/")
_WIKI = re.compile(r"^wiki/([^/]+)/")
_LIMITED = ("private", "owner")


@dataclass
class Part:
    knowledge_base: str
    source: str
    type: str
    config: dict[str, Any]
    label: str | None = None
    allowed: bool = True


@dataclass
class Scope:
    kb_id: str
    name: str
    composed: bool
    documents: list[tuple[str, str, str]] = field(default_factory=list)
    parts: dict[str, Part] = field(default_factory=dict)
    left_out: list[dict[str, Any]] = field(default_factory=list)
    private: bool = False
    unavailable: tuple[str, ...] = ()

    def leave_out(
        self, code: str, reason: str, *, part: Part | None = None, documents: int | None = None
    ) -> None:
        self.left_out.append(
            {
                "code": code,
                "reason": reason,
                **({"source": part.source, "knowledge_base": part.knowledge_base} if part else {}),
                **({"documents": documents} if documents is not None else {}),
            }
        )


def _part(row: Any, kb_id: str, label: str | None) -> Part:
    return Part(
        kb_id,
        str(row["name"]),
        str(row["type"] or ""),
        portability._config(dict(row)),
        label,
    )


def _kb_name(context: ServiceContext, kb_id: str) -> str:
    return inventory._identity(context, kb_id)[0]


def _ordinary(context: ServiceContext, kb_id: str, sealed: bool) -> Scope:
    require_permission("sources.manage")
    scope = Scope(kb_id, _kb_name(context, kb_id), composed=False)
    row = kb_scope.lifecycle_row(context.state, kb_id)
    if row is not None and row.get("visibility") in _LIMITED:
        if not pack_approvals.is_owner(str(row.get("owner") or "").lower() or None):
            raise PackPrivate("Only its owner can export a private knowledge base")
        if not sealed:
            raise PackPrivate(
                "A private knowledge base leaves encrypted only: name who may open it with "
                "`recipients`"
            )
        scope.private = True
    elif row is not None:
        from pheasant.services.knowledge_bases import _require_manager

        _require_manager(row)
    for source in portability.source_rows(context, kb_id):
        scope.parts[str(source["name"])] = _part(source, kb_id, None)
    return scope


def _composed(context: ServiceContext, cut: Any, sealed: bool) -> tuple[Scope, list[dict]]:
    if cut.kind != "composition":
        raise TaskNotShareable(cut.kb_id)
    scope = Scope(cut.kb_id, cut.kb_id, composed=True, unavailable=tuple(cut.unavailable))
    documents = [
        {
            "id": str(doc["id"]),
            "source": str(place["source"]),
            "path": str(place["path"]),
            "origin": str(doc["origin"]),
            "sha256": place.get("sha256") or doc.get("sha256"),
        }
        for doc in cut.documents
        for place in (doc.get("permitted_paths") or [doc])
    ]
    for link in cut.links:
        scope.left_out.append(
            {
                "code": "SERVED_NOT_KEEPABLE",
                "reason": "it is served by someone else, so it cannot be passed on",
                "knowledge_base": link,
            }
        )
    origin_of = {doc["source"]: doc["origin"] for doc in documents}
    names = sorted(origin_of)
    clause, params = context.state.dialect.in_clause("name", names)
    for row in context.state.rows(
        f"SELECT name, type, config_json FROM sources WHERE {clause}", tuple(params)
    ):
        origin = origin_of[str(row["name"])]
        own = origin == cut.kb_id
        label = "Added here" if own else _kb_name(context, origin)
        part = _part(row, origin, label)
        scope.parts[part.source] = part
        count = sum(1 for d in documents if d["source"] == part.source)
        if own and not sealed:
            part.allowed = False
            scope.leave_out(
                PRIVATE,
                "only you can see what was added here, so it leaves encrypted only",
                part=part,
                documents=count,
            )
            continue
        held = kb_scope.lifecycle_row(context.state, origin) or {}
        if not own and held.get("visibility") in _LIMITED:
            mine = pack_approvals.is_owner(str(held.get("owner") or "").lower() or None)
            if not mine or not sealed:
                part.allowed = False
                scope.leave_out(
                    PRIVATE,
                    "it is private: only its owner can send it, encrypted",
                    part=part,
                    documents=count,
                )
    return scope, documents


def _apply_rules(
    context: ServiceContext,
    scope: Scope,
    counts: dict[str, int],
    audience: list[str],
    way: str = portability.PACK,
) -> None:
    for part in scope.parts.values():
        if not part.allowed:
            continue
        rule = portability.rule_for(
            {"name": part.source, "type": part.type, "config": part.config}, way
        )
        count = counts.get(part.source, 0)
        if not rule.allowed:
            part.allowed = False
            code = NEEDS_APPROVAL if rule.changeable else NOT_SHAREABLE
            scope.leave_out(code, rule.reason, part=part, documents=count)
            continue
        if not scope.composed or part.knowledge_base == scope.kb_id:
            continue
        owner = pack_approvals.part_owner(context, part.source, part.knowledge_base)
        if pack_approvals.owns_part(owner):
            continue
        status = pack_approvals.decided(context, scope.kb_id, part.source, audience)
        if status == "agreed":
            continue
        part.allowed = False
        scope.leave_out(NEEDS_APPROVAL, _waiting(status), part=part, documents=count)
        scope.left_out[-1].update(owner=owner or "an Admin", request=status)


def _waiting(status: str) -> str:
    return {
        "declined": "its owner said no",
        "waiting": "its owner has been asked and has not answered",
    }.get(status, "its owner has not agreed to share it with this audience")


def _candidates(context: ServiceContext, sources: Iterable[str]) -> list[dict[str, Any]]:
    clause, params = context.state.dialect.in_clause("a.source_id", sorted(sources))
    return [
        {"id": row["id"], "source": row["source_id"], "path": row["relative_path"]}
        for row in context.state.rows(
            "SELECT a.id, a.source_id, a.relative_path FROM artifacts a "
            f"WHERE {inventory.ARTIFACT_SCOPE} AND {clause} ORDER BY a.source_id, a.relative_path",
            (MEMORY_ARTIFACT_TYPE, *params),
        )
    ]


def _same_document(candidate: dict[str, Any]) -> Any:
    if not candidate.get("sha256"):
        return (candidate["source"], candidate["path"])
    return (candidate["sha256"], candidate["path"].rsplit("/", 1)[-1])


def _facts(context: ServiceContext, ids: list[str]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 1000):
        clause, params = context.state.dialect.in_clause("id", ids[start : start + 1000])
        for row in context.state.rows(
            f"SELECT id, acl, private_owner FROM artifacts WHERE {clause}", tuple(params)
        ):
            found[str(row["id"])] = dict(row)
    return found


def restricted(acl: Any) -> bool:
    if not acl:
        return False
    try:
        return not json.loads(acl).get("public")
    except (AttributeError, TypeError, ValueError):
        return True


def resolve(
    context: ServiceContext,
    knowledge_base: str | None,
    *,
    audience: list[str],
    sealed: bool,
    keep_access_lists: bool = False,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
    way: str = portability.PACK,
) -> Scope:
    from pheasant.services import fluid_cut

    if fluid_cut.is_task_name(str(knowledge_base or "")):
        raise TaskNotShareable(str(knowledge_base))
    cut = fluid_cut.cut_for(context, knowledge_base)
    if cut is not None:
        if not allowed("knowledge.use"):
            raise PermissionDenied("knowledge.use")
        scope, candidates = _composed(context, cut, sealed)
    else:
        scope = _ordinary(context, context.knowledge_base(knowledge_base), sealed)
        candidates = _candidates(context, scope.parts)
    counts: dict[str, int] = defaultdict(int)
    for candidate in candidates:
        counts[candidate["source"]] += 1
    _apply_rules(context, scope, counts, audience, way)
    facts = _facts(context, [str(c["id"]) for c in candidates])
    admit = inventory.reader(context, principal, principal_groups)
    if admit is not None:
        readable = {str(row["id"]) for row in admit(list(facts.values()))}
    else:
        readable = set(facts)
    chosen: dict[Any, tuple[str, str, str]] = {}
    private: dict[str, set[Any]] = defaultdict(set)
    listed: dict[str, set[Any]] = defaultdict(set)
    for candidate in sorted(candidates, key=lambda c: (c["source"], c["path"])):
        source, group = candidate["source"], _same_document(candidate)
        fact = facts.get(str(candidate["id"]))
        part = scope.parts.get(source)
        if fact is None or part is None or not part.allowed:
            continue
        if group in chosen and chosen[group][0] != source:
            continue
        if str(candidate["id"]) not in readable:
            continue
        hidden = bool(fact.get("private_owner"))
        own = scope.private or part.knowledge_base == scope.kb_id and scope.composed
        if hidden and not own and not _own_private_part(context, scope, part, sealed):
            private[source].add(group)
            continue
        if restricted(fact.get("acl")) and not keep_access_lists:
            listed[source].add(group)
            continue
        taken = (source, candidate["path"], str(candidate["id"]))
        chosen.setdefault(group, taken)
        scope.documents.append(taken)
    scope.documents.sort()
    for held, code, reason in (
        (private, PRIVATE, "they are private to one person"),
        (
            listed,
            ACL_UNMAPPED,
            "only named people may read them, and those names mean nothing outside this directory",
        ),
    ):
        for source, groups in sorted(held.items()):
            remaining = len(groups - set(chosen))
            if remaining:
                scope.leave_out(code, reason, part=scope.parts[source], documents=remaining)
    if not scope.composed and not scope.private:
        _note_unseen_private(context, scope, private)
    return scope


def _own_private_part(context: ServiceContext, scope: Scope, part: Part, sealed: bool) -> bool:
    if not scope.composed or not sealed:
        return False
    held = kb_scope.lifecycle_row(context.state, part.knowledge_base) or {}
    return held.get("visibility") in _LIMITED


def _note_unseen_private(context: ServiceContext, scope: Scope, seen: dict[str, Any]) -> None:
    from pheasant.persistence import private_scope

    try:
        marks = private_scope.marks(context.state)
    except Exception:  # noqa: BLE001 - a store without private scopes hides nothing
        return
    if any(str(m.get("source_id")) in scope.parts for m in marks) and not seen:
        scope.leave_out(PRIVATE, "some documents here are private to their owner")


def _saved_rows(state: Any, source: str, path: str) -> list[Any]:
    page = _WIKI.search(path)
    if page:
        return state.rows(
            "SELECT a.payload_json FROM saved_artifacts a JOIN wiki_pages w ON w.artifact_id=a.id "
            "WHERE w.source_id=? AND w.slug=?",
            (source, page.group(1)),
        )
    found = _SAVED.search(path)
    if not found:
        return []
    return state.rows("SELECT payload_json FROM saved_artifacts WHERE id=?", (found.group(1),))


def sources_leave(state: Any, source: str, path: str, leaving: Container[tuple[str, str]]) -> bool:
    from pheasant.services import served_evidence

    rows = _saved_rows(state, source, path)
    if not rows:
        return False
    payload = json.loads(rows[0]["payload_json"] or "{}")
    if served_evidence.names(payload):
        return False
    for citation in payload.get("citations") or []:
        cited = (str(citation.get("source") or ""), str(citation.get("path") or ""))
        if cited in leaving:
            continue
        if citation.get("type") == "web_page" and portability.public_address(citation.get("url")):
            continue
        return False
    return True


def is_saved(path: str) -> bool:
    return _SAVED.search(path) is not None or is_wiki(path)


def is_wiki(path: str) -> bool:
    return _WIKI.search(path) is not None


def is_wiki_page(source: str, path: str) -> bool:
    from pheasant.services.artifact_scope import is_artifacts_source

    return is_artifacts_source(source) and is_wiki(path)
