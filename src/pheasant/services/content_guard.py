"""The sensitive content guard: its policy, its findings, and what a person decides.

``security/content_guard.py`` holds the detectors and the policy; the sync
(``sync/content_guard_pass.py``) and the submission path
(``services/ingestion.submit``) act on them. This module is the one
implementation both transports call:

* :func:`describe_policy` / :func:`update_policy` -- the ``content_guard``
  ``region_settings`` section, a workspace default and each pooled knowledge
  base's own ``enabled``, ``actions``, ``custom_patterns`` and ``disabled``.
  ``business_contact_exception`` (the GTM exception) is workspace-wide.
  Every change is an audit event, and switching a detector or a category off,
  or the exception either way, is an audit event of its own.
* :func:`list_findings` -- what the guard found, per document, never a value:
  a detector, a category, a line, a count, and a salted hash.
* :func:`resolve` -- ``release`` a held document (it is indexed masked),
  ``dismiss`` a finding, or ``erase`` the document (removed and kept out of
  every sync, as ``archive_documents`` does), each returning a receipt.
* :func:`scan_indexed` -- record findings for documents indexed before the
  guard was on, from their stored text, without changing them. A ``full``
  sync masks them.
"""

from __future__ import annotations

import logging
from typing import Any

from pheasant.persistence import guard_tables
from pheasant.registry.kb_names import local_name, owner_of
from pheasant.security import content_guard
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, audit
from pheasant.services.errors import DocumentNotFound, InvalidRequest, SourceNotFound

logger = logging.getLogger(__name__)

SECTION = content_guard.SECTION
RESOLVE_ACTIONS = ("release", "dismiss", "erase")
STATUSES = ("open", "released", "dismissed", "erased", "all")
#: Documents read per :func:`scan_indexed` call.
SCAN_BATCH = 500


# ------------------------------------------------------------------ policy


def _kb(context: ServiceContext, knowledge_base: str | None) -> str:
    return context.knowledge_base(knowledge_base)


def policy_for(context: ServiceContext, knowledge_base: str | None = None) -> content_guard.Policy:
    """The policy in force for a knowledge base (config, workspace row, its own)."""

    base = content_guard.config_policy(context.config)
    return content_guard.resolve(
        context.state, context.config.knowledge_base_id, _kb(context, knowledge_base), base
    )


def _status_counts(context: ServiceContext, kb_id: str) -> dict[str, int]:
    try:
        rows = context.state.rows(
            "SELECT status, COUNT(DISTINCT source_id || '/' || relative_path) AS n "
            "FROM guard_findings WHERE kb_id=? GROUP BY status",
            (kb_id,),
        )
    except Exception:  # noqa: BLE001 - a store without the tables has found nothing
        return {}
    return {str(dict(r)["status"]): int(dict(r)["n"] or 0) for r in rows}


def describe_policy(context: ServiceContext, knowledge_base: str | None = None) -> dict[str, Any]:
    """The guard's policy for a knowledge base, where each value came from, and counts."""

    require_permission("knowledge.use")
    from pheasant.services import setting_scopes

    policy = policy_for(context, knowledge_base)
    overlay, meta = setting_scopes.read(context, SECTION, content_guard.CHANGEABLE, knowledge_base)
    kb_id = _kb(context, knowledge_base)
    return {
        **policy.as_dict(),
        "categories": {
            category: {
                "action": policy.action(category),
                "detectors": [d.name for d in content_guard.DETECTORS if d.category == category],
                "can_allow": category not in content_guard.NEVER_ALLOWED,
            }
            for category in content_guard.CATEGORIES
        },
        "actions_available": list(content_guard.ACTIONS),
        "detectors": [
            {
                "name": d.name,
                "category": d.category,
                "severity": content_guard.SEVERITY.get(d.category, "low"),
                "enabled": d.name not in policy.disabled,
            }
            for d in content_guard.DETECTORS
        ],
        "exception": {
            "name": content_guard.GTM_EXCEPTION,
            "enabled": policy.business_contact_exception,
            "applies_to": "GTM company research sources",
            "allows": sorted(content_guard.EXCEPTION_CATEGORIES),
            "keeps": "company emails (not free-mail addresses) and phone numbers; office "
            "addresses, locations, named contacts and careers or press pages are not "
            "treated as sensitive anywhere, so research keeps them too",
            "never_allows": sorted(content_guard.NEVER_ALLOWED),
        },
        "changed": sorted(overlay),
        **meta,
        "documents": _status_counts(context, kb_id),
    }


