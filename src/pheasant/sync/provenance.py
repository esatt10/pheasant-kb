from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import change_events

logger = logging.getLogger(__name__)

MAX_PENDING = 20_000
BATCH = 500
FLUSH_SECONDS = 20.0
HEAL_LIMIT = 2_000
SUGGEST_MIN_DOCUMENTS = 3
SUGGEST_MIN_SHARE = 0.5
MAX_OWNERS = 20
REFILL_LIMIT = 2_000
_EVIDENCE = ("upload", "web_research", "live_source", "origin")
EVIDENCE = ", ".join(f"'{via}'" for via in _EVIDENCE)

PAYLOAD_KEY = "requested_by"
ACTOR_ENV = "PHEASANT_SYNC_ACTOR"
REGION_ACTOR = "pheasant"

_REQUESTER: ContextVar[str | None] = ContextVar("pheasant_sync_requester", default=None)

_LOCK = threading.Lock()
_PENDING: dict[tuple[str, str], OrderedDict[str, dict[str, Any]]] = {}
_DROPPED: Counter[tuple[str, str]] = Counter()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def digest(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(part or "") for part in parts).encode()).hexdigest()


def person(value: Any) -> str | None:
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
    owners = origin.get("owners") or []
    return owners[0] if owners else origin.get("created_by")


def _actor() -> str | None:
    from pheasant.security.identity import current_identity

    identity = current_identity()
    if identity is not None and identity.principal:
        return str(identity.principal)
    return _REQUESTER.get() or (os.environ.get(ACTOR_ENV) or "").strip() or None


current_actor = _actor


@contextmanager
def acting_for(principal: Any) -> Iterator[None]:
    who = str(principal).strip()[:320] if principal else None
    token = _REQUESTER.set(who or _REQUESTER.get())
    try:
        yield
    finally:
        _REQUESTER.reset(token)


@contextmanager
def adopted(payload: dict[str, Any]) -> Iterator[None]:
    cause = change_events.carried(payload.get(change_events.PAYLOAD_KEY))
    with acting_for(payload.get(PAYLOAD_KEY)), change_events.caused_by(cause):
        yield


def stamp(payload: dict[str, Any]) -> dict[str, Any]:
    if not payload.get(PAYLOAD_KEY) and (who := _actor()):
        payload[PAYLOAD_KEY] = who
    return change_events.stamp_cause(payload)


def child_env() -> dict[str, str]:
    who = _actor()
    return {**({ACTOR_ENV: who} if who else {}), **change_events.child_env()}


def owner_kb(engine_or_config: Any, source_name: str) -> str:
    from pheasant.registry.kb_names import owner_of

    config = getattr(engine_or_config, "config", engine_or_config)
    return owner_of(source_name, str(config.knowledge_base_id))


