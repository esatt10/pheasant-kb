"""Where each document came from, who brought it in, and who should answer for it.

Three records, all written after a sync commits (a `post_sync` hook), never on
the commit path:

* ``document_stewardship``: one row a document. Who added it and how (set
  once), who last synced it, and what its system of origin says about it:
  owners, creator, last editor, address, commit. Ownership in the origin
  system is *attribution*; it grants nothing here.
* ``document_contributions``: append-only. One row for each thing a person or
  the region did to a document (added it, synced a new version, kept it from
  an answer, confirmed its steward). Its id is a digest of what it says, so
  recording one fact twice is one row, whichever process or retry writes it.
* ``steward_suggestions``: who the origin metadata says looks after a source,
  a suggestion until the source's owner or an Admin confirms it
  (`services/stewardship.py`).

Bounded, so one sync cannot hold an indexer: the capture buffer keeps at most
``MAX_PENDING`` documents a source (more are counted and healed later), a
flush writes ``BATCH`` rows per transaction and stops after ``FLUSH_SECONDS``,
and each pass heals at most ``HEAL_LIMIT`` documents that have no stewardship
row (a dropped note, a failed batch, a document indexed before this existed).
Nothing here can fail a sync: every failure is logged and left to the next
pass, which heals it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter, OrderedDict
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

MAX_PENDING = 20_000
BATCH = 500
FLUSH_SECONDS = 20.0
HEAL_LIMIT = 2_000
SUGGEST_MIN_DOCUMENTS = 3
SUGGEST_MIN_SHARE = 0.5
MAX_OWNERS = 20

_LOCK = threading.Lock()
_PENDING: dict[tuple[str, str], OrderedDict[str, dict[str, Any]]] = {}
_DROPPED: Counter[tuple[str, str]] = Counter()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def digest(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(part or "") for part in parts).encode()).hexdigest()


def person(value: Any) -> str | None:
    """An email (lower-cased) or a display name from any of the shapes origins use."""

    if isinstance(value, dict):
        inner = value.get("user")
        found = inner if isinstance(inner, dict) else value
        for key in ("email", "emailAddress", "userPrincipalName", "mail"):
            if found.get(key):
                return str(found[key]).strip().lower()[:320] or None
        name = found.get("displayName") or found.get("name")
        return str(name).strip()[:320] or None if name else None
    if isinstance(value, str) and value.strip():
        text = value.strip()
        return (text.lower() if "@" in text else text)[:320]
    return None


def origin_of(metadata: Any) -> dict[str, Any]:
    """What a connector's item metadata says about the document's origin.

    Reads an explicit ``origin`` block (SharePoint, Drive) and the shapes the
    other connectors already carry: Drive's ``acl.owners``, a list item's
    ``created``/``modified``, a web page's ``url`` and ``Last-Modified``.
    """

    meta = metadata if isinstance(metadata, dict) else {}
    found = meta.get("origin") if isinstance(meta.get("origin"), dict) else {}
    acl = meta.get("acl") if isinstance(meta.get("acl"), dict) else {}
    origin: dict[str, Any] = {}
    owners = found.get("owners") or acl.get("owners") or []
    owners = owners if isinstance(owners, list) else [owners]
    named = sorted({name for name in map(person, owners) if name})
    if named:
        origin["owners"] = named[:MAX_OWNERS]
    for key in ("created_by", "modified_by"):
        if name := person(found.get(key)):
            origin[key] = name
    headers = meta.get("headers") if isinstance(meta.get("headers"), dict) else {}
    lowered = {str(key).lower(): value for key, value in headers.items()}
    stamps = {
        "created_at": found.get("created_at") or meta.get("created"),
        "modified_at": found.get("modified_at")
        or meta.get("modified")
        or meta.get("modified_time")
        or lowered.get("last-modified"),
    }
    for key, value in stamps.items():
        if value:
            origin[key] = str(value)[:64]
    url = found.get("url") or meta.get("url")
    if url:
        origin["url"] = str(url)[:1000]
    if meta.get("kind"):
        origin["kind"] = str(meta["kind"])[:40]
    return origin


def owner_of(origin: dict[str, Any]) -> str | None:
    """The one person the origin names as answering for the document."""

    owners = origin.get("owners") or []
    return owners[0] if owners else origin.get("created_by")


def _actor() -> str | None:
    from pheasant.security.identity import current_identity

    identity = current_identity()
    return identity.principal if identity is not None and identity.principal else None


def note(engine: Any, source_name: str, parsed: Any, metadata: Any) -> None:
    """Remember one document the commit loop is writing. In memory, O(1)."""

    key = (str(engine.config.knowledge_base_id), source_name)
    entry = {
        "artifact_id": parsed.id,
        "relative_path": parsed.relative_path,
        "sha256": parsed.sha256,
        "git_commit": parsed.git_commit,
        "origin": origin_of(metadata),
        "actor": _actor(),
        "at": _now(),
    }
    with _LOCK:
        pending = _PENDING.setdefault(key, OrderedDict())
        if parsed.id not in pending and len(pending) >= MAX_PENDING:
            _DROPPED[key] += 1
            return
        pending[parsed.id] = entry


def _ready(state: Any) -> bool:
    try:
        return bool(state.backend.table_columns("document_stewardship"))
    except Exception:  # noqa: BLE001 - a store that cannot say is a store we skip
        return False


def after_sync(engine: Any, source_name: str, mode: str, result: Any) -> None:
    """The post-sync hook: write what was noted, heal what is missing, suggest."""

    kb = str(engine.config.knowledge_base_id)
    with _LOCK:
        notes = list(_PENDING.pop((kb, source_name), OrderedDict()).values())
        dropped = _DROPPED.pop((kb, source_name), 0)
    state = engine.state
    if not _ready(state):
        return
    deadline = time.monotonic() + FLUSH_SECONDS
    via = f"sync:{mode}"
    role = os.environ.get("PHEASANT_ROLE")
    if role:
        via = f"{via}@{role}"
    written, left = flush(state, kb, source_name, notes, via=via, deadline=deadline)
    healed = heal(state, kb, source_name, deadline=deadline)
    if written or healed:
        suggest(state, kb, source_name)
    if dropped or left:
        logger.info(
            "provenance for %s: %d written, %d healed, %d left for the next pass",
            source_name,
            written,
            healed,
            dropped + left,
        )


def flush(
    state: Any,
    kb: str,
    source_name: str,
    notes: list[dict[str, Any]],
    *,
    via: str,
    deadline: float,
) -> tuple[int, int]:
    """Write notes in batches, each its own transaction. Returns (written, left)."""

    written = 0
    for start in range(0, len(notes), BATCH):
        if time.monotonic() > deadline:
            return written, len(notes) - start
        batch = notes[start : start + BATCH]
        try:
            written += _write(state, kb, source_name, batch, via)
        except Exception:  # noqa: BLE001 - heal() writes what a failed batch did not
            logger.warning("provenance batch for %s not written", source_name, exc_info=True)
    return written, 0


def _existing(state: Any, ids: list[str]) -> set[str]:
    clause, params = state.dialect.in_clause("id", ids)
    return {
        str(row["id"])
        for row in state.rows(f"SELECT id FROM artifacts WHERE {clause}", tuple(params))
    }


def _submitters(state: Any, kb: str, ids: list[str]) -> dict[str, str]:
    """Who submitted each uploaded document, from its ingest receipt."""

    clause, params = state.dialect.in_clause("artifact_id", ids)
    found: dict[str, str] = {}
    for row in state.rows(
        f"SELECT artifact_id, detail_json FROM ingest_receipts WHERE kb_id=? AND {clause}",
        (kb, *params),
    ):
        try:
            who = json.loads(row["detail_json"] or "{}").get("submitted_by")
        except (TypeError, ValueError):
            who = None
        if who:
            found[str(row["artifact_id"])] = str(who)
    return found


def _keepers(state: Any, source_name: str, paths: list[str]) -> dict[str, str]:
    """Whose question kept each web page, from its ``kept`` contribution."""

    if not paths:
        return {}
    clause, params = state.dialect.in_clause("relative_path", paths)
    return {
        str(row["relative_path"]): str(row["actor"])
        for row in state.rows(
            f"""SELECT relative_path, actor FROM document_contributions
                WHERE source_name=? AND action='kept' AND actor IS NOT NULL AND {clause}""",
            (source_name, *params),
        )
    }


def kept(state: Any, kb: str, source_name: str, pages: dict[str, str], actor: str | None) -> int:
    """Attribute pages an answer cited and kept to the person who asked.

    ``pages`` maps each URL to the path its sync writes. The pages are kept as
    the region (the operator's switch is the consent), so without this every
    one reads as added by the collection's owner. Works in either order with
    the sync: a row already written by it is re-attributed, and a sync after
    this reads the ``kept`` contribution (``_keepers``).
    """

    if not actor:
        return 0
    done = 0
    for url, path in pages.items():
        if record(
            state,
            kb,
            source_name,
            path,
            "kept",
            actor=actor,
            via="web_research",
            details={"url": url},
        ):
            done += 1
        try:
            state.execute(
                """UPDATE document_stewardship SET added_by=?, added_via='web_research'
                   WHERE source_name=? AND relative_path=?
                     AND (added_by IS NULL OR added_via='source_owner')""",
                (actor, source_name, path),
            )
        except Exception:  # noqa: BLE001 - attribution never blocks the act
            logger.warning("kept page %s not attributed", path, exc_info=True)
    return done


def _write(state: Any, kb: str, source_name: str, batch: list[dict[str, Any]], via: str) -> int:
    from pheasant.registry import source_owners

    ids = [entry["artifact_id"] for entry in batch]
    present = _existing(state, ids)
    batch = [entry for entry in batch if entry["artifact_id"] in present]
    if not batch:
        return 0
    submitters = _submitters(state, kb, ids)
    keepers = _keepers(state, source_name, [entry["relative_path"] for entry in batch])
    owner = source_owners.get(state, source_name)
    source_owner = owner["owner"] if owner else None
    now = _now()
    stewardship: list[tuple[Any, ...]] = []
    contributions: list[tuple[Any, ...]] = []
    for entry in batch:
        origin = dict(entry["origin"])
        if entry.get("git_commit"):
            origin["commit"] = entry["git_commit"]
        submitted = submitters.get(entry["artifact_id"])
        keeper = keepers.get(entry["relative_path"])
        added_by = submitted or keeper or entry.get("actor") or source_owner
        added_via = (
            "upload"
            if submitted
            else "web_research"
            if keeper
            else ("sync" if entry.get("actor") else "source_owner")
        )
        stewardship.append(
            (
                source_name,
                entry["relative_path"],
                kb,
                entry["artifact_id"],
                added_by,
                added_via,
                entry["at"],
                entry.get("actor"),
                via,
                entry["at"],
                entry["sha256"],
                owner_of(origin),
                origin.get("url"),
                json.dumps(origin, sort_keys=True),
                now,
            )
        )
        actor = entry.get("actor") or submitted
        details = json.dumps({"origin_owner": owner_of(origin)}, sort_keys=True)
        contributions.append(
            (
                digest(kb, source_name, entry["relative_path"], "synced", entry["sha256"]),
                kb,
                source_name,
                entry["relative_path"],
                entry["artifact_id"],
                entry["sha256"],
                "synced",
                actor,
                via,
                entry["at"],
                details,
            )
        )
    backend = state.backend
    backend.executemany(
        """INSERT INTO document_stewardship(source_name, relative_path, knowledge_base,
             artifact_id, added_by, added_via, added_at, last_synced_by, last_synced_via,
             last_synced_at, content_sha256, origin_owner, origin_url, origin_json, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(source_name, relative_path) DO UPDATE SET
             artifact_id=excluded.artifact_id,
             added_by=COALESCE(document_stewardship.added_by, excluded.added_by),
             added_via=COALESCE(document_stewardship.added_via, excluded.added_via),
             last_synced_by=excluded.last_synced_by,
             last_synced_via=excluded.last_synced_via,
             last_synced_at=excluded.last_synced_at,
             content_sha256=excluded.content_sha256,
             origin_owner=COALESCE(excluded.origin_owner, document_stewardship.origin_owner),
             origin_url=COALESCE(excluded.origin_url, document_stewardship.origin_url),
             origin_json=excluded.origin_json,
             updated_at=excluded.updated_at""",
        stewardship,
    )
    backend.executemany(
        """INSERT INTO document_contributions(id, knowledge_base, source_name, relative_path,
             artifact_id, content_sha256, action, actor, via, at, details_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
        contributions,
    )
    backend.commit()
    return len(batch)


def heal(state: Any, kb: str, source_name: str, *, deadline: float) -> int:
    """Give documents with no stewardship row one, from what the index holds.

    Their origin is what the artifact row says (commit, path); a later sync of
    the document fills the rest. At most ``HEAL_LIMIT`` a pass.
    """

    if time.monotonic() > deadline:
        return 0
    rows = state.rows(
        """SELECT a.id, a.relative_path, a.sha256, a.git_commit, a.last_indexed_at
           FROM artifacts a LEFT JOIN document_stewardship s
             ON s.source_name = a.source_id AND s.relative_path = a.relative_path
           WHERE a.source_id = ? AND s.source_name IS NULL
           ORDER BY a.id LIMIT ?""",
        (source_name, HEAL_LIMIT),
    )
    notes = [
        {
            "artifact_id": str(row["id"]),
            "relative_path": str(row["relative_path"]),
            "sha256": row["sha256"],
            "git_commit": row["git_commit"],
            "origin": {},
            "actor": None,
            "at": str(row["last_indexed_at"] or _now()),
        }
        for row in rows
    ]
    written, _left = flush(state, kb, source_name, notes, via="heal", deadline=deadline)
    return written


def suggest(state: Any, kb: str, source_name: str) -> dict[str, Any] | None:
    """Suggest the source's steward when one origin owner holds most of it.

    One aggregate over the source's stewardship rows. A suggestion already
    confirmed or dismissed is never re-opened.
    """

    rows = state.rows(
        """SELECT origin_owner, COUNT(*) AS n FROM document_stewardship
           WHERE source_name = ? GROUP BY origin_owner""",
        (source_name,),
    )
    total = sum(int(row["n"]) for row in rows)
    owned = [(str(row["origin_owner"]), int(row["n"])) for row in rows if row["origin_owner"]]
    if not owned or not total:
        return None
    steward, count = max(owned, key=lambda pair: (pair[1], pair[0]))
    share = count / total
    if count < SUGGEST_MIN_DOCUMENTS or share < SUGGEST_MIN_SHARE:
        return None
    now = _now()
    suggestion = {
        "id": digest(kb, "source", source_name, steward),
        "scope_kind": "source",
        "scope": source_name,
        "steward": steward,
        "basis": f"owner in the system of origin of {count} of {total} documents",
        "confidence": round(share, 3),
    }
    state.execute(
        """INSERT INTO steward_suggestions(id, knowledge_base, scope_kind, scope, steward,
             basis, confidence, status, suggested_at, updated_at)
           VALUES(?,?,?,?,?,?,?,'suggested',?,?)
           ON CONFLICT(id) DO UPDATE SET basis=excluded.basis,
             confidence=excluded.confidence, updated_at=excluded.updated_at
           WHERE steward_suggestions.status = 'suggested'""",
        (
            suggestion["id"],
            kb,
            "source",
            source_name,
            steward,
            suggestion["basis"],
            suggestion["confidence"],
            now,
            now,
        ),
    )
    return suggestion


def record(
    state: Any,
    kb: str,
    source_name: str,
    relative_path: str,
    action: str,
    *,
    actor: str | None,
    via: str,
    artifact_id: str | None = None,
    content_sha256: str | None = None,
    details: dict[str, Any] | None = None,
    key: str | None = None,
) -> str | None:
    """One contribution outside a sync (a page kept from an answer, a steward confirmed).

    Idempotent by content (plus ``key``, for an act that may honestly repeat,
    such as a decision taken back and made again); best-effort, so a failure
    never fails the act it records.
    """

    row_id = digest(kb, source_name, relative_path, action, content_sha256, actor, key)
    try:
        state.execute(
            """INSERT INTO document_contributions(id, knowledge_base, source_name,
                 relative_path, artifact_id, content_sha256, action, actor, via, at,
                 details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
            (
                row_id,
                kb,
                source_name,
                relative_path,
                artifact_id,
                content_sha256,
                action,
                actor,
                via,
                _now(),
                json.dumps(details or {}, sort_keys=True),
            ),
        )
    except Exception:  # noqa: BLE001 - attribution never blocks the act
        logger.warning("contribution %s on %s not recorded", action, source_name, exc_info=True)
        return None
    return row_id