def _coerce(changes: dict[str, Any]) -> dict[str, Any]:
    coerced: dict[str, Any] = {}
    for name, value in changes.items():
        if value is None:
            coerced[name] = None
            continue
        try:
            if name == "actions":
                value = content_guard.validate_actions(value)
            elif name == "custom_patterns":
                value = content_guard.validate_patterns(value)
            elif name == "disabled":
                if isinstance(value, str):
                    value = [value]
                if not isinstance(value, (list, tuple)):
                    raise ValueError("disabled must be a list of detector names")
                known = {d.name for d in content_guard.DETECTORS}
                unknown = sorted({str(v) for v in value} - known)
                if unknown:
                    raise ValueError(
                        f"unknown detector(s): {', '.join(unknown)}; "
                        f"known: {', '.join(sorted(known))}"
                    )
                value = sorted({str(v) for v in value})
            elif name in {"enabled", "business_contact_exception"}:
                if not isinstance(value, bool):
                    raise ValueError(f"{name} must be true or false")
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc
        coerced[name] = value
    return coerced


def update_policy(
    context: ServiceContext,
    changes: dict[str, Any],
    actor: str | None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    """Change the guard's policy for every replica; what is now in force."""

    require_permission("settings.manage")
    from pheasant.services import setting_scopes

    changes, scope = setting_scopes.split_scope(changes)
    if not isinstance(changes, dict) or not changes:
        raise InvalidRequest(
            "name a content guard setting to change: " + ", ".join(content_guard.CHANGEABLE)
        )
    unknown = sorted(set(changes) - set(content_guard.CHANGEABLE))
    if unknown:
        raise InvalidRequest(
            f"unknown content guard setting(s): {', '.join(unknown)}; "
            f"known: {', '.join(content_guard.CHANGEABLE)}"
        )
    coerced = _coerce(changes)
    before = policy_for(context, knowledge_base)
    configured = context.config.knowledge_base_id
    base = content_guard.config_policy(context.config)
    defaults = base.as_dict()
    where = setting_scopes.target(
        context, SECTION, content_guard.CHANGEABLE, defaults, knowledge_base, scope, coerced
    )
    if "actions" in coerced and coerced["actions"] is not None:
        # Store only the categories that differ from what this row inherits,
        # so a workspace change still reaches a knowledge base that set others.
        inherited = (
            content_guard.resolve(context.state, configured, configured, base)
            if where.override
            else base
        )
        merged = {**(where.data.get("actions") or {}), **coerced["actions"]}
        coerced["actions"] = {c: a for c, a in merged.items() if inherited.action(c) != a} or None
    overlay = setting_scopes.apply(where, coerced)
    setting_scopes.store(context, where, SECTION, overlay, actor)
    after = policy_for(context, knowledge_base)
    kb_id = where.kb_id
    audit.record(
        context.state,
        "content_guard.policy_changed",
        "settings",
        SECTION,
        knowledge_base=kb_id,
        details={
            "changes": sorted(changes),
            "scope": "knowledge_base" if where.override else "workspace",
        },
        actor=actor,
    )
    weakened = _weakened(before, after)
    if weakened:
        audit.record(
            context.state,
            "content_guard.weakened",
            "settings",
            SECTION,
            knowledge_base=kb_id,
            details=weakened,
            actor=actor,
        )
    if before.business_contact_exception != after.business_contact_exception:
        audit.record(
            context.state,
            "content_guard.exception_changed",
            "settings",
            content_guard.GTM_EXCEPTION,
            knowledge_base=kb_id,
            details={"enabled": after.business_contact_exception},
            actor=actor,
        )
    return describe_policy(context, knowledge_base)


def _weakened(before: content_guard.Policy, after: content_guard.Policy) -> dict[str, Any]:
    """What a change switched off: the guard, a detector, or a category to allow."""

    out: dict[str, Any] = {}
    if before.enabled and not after.enabled:
        out["guard"] = "off"
    off = sorted(set(after.disabled) - set(before.disabled))
    if off:
        out["detectors_off"] = off
    allowed = sorted(
        c
        for c in content_guard.CATEGORIES
        if after.action(c) == "allow" and before.action(c) != "allow"
    )
    if allowed:
        out["categories_allowed"] = allowed
    return out


# ---------------------------------------------------------------- findings


def _require_tables(context: ServiceContext) -> None:
    try:
        context.state.rows("SELECT 1 FROM guard_findings LIMIT 1")
    except Exception as exc:  # noqa: BLE001
        raise InvalidRequest("this region's store has no content guard tables yet") from exc


def list_findings(
    context: ServiceContext,
    *,
    knowledge_base: str | None = None,
    source_name: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    status: str = "open",
    exception: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """What the guard found, one entry per document, with no value in it."""

    require_permission("settings.manage")
    _require_tables(context)
    status = (status or "open").strip().lower()
    if status not in STATUSES:
        raise InvalidRequest(f"status must be one of {', '.join(STATUSES)}")
    if category and category not in content_guard.CATEGORIES:
        raise InvalidRequest(f"category must be one of {', '.join(content_guard.CATEGORIES)}")
    if severity and severity not in set(content_guard.SEVERITY.values()):
        raise InvalidRequest(
            f"severity must be one of {', '.join(sorted(set(content_guard.SEVERITY.values())))}"
        )
    kb_id = _kb(context, knowledge_base)
    source_id = _source_id(context, kb_id, source_name) if source_name else None
    rows = guard_tables.finding_rows(
        context.state,
        kb_id,
        source_id=source_id,
        category=category,
        severity=severity,
        status=None if status == "all" else status,
        exception=exception,
    )
    documents: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["source_id"]), str(row["relative_path"]))
        doc = documents.get(key)
        if doc is None:
            doc = documents[key] = {
                "source": local_name(key[0]),
                "relative_path": key[1],
                "artifact_id": row.get("artifact_id"),
                "outcome": row.get("outcome"),
                "status": row.get("status"),
                "severity": row.get("severity"),
                "last_seen_at": row.get("last_seen_at"),
                "findings": [],
            }
        if _rank(row.get("severity")) > _rank(doc.get("severity")):
            doc["severity"] = row.get("severity")
        doc["findings"].append(
            {
                "detector": row.get("detector"),
                "category": row.get("category"),
                "severity": row.get("severity"),
                "action": row.get("action"),
                "exception": row.get("exception"),
                "line": row.get("first_line"),
                "occurrences": int(row.get("occurrences") or 1),
                "value_hash": str(row.get("value_hash") or "")[:16],
            }
        )
    ordered = sorted(
        documents.values(),
        key=lambda d: (-_rank(d.get("severity")), d["source"], d["relative_path"]),
    )
    limit = max(1, min(int(limit or 50), 500))
    offset = max(0, int(offset or 0))
    page = ordered[offset : offset + limit]
    for doc in page:
        doc["meaning"] = _meaning(doc.get("outcome"), doc["findings"])
    return {
        "knowledge_base": kb_id,
        "status": status,
        "total": len(ordered),
        "offset": offset,
        "documents": page,
        "next_offset": offset + limit if offset + limit < len(ordered) else None,
        "values_stored": False,
    }


