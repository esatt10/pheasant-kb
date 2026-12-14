"""Who added, keeps and answers for each document: the stewardship half of Team ready.

The records are written by the sync (``sync/provenance.py``): one stewardship
row per document (who added it, who last synced it and how, and what the
system of origin says about its owner), one append-only contribution per
version, and a *suggested* steward when one origin owner holds most of a
source. This module reads them and lets a source's owner (or an Admin)
confirm or dismiss a suggestion.

A steward is who a source's questions, gaps and stale documents are routed to,
like a source's owner. Confirming one grants nothing: access is still the
document's sharing and the person's role.
"""

from __future__ import annotations

import json
from typing import Any

from pheasant.registry import source_owners
from pheasant.security.authorization import PermissionDenied, allowed, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import DocumentNotFound, InvalidRequest, SourceNotFound
from pheasant.services.stewardship_errors import UnknownStewardSuggestion
from pheasant.sync import provenance

MAX_CONTRIBUTIONS = 50
MAX_ORIGIN_OWNERS = 10
STATUSES = ("suggested", "confirmed", "dismissed")
DECISIONS = {"confirm": "confirmed", "dismiss": "dismissed"}


def _source(context: ServiceContext, name: str, knowledge_base: str | None) -> str:
    row = context.state.get_source(name) if name else None
    if not row or str(row.get("name") or "").startswith("__"):
        raise SourceNotFound(name)
    kb_scope.require_source(context, context.knowledge_base(knowledge_base), str(row["name"]))
    return str(row["name"])


def _origin(raw: Any) -> dict[str, Any]:
    try:
        found = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _suggestion(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "scope_kind": row["scope_kind"],
        "scope": row["scope"],
        "steward": row["steward"],
        "basis": row["basis"],
        "confidence": float(row["confidence"]) if row["confidence"] is not None else None,
        "status": row["status"],
        "suggested_at": row["suggested_at"],
        "decided_by": row["decided_by"],
        "decided_at": row["decided_at"],
    }


def _stewards(context: ServiceContext, source_name: str) -> list[dict[str, Any]]:
    rows = context.state.rows(
        """SELECT * FROM steward_suggestions WHERE scope_kind='source' AND scope=?
           ORDER BY CASE status WHEN 'confirmed' THEN 0 WHEN 'suggested' THEN 1 ELSE 2 END,
             confidence DESC, id""",
        (source_name,),
    )
    return [_suggestion(row) for row in rows]