def note(engine: Any, source_name: str, parsed: Any, metadata: Any) -> None:
    key = (owner_kb(engine, source_name), source_name)
    meta = metadata if isinstance(metadata, dict) else {}
    entry = {
        "artifact_id": parsed.id,
        "relative_path": parsed.relative_path,
        "sha256": parsed.sha256,
        "git_commit": parsed.git_commit,
        "origin": origin_of(metadata),
        "actor": _actor(),
        "kept_by": person(meta.get("kept_by")),
        "added_by": person(meta.get("added_by")),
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
    kb = owner_kb(engine, source_name)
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
    requester = _actor()
    for entry in notes:
        entry["actor"] = entry.get("actor") or requester
    written, left = flush(state, kb, source_name, notes, via=via, deadline=deadline)
    healed = heal(state, kb, source_name, deadline=deadline)
    refilled = refill(state, kb, source_name, deadline=deadline)
    if written or healed:
        suggest(state, kb, source_name)
    if dropped or left or refilled:
        logger.info(
            "provenance for %s: %d written, %d healed, %d refilled, %d left for the next pass",
            source_name,
            written,
            healed,
            refilled,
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
    if not ids:
        return {}
    clause, params = state.dialect.in_clause("artifact_id", ids)
    found: dict[str, str] = {}
    for row in state.rows(
        f"""SELECT artifact_id, detail_json FROM ingest_receipts
            WHERE kb_id=? AND {clause} AND disposition <> 'rejected'
            ORDER BY submitted_at""",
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
    if not actor:
        return 0
    from pheasant.registry.kb_names import owner_of

    kb = owner_of(source_name, kb)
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
                     AND (added_by IS NULL OR added_via IN ('source_owner', 'region'))""",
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
        added_by, added_via = attribution(
            submitted=submitters.get(entry["artifact_id"]),
            keeper=keepers.get(entry["relative_path"]),
            live_keeper=entry.get("kept_by"),
            named=entry.get("added_by"),
            actor=entry.get("actor"),
            source_owner=source_owner,
        )
        submitted = submitters.get(entry["artifact_id"])
        synced_by = entry.get("actor") or REGION_ACTOR
        stewardship.append(
            (
                source_name,
                entry["relative_path"],
                kb,
                entry["artifact_id"],
                added_by,
                added_via,
                entry["at"],
                synced_by,
                via,
                entry["at"],
                entry["sha256"],
                owner_of(origin),
                origin.get("url"),
                json.dumps(origin, sort_keys=True),
                now,
            )
        )
        actor = entry.get("actor") or submitted or REGION_ACTOR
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
        f"""INSERT INTO document_stewardship(source_name, relative_path, knowledge_base,
             artifact_id, added_by, added_via, added_at, last_synced_by, last_synced_via,
             last_synced_at, content_sha256, origin_owner, origin_url, origin_json, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(source_name, relative_path) DO UPDATE SET
             knowledge_base=excluded.knowledge_base,
             artifact_id=excluded.artifact_id,
             added_by=CASE WHEN document_stewardship.added_by IS NULL
                 OR (document_stewardship.added_via IN ('source_owner', 'region')
                     AND excluded.added_via IN ({EVIDENCE}))
               THEN excluded.added_by ELSE document_stewardship.added_by END,
             added_via=CASE WHEN document_stewardship.added_by IS NULL
                 OR (document_stewardship.added_via IN ('source_owner', 'region')
                     AND excluded.added_via IN ({EVIDENCE}))
               THEN excluded.added_via ELSE document_stewardship.added_via END,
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


def attribution(
    *,
    submitted: str | None,
    keeper: str | None,
    live_keeper: str | None,
    named: str | None,
    actor: str | None,
    source_owner: str | None,
) -> tuple[str, str]:
    for who, via in (
        (submitted, "upload"),
        (keeper, "web_research"),
        (live_keeper, "live_source"),
        (named, "origin"),
        (actor, "sync"),
        (source_owner, "source_owner"),
    ):
        if who:
            return str(who), via
    return REGION_ACTOR, "region"


def refill(state: Any, kb: str, source_name: str, *, deadline: float) -> int:
    from pheasant.registry import source_owners

    if time.monotonic() > deadline:
        return 0
    rows = state.rows(
        """SELECT artifact_id, relative_path, added_by, last_synced_by, last_synced_via,
                  knowledge_base
           FROM document_stewardship
           WHERE source_name = ?
             AND (added_by IS NULL OR knowledge_base <> ?
                  OR (last_synced_by IS NULL AND last_synced_via IS NOT NULL))
           ORDER BY relative_path LIMIT ?""",
        (source_name, kb, REFILL_LIMIT),
    )
    if not rows:
        return 0
    ids = [str(row["artifact_id"]) for row in rows if row["artifact_id"]]
    submitters = _submitters(state, kb, ids)
    keepers = _keepers(state, source_name, [str(row["relative_path"]) for row in rows])
    owner = source_owners.get(state, source_name)
    source_owner = owner["owner"] if owner else None
    updates: list[tuple[Any, ...]] = []
    for row in rows:
        added_by, added_via = (
            (row["added_by"], None)
            if row["added_by"]
            else attribution(
                submitted=submitters.get(str(row["artifact_id"])),
                keeper=keepers.get(str(row["relative_path"])),
                live_keeper=None,
                named=None,
                actor=None,
                source_owner=source_owner,
            )
        )
        synced_by = row["last_synced_by"] or (REGION_ACTOR if row["last_synced_via"] else None)
        updates.append((added_by, added_via, synced_by, kb, source_name, row["relative_path"]))
    state.backend.executemany(
        """UPDATE document_stewardship SET added_by=COALESCE(added_by, ?),
             added_via=COALESCE(?, added_via), last_synced_by=COALESCE(last_synced_by, ?),
             knowledge_base=?
           WHERE source_name=? AND relative_path=?""",
        updates,
    )
    state.backend.commit()
    return len(updates)


def heal(state: Any, kb: str, source_name: str, *, deadline: float) -> int:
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
            "kept_by": None,
            "added_by": None,
            "at": str(row["last_indexed_at"] or _now()),
        }
        for row in rows
    ]
    written, _left = flush(state, kb, source_name, notes, via="heal", deadline=deadline)
    return written


def suggest(state: Any, kb: str, source_name: str) -> dict[str, Any] | None:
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