_RANKS = {"low": 1, "medium": 2, "high": 3}


def _rank(severity: Any) -> int:
    return _RANKS.get(str(severity or ""), 0)


def _meaning(outcome: Any, findings: list[dict[str, Any]] | None = None) -> str:
    """What happened to a document, in words that match what was done.

    A finding kept under the business-contact exception was indexed as it
    stands, so a document whose findings were all kept is not "masked"; one
    with both says both.
    """

    if str(outcome or "") in ("index", "released") and findings:
        kept = [f for f in findings if f.get("exception")]
        masked = [f for f in findings if not f.get("exception") and f.get("action") == "mask"]
        released = "released by a person; " if outcome == "released" else ""
        if kept and not masked:
            return released + "indexed; contact details kept under the business contact exception"
        if kept:
            return (
                released + "indexed with sensitive values masked; contact details kept under "
                "the business contact exception"
            )
        if not masked:
            return released + "indexed; details recorded, nothing masked"
    return {
        "index": "indexed with sensitive values masked",
        "released": "released by a person; indexed with sensitive values masked",
        "hold": "held out of search, answers and the graph until someone decides",
        "block": "kept out of the index by policy",
        "indexed_unmasked": "found in text indexed before the guard was on; a full sync masks it",
    }.get(str(outcome or ""), "recorded")


def _source_id(context: ServiceContext, kb_id: str, source_name: str) -> str:
    from pheasant.registry.kb_names import qualify

    name = qualify(kb_id, source_name, context.config.knowledge_base_id)
    row = context.state.get_source(name)
    if not row:
        raise SourceNotFound(source_name)
    if owner_of(str(row.get("name") or name), context.config.knowledge_base_id) != kb_id:
        raise SourceNotFound(source_name)
    return str(row.get("name") or name)


# ----------------------------------------------------------------- resolve