def document(
    context: ServiceContext,
    source_name: str,
    relative_path: str,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    """One document's stewardship row and its newest contributions.

    The document must be one the caller may open: under ACL enforcement a
    document they cannot read is answered as unknown, so its existence and
    its owner's name do not leak.
    """

    require_permission("knowledge.use")
    name = _source(context, source_name, knowledge_base)
    path = str(relative_path or "").strip().lstrip("/")
    if not path:
        raise InvalidRequest("name a document by its path within the source")
    from pheasant.services.inventory import reader

    found = context.state.rows(
        "SELECT a.id, a.acl FROM artifacts a WHERE a.source_id=? AND a.relative_path=?",
        (name, path),
    )
    admit = reader(context, principal, principal_groups)
    if admit is not None:
        found = admit(found)
    if not found:
        raise DocumentNotFound(f"{name}/{path}")
    return {
        "knowledge_base": context.knowledge_base(knowledge_base),
        "source": name,
        "path": path,
        **block(context, name, path),
        "stewards": [s for s in _stewards(context, name) if s["status"] == "confirmed"],
    }


def block(context: ServiceContext, source_name: str, relative_path: str) -> dict[str, Any]:
    """``stewardship`` and ``contributions`` for a document, as describe_document carries them."""

    rows = context.state.rows(
        "SELECT * FROM document_stewardship WHERE source_name=? AND relative_path=?",
        (source_name, relative_path),
    )
    stewardship = None
    if rows:
        row = rows[0]
        stewardship = {
            "added_by": row["added_by"],
            "added_via": row["added_via"],
            "added_at": row["added_at"],
            "last_synced_by": row["last_synced_by"],
            "last_synced_via": row["last_synced_via"],
            "last_synced_at": row["last_synced_at"],
            "origin_owner": row["origin_owner"],
            "origin_url": row["origin_url"],
            "origin": _origin(row["origin_json"]),
        }
    contributions = [
        {
            "action": row["action"],
            "actor": row["actor"],
            "via": row["via"],
            "at": row["at"],
            "content_sha256": row["content_sha256"],
        }
        for row in context.state.rows(
            """SELECT action, actor, via, at, content_sha256 FROM document_contributions
               WHERE source_name=? AND relative_path=? ORDER BY at DESC, id LIMIT ?""",
            (source_name, relative_path, MAX_CONTRIBUTIONS),
        )
    ]
    return {"stewardship": stewardship, "contributions": contributions}


def source_summary(context: ServiceContext, source_name: str) -> dict[str, Any]:
    """Counts and the leading origin owners for one source: one aggregate."""

    rows = context.state.rows(
        """SELECT origin_owner, added_via, COUNT(*) AS n FROM document_stewardship
           WHERE source_name=? GROUP BY origin_owner, added_via""",
        (source_name,),
    )
    owners: dict[str, int] = {}
    via: dict[str, int] = {}
    total = 0
    for row in rows:
        n = int(row["n"])
        total += n
        if row["origin_owner"]:
            owners[str(row["origin_owner"])] = owners.get(str(row["origin_owner"]), 0) + n
        key = str(row["added_via"] or "unknown")
        via[key] = via.get(key, 0) + n
    held = int(
        context.state.rows("SELECT COUNT(*) AS n FROM artifacts WHERE source_id=?", (source_name,))[
            0
        ]["n"]
    )
    leading = sorted(owners.items(), key=lambda pair: (-pair[1], pair[0]))[:MAX_ORIGIN_OWNERS]
    return {
        "documents_attributed": total,
        "documents_unattributed": max(held - total, 0),
        "added_via": via,
        "origin_owners": [{"owner": owner, "documents": n} for owner, n in leading],
        "stewards": _stewards(context, source_name),
    }


def describe_source(
    context: ServiceContext, source_name: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    require_permission("knowledge.use")
    name = _source(context, source_name, knowledge_base)
    owner = source_owners.get(context.state, name)
    return {
        "knowledge_base": context.knowledge_base(knowledge_base),
        "source": name,
        "owner": owner["owner"] if owner else None,
        **source_summary(context, name),
    }


def list_suggestions(
    context: ServiceContext,
    status: str | None = "suggested",
    source_name: str | None = None,
    knowledge_base: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if status and status not in STATUSES:
        raise InvalidRequest(f"status is one of {', '.join(STATUSES)}")
    kb = context.knowledge_base(knowledge_base)
    clauses, params = ["knowledge_base=?"], [kb]
    if status:
        clauses.append("status=?")
        params.append(status)
    if source_name:
        clauses.append("scope_kind='source' AND scope=?")
        params.append(_source(context, source_name, knowledge_base))
    rows = context.state.rows(
        f"""SELECT * FROM steward_suggestions WHERE {" AND ".join(clauses)}
            ORDER BY suggested_at DESC, id LIMIT ?""",
        (*params, max(1, min(int(limit), 500))),
    )
    visible = [
        row
        for row in rows
        if row["scope_kind"] != "source"
        or kb_scope.visible_rows(context, kb, [{"s": row["scope"]}], key="s")
    ]
    return {"knowledge_base": kb, "suggestions": [_suggestion(row) for row in visible]}


def decide(
    context: ServiceContext,
    suggestion_id: str,
    action: str,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    """Confirm or dismiss a suggested steward.

    The source's owner decides; an Admin may decide any. Deciding twice the
    same way is a no-op that answers the same; a decided suggestion can be
    changed by deciding the other way.
    """

    require_permission("sources.manage")
    wanted = DECISIONS.get(str(action or "").lower())
    if wanted is None:
        raise InvalidRequest("action is confirm or dismiss")
    kb = context.knowledge_base(knowledge_base)
    rows = context.state.rows(
        "SELECT * FROM steward_suggestions WHERE id=? AND knowledge_base=?", (suggestion_id, kb)
    )
    if not rows:
        raise UnknownStewardSuggestion(suggestion_id)
    row = rows[0]
    if row["scope_kind"] == "source":
        _source(context, str(row["scope"]), knowledge_base)
    identity = current_identity()
    actor = identity.principal if identity is not None and identity.principal else None
    owner = source_owners.get(context.state, str(row["scope"]))
    is_owner = bool(owner and actor and str(owner["owner"]).lower() == actor.lower())
    if owner and not is_owner and not allowed("security.manage"):
        raise PermissionDenied("security.manage")
    if row["status"] == wanted:
        return {"knowledge_base": kb, "suggestion": _suggestion(row), "changed": False}
    now = provenance._now()
    context.state.execute(
        """UPDATE steward_suggestions SET status=?, decided_by=?, decided_at=?, updated_at=?
           WHERE id=? AND status=?""",
        (wanted, actor or "local", now, now, suggestion_id, row["status"]),
    )
    provenance.record(
        context.state,
        kb,
        str(row["scope"]),
        "",
        f"steward_{wanted}",
        actor=actor or "local",
        via="stewardship",
        details={"steward": row["steward"], "suggestion": suggestion_id},
        key=now,
    )
    audit.record(
        context.state,
        f"source.steward_{wanted}",
        "source",
        str(row["scope"]),
        knowledge_base=kb,
        details={"steward": row["steward"], "suggestion": suggestion_id},
    )
    fresh = context.state.rows("SELECT * FROM steward_suggestions WHERE id=?", (suggestion_id,))
    return {"knowledge_base": kb, "suggestion": _suggestion(fresh[0]), "changed": True}