def resolve(
    context: ServiceContext,
    *,
    source_name: str,
    relative_path: str,
    action: str,
    knowledge_base: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Release, dismiss or erase one flagged document; a receipt of what was done."""

    action = (action or "").strip().lower()
    if action not in RESOLVE_ACTIONS:
        raise InvalidRequest(f"action must be one of {', '.join(RESOLVE_ACTIONS)}")
    require_permission("sources.manage" if action == "erase" else "settings.manage")
    _require_tables(context)
    kb_id = _kb(context, knowledge_base)
    source_id = _source_id(context, kb_id, source_name)
    rows = guard_tables.document_rows(context.state, kb_id, source_id, relative_path)
    if not rows:
        raise DocumentNotFound(f"{source_name}/{relative_path} (no content guard findings)")
    first = rows[0]
    outcome = str(first.get("outcome") or "")
    receipt: dict[str, Any] = {
        "action": action,
        "knowledge_base": kb_id,
        "source": local_name(source_id),
        "relative_path": relative_path,
        "findings": len(rows),
    }
    if action == "release":
        if outcome not in {"hold", "block"}:
            raise InvalidRequest(
                "only a held document can be released; this one is "
                f"{_meaning(outcome)}, so dismiss or erase it"
            )
        guard_tables.record_decision(
            context.state,
            kb_id,
            source_id=source_id,
            relative_path=relative_path,
            sha256=str(first.get("sha256") or ""),
            decision="release",
            note=note,
            actor=actor,
        )
        guard_tables.set_status(
            context.state,
            kb_id,
            source_id=source_id,
            relative_path=relative_path,
            status="released",
        )
        receipt["sync"] = _start_sync(context, source_id)
        receipt["result"] = "released: indexed masked by the next sync"
    elif action == "dismiss":
        guard_tables.set_status(
            context.state,
            kb_id,
            source_id=source_id,
            relative_path=relative_path,
            status="dismissed",
        )
        receipt["result"] = "dismissed: kept as it is"
    else:
        receipt.update(_erase(context, kb_id, source_id, relative_path, first, actor))
    audit.record(
        context.state,
        f"content_guard.{action}",
        "document",
        f"{source_id}/{relative_path}",
        knowledge_base=kb_id,
        details={"findings": len(rows), "outcome": outcome, "note": note},
        actor=actor,
    )
    return receipt


def _start_sync(context: ServiceContext, source_id: str) -> dict[str, Any]:
    from pheasant.services.archive import _indexing

    try:
        indexing = _indexing(context)
        started = indexing.start_sync(source_id)
    except Exception as exc:  # noqa: BLE001 - the decision stands; the next sync applies it
        logger.warning("content guard: could not start a sync of %s: %s", source_id, exc)
        return {"started": False, "reason": str(exc)}
    return started if isinstance(started, dict) else {"started": True}


def _erase(
    context: ServiceContext,
    kb_id: str,
    source_id: str,
    relative_path: str,
    first: dict[str, Any],
    actor: str | None,
) -> dict[str, Any]:
    """Remove a document and keep it out of every sync, indexed or held."""

    from pheasant.services import archive

    indexed = context.state.rows(
        "SELECT id FROM artifacts WHERE source_id=? AND relative_path=? LIMIT 1",
        (source_id, relative_path),
    )
    if indexed:
        result = archive.archive_documents(
            context,
            archive.ArchiveRequest(
                documents=[f"{local_name(source_id)}/{relative_path}"],
                knowledge_base=kb_id,
                source_name=local_name(source_id),
                actor=actor,
            ),
        )
    else:
        # Held, so never indexed: nothing to remove but the next read.
        from datetime import UTC, datetime

        from pheasant.persistence import archive as archive_rows

        kind = "removed" if archive._is_upload(context, source_id) else "archived"
        archive_rows.add(
            context.state,
            source_id=source_id,
            relative_path=relative_path,
            artifact_id=str(first.get("artifact_id") or ""),
            kind=kind,
            now=datetime.now(UTC).isoformat(),
            archived_by=actor,
            acl=None,
        )
        result = {"archived": [{"relative_path": relative_path, "kind": kind}], "held": True}
    dropped = guard_tables.drop_document(context.state, kb_id, source_id, relative_path)
    return {
        "result": "erased: removed and kept out of every sync",
        "erase": result,
        "findings_dropped": dropped,
    }


# -------------------------------------------------------------------- scan


def _exception_for(source_type: str | None) -> str | None:
    from pheasant.sync.connector_registry import get_connector_class

    try:
        cls = get_connector_class(str(source_type or ""))
    except Exception:  # noqa: BLE001
        return None
    return getattr(cls, "content_guard_exception", None) if cls else None


def scan_indexed(
    context: ServiceContext,
    *,
    knowledge_base: str | None = None,
    source_name: str | None = None,
    offset: int = 0,
    limit: int = SCAN_BATCH,
) -> dict[str, Any]:
    """Record findings in documents already indexed, from their stored text.

    Changes nothing in the index: a document indexed before the guard was on
    keeps its text until a ``full`` sync re-reads it under the policy. Pages
    through the knowledge base ``limit`` documents at a time.
    """

    require_permission("settings.manage")
    _require_tables(context)
    kb_id = _kb(context, knowledge_base)
    policy = policy_for(context, kb_id)
    if not policy.enabled:
        raise InvalidRequest("the content guard is off for this knowledge base")
    configured = context.config.knowledge_base_id
    sources = [
        dict(r)
        for r in context.state.rows("SELECT name, type FROM sources")
        if owner_of(str(dict(r)["name"]), configured) == kb_id
    ]
    if source_name:
        wanted = _source_id(context, kb_id, source_name)
        sources = [s for s in sources if s["name"] == wanted]
    names = [s["name"] for s in sources]
    if not names:
        return {"knowledge_base": kb_id, "scanned": 0, "flagged": 0, "next_offset": None}
    types = {s["name"]: s.get("type") for s in sources}
    limit = max(1, min(int(limit or SCAN_BATCH), 2000))
    offset = max(0, int(offset or 0))
    clause, params = context.state.dialect.in_clause("source_id", names)
    docs = context.state.rows(
        f"SELECT id, source_id, relative_path, sha256 FROM artifacts WHERE {clause} "
        "ORDER BY source_id, relative_path LIMIT ? OFFSET ?",
        (*params, limit + 1, offset),
    )
    more = len(docs) > limit
    docs = [dict(d) for d in docs[:limit]]
    salt = guard_tables.salt(context.state)
    scanners: dict[str, content_guard.Scanner] = {}
    flagged = 0
    for doc in docs:
        source_id = str(doc["source_id"])
        scanner = scanners.get(source_id)
        if scanner is None:
            scanner = scanners[source_id] = content_guard.Scanner(
                policy, salt=salt, exception=_exception_for(types.get(source_id))
            )
        chunks = context.state.rows(
            "SELECT text, start_line FROM chunks WHERE artifact_id=? ORDER BY chunk_index",
            (doc["id"],),
        )
        found: dict[str, content_guard.Finding] = {}
        masked = 0
        for chunk in chunks:
            row = dict(chunk)
            _text, n, _acts = scanner._scan_text(  # noqa: SLF001 - same module family
                str(row.get("text") or ""), row.get("start_line"), found
            )
            masked += n
        if not found:
            continue
        existing = guard_tables.document_rows(
            context.state, kb_id, source_id, str(doc["relative_path"])
        )
        if existing and existing[0].get("sha256") == doc.get("sha256"):
            continue  # the sync already recorded this version
        flagged += 1
        guard_tables.replace_findings(
            context.state,
            kb_id,
            artifact_id=str(doc["id"]),
            source_id=source_id,
            relative_path=str(doc["relative_path"]),
            sha256=doc.get("sha256"),
            outcome="indexed_unmasked" if masked else "index",
            findings=list(found.values()),
        )
    return {
        "knowledge_base": kb_id,
        "scanned": len(docs),
        "flagged": flagged,
        "offset": offset,
        "next_offset": offset + limit if more else None,
        "note": "findings recorded; a full sync of a source masks what it holds",
    }


def masked_artifacts(context: ServiceContext, artifact_ids: Any) -> set[str]:
    """Of these documents, the ones whose index holds masked text."""

    return guard_tables.masked_artifacts(context.state, artifact_ids)


def guard_masked(context: ServiceContext, artifact_id: str) -> bool:
    """Whether the guard masked values in this document when it was indexed, so
    its original bytes (file, page snapshot) must not be served."""

    try:
        return artifact_id in guard_tables.masked_artifacts(context.state, [artifact_id])
    except Exception:  # noqa: BLE001 - a store without the guard's tables masked nothing
        return False


def refuse_masked(context: ServiceContext, row: Any, what: str) -> None:
    """Refuse to serve a masked document's original bytes."""

    if guard_masked(context, str(row["id"])):
        raise DocumentNotFound(
            f"{row['relative_path']} ({what} holds values the content guard masks; "
            "read_document gives the indexed text)"
        )


__all__ = [
    "guard_masked",
    "describe_policy",
    "list_findings",
    "masked_artifacts",
    "policy_for",
    "refuse_masked",
    "resolve",
    "scan_indexed",
    "update_policy",
]
