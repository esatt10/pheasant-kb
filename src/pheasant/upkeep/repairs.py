from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.persistence import upkeep_tables
from pheasant.persistence.upkeep_tables import stamp
from pheasant.sync import request_ledger
from pheasant.upkeep import items, measure, rules

logger = logging.getLogger(__name__)

WORKING = "working"
FIXED = "fixed"
NEEDS_YOU = "needs_you"
DROPPED = "dropped"

STUCK = "stuck_request"
COUNTS = "counts"
IMAGE = "missing_image"
RESTART = "restart"
DATABASE = "database"

LABELS = {
    STUCK: "Stuck requests",
    COUNTS: "Counts that did not add up",
    IMAGE: "Missing images",
    RESTART: "Restarts",
    DATABASE: "Database recovery",
}

Resync = Callable[[str, str], Any]


def key(kind: str, subject: str) -> str:
    return hashlib.sha256(f"{kind}\0{subject}".encode()).hexdigest()[:24]


def attempt(
    state: Any,
    kind: str,
    subject: str,
    cause: str,
    *,
    tries: int,
    now: datetime,
    detail: dict[str, Any] | None = None,
) -> bool:
    day = now.date().isoformat()
    rows = state.execute_returning(
        "INSERT INTO upkeep_repairs(id, kind, subject, cause, state, tries, tried_day, "
        "detail_json, first_at, last_at) VALUES(?,?,?,?,?,1,?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET "
        "tries=CASE WHEN upkeep_repairs.tried_day=excluded.tried_day "
        "AND upkeep_repairs.state IN ('working','needs_you') "
        "THEN upkeep_repairs.tries+1 ELSE 1 END, "
        "tried_day=excluded.tried_day, cause=excluded.cause, detail_json=excluded.detail_json, "
        "first_at=CASE WHEN upkeep_repairs.state='fixed' THEN excluded.first_at "
        "ELSE upkeep_repairs.first_at END, "
        "state='working', last_at=excluded.last_at "
        "WHERE upkeep_repairs.state <> 'dropped' AND NOT (upkeep_repairs.state='needs_you' "
        "AND upkeep_repairs.tried_day=excluded.tried_day) "
        "RETURNING tries",
        (
            key(kind, subject),
            kind,
            subject,
            cause,
            WORKING,
            day,
            json.dumps(detail or {}, default=str),
            stamp(now),
            stamp(now),
        ),
    )
    if not rows:
        return False
    if int(rows[0]["tries"]) > tries:
        state.execute(
            "UPDATE upkeep_repairs SET state=?, tries=? WHERE id=?",
            (NEEDS_YOU, tries, key(kind, subject)),
        )
        return False
    return True


def settle(state: Any, kind: str, subject: str, now: datetime, reason: str) -> bool:
    done = state.execute_returning(
        "UPDATE upkeep_repairs SET state=?, last_at=? WHERE id=? "
        "AND state IN ('working','needs_you') RETURNING tries",
        (FIXED, stamp(now), key(kind, subject)),
    )
    if done:
        items.receipt(
            state,
            "repaired",
            rule=kind,
            count=1,
            size=0,
            reason=reason,
            entity=subject,
            label=LABELS.get(kind, kind),
        )
    return bool(done)


def open_repairs(state: Any, *states: str) -> list[dict[str, Any]]:
    wanted = states or (WORKING, NEEDS_YOU)
    marks = ",".join("?" for _ in wanted)
    return [
        {**dict(row), "detail": json.loads(row["detail_json"] or "{}")}
        for row in state.rows(
            f"SELECT * FROM upkeep_repairs WHERE state IN ({marks}) "
            "ORDER BY last_at DESC LIMIT 200",
            wanted,
        )
    ]


def decide(state: Any, repair_id: str, choice: str, now: datetime) -> dict[str, Any] | None:
    if choice == "again":
        rows = state.execute_returning(
            "UPDATE upkeep_repairs SET state='working', tries=0, tried_day=NULL, last_at=? "
            "WHERE id=? AND state IN ('needs_you','dropped') RETURNING *",
            (stamp(now), repair_id),
        )
    else:
        rows = state.execute_returning(
            "UPDATE upkeep_repairs SET state='dropped', last_at=? WHERE id=? RETURNING *",
            (stamp(now), repair_id),
        )
    return dict(rows[0]) if rows else None


def stuck_requests(env: rules.Env, resync: Resync) -> int:
    state, handled = env.state, 0
    for row in measure.stuck_requests(state, float(env.settings.stuck_minutes), env.now):
        source, request = str(row["source_id"]), str(row["id"])
        covered = state.rows(
            "SELECT 1 FROM sync_events WHERE source_id=? AND finished_at >= ? AND status NOT IN "
            "('failed','cancelled') UNION ALL SELECT 1 FROM sync_requests WHERE source_id=? "
            "AND id<>? AND state='finished' AND claimed_at >= ? LIMIT 1",
            (
                source,
                _comparable(row["claimed_at"]),
                source,
                request,
                row["claimed_at"],
            ),
        )
        known = state.rows("SELECT 1 FROM sources WHERE name=? OR id=?", (source, source))
        if covered or not known:
            why = "a newer sync covered it" if covered else "its source is gone"
            request_ledger.close(state, request, request_ledger.FINISHED, outcome=why)
            settle(state, STUCK, source, env.now, why)
            handled += 1
            continue
        if not attempt(
            state,
            STUCK,
            source,
            "nothing was working on it",
            tries=int(env.settings.repair_tries),
            now=env.now,
            detail={"claimed_at": row["claimed_at"], "mode": row["mode"]},
        ):
            continue
        request_ledger.close(
            state, request, request_ledger.FINISHED, outcome="asked again by upkeep"
        )
        try:
            resync(source, str(row["mode"] or "incremental"))
        except Exception:  # noqa: BLE001 - counted as a try, and tried again
            logger.warning("Upkeep could not queue %s again", source, exc_info=True)
        handled += 1
    if handled:
        items.receipt(
            state,
            "requeued",
            rule=STUCK,
            count=handled,
            size=0,
            reason="marked as being worked on with nothing running",
        )
    return handled


def _comparable(moment: Any) -> str:
    return str(moment)[:19]


def prove_requests(env: rules.Env) -> None:
    for repair in open_repairs(env.state):
        if repair["kind"] != STUCK:
            continue
        rows = env.state.rows(
            "SELECT 1 FROM sync_events WHERE source_id=? AND finished_at >= ? "
            "AND status NOT IN ('failed','cancelled') LIMIT 1",
            (repair["subject"], _comparable(repair["last_at"])),
        )
        if rows:
            settle(env.state, STUCK, repair["subject"], env.now, "its sync finished")


def differing_sources(state: Any, vectors: Callable[[str], set[str]] | None = None) -> dict:
    found: dict[str, dict[str, int]] = {}
    for row in state.rows(
        "WITH p AS (SELECT source_id, COUNT(*) AS n FROM chunks GROUP BY source_id), "
        "w AS (SELECT source_id, COUNT(*) AS n FROM chunks_fts GROUP BY source_id), "
        "g AS (SELECT source_id, COUNT(*) AS n FROM graph_nodes WHERE source_id IS NOT NULL "
        "GROUP BY source_id), "
        "s AS (SELECT source_id, COUNT(*) AS n FROM graph_nodes_fts WHERE source_id IS NOT NULL "
        "GROUP BY source_id) "
        "SELECT x.name, COALESCE(p.n,0) AS passages, COALESCE(w.n,0) AS words, "
        "COALESCE(g.n,0) AS links, COALESCE(s.n,0) AS findable FROM sources x "
        "LEFT JOIN p ON p.source_id=x.name LEFT JOIN w ON w.source_id=x.name "
        "LEFT JOIN g ON g.source_id=x.name LEFT JOIN s ON s.source_id=x.name"
    ):
        counts = {name: int(row[name]) for name in ("passages", "words", "links", "findable")}
        if counts["passages"] != counts["words"] or counts["links"] != counts["findable"]:
            found[str(row["name"])] = counts
    if vectors is not None:
        for row in state.rows("SELECT name FROM sources ORDER BY name"):
            name = str(row["name"])
            live = {
                str(r["id"]) for r in state.rows("SELECT id FROM chunks WHERE source_id=?", (name,))
            }
            extra = len(vectors(name) - live)
            if extra:
                found.setdefault(name, {"passages": len(live)})["vectors_without_passage"] = extra
    return found


def busy_sources(state: Any, now: datetime) -> set[str]:
    alive = (now - timedelta(seconds=measure.SOURCE_STALE_SECONDS)).isoformat()
    return {
        str(row["source_id"])
        for row in state.rows(
            "SELECT source_id FROM sync_runs WHERE heartbeat_at > ? "
            "UNION SELECT source_id FROM sync_requests WHERE state IN ('queued','claimed') "
            "UNION SELECT source_id FROM reconcile_outbox WHERE done_at IS NULL",
            (alive,),
        )
    }


def compare_counts(
    env: rules.Env, resync: Resync, vectors: Callable[[str], set[str]] | None = None
) -> dict[str, dict[str, int]]:
    busy = busy_sources(env.state, env.now)
    differing = {
        name: counts
        for name, counts in differing_sources(env.state, vectors).items()
        if name not in busy
    }
    for repair in open_repairs(env.state):
        if (
            repair["kind"] == COUNTS
            and repair["subject"] not in differing
            and repair["subject"] not in busy
        ):
            settle(env.state, COUNTS, repair["subject"], env.now, "the counts match")
    for name, counts in differing.items():
        if attempt(
            env.state,
            COUNTS,
            name,
            "passages, words, vectors or links do not add up",
            tries=int(env.settings.repair_tries),
            now=env.now,
            detail=counts,
        ):
            resync(name, "repair")
    return differing


def missing_images(env: rules.Env, resync: Resync, limit: int = 200) -> int:
    from pheasant.ingestion.media import MIME_TYPES, media_store_for_config

    store = media_store_for_config(env.config)
    if not store.root.is_dir():
        return 0
    held = {path.name.partition(".")[0] for path in store.root.glob("[0-9a-f][0-9a-f]/*")}
    missing: dict[str, list[str]] = {}
    for row in env.state.rows(
        "SELECT source_id, relative_path, sha256 FROM artifacts "
        "WHERE type='image' AND sha256 IS NOT NULL AND size_bytes <= ?",
        (8 * 1024 * 1024,),
    ):
        suffix = Path(str(row["relative_path"])).suffix.lower()
        if suffix in MIME_TYPES and str(row["sha256"]) not in held:
            missing.setdefault(str(row["source_id"]), []).append(str(row["relative_path"]))
    for repair in open_repairs(env.state):
        if repair["kind"] == IMAGE and repair["subject"] not in missing:
            settle(env.state, IMAGE, repair["subject"], env.now, "every image is there again")
    for source, paths in missing.items():
        if attempt(
            env.state,
            IMAGE,
            source,
            "an image's file is missing",
            tries=int(env.settings.repair_tries),
            now=env.now,
            detail={"count": len(paths), "paths": paths[:20]},
        ):
            resync(source, "repair")
    return sum(len(paths) for paths in missing.values())


def last_days(state: Any, now: datetime, days: int = 7) -> list[dict[str, Any]]:
    since = stamp(now - timedelta(days=days))
    totals: dict[str, dict[str, Any]] = {}
    for row in state.rows(
        "SELECT created_at, action, details_json FROM audit_events WHERE entity_type='upkeep' "
        "AND action IN ('upkeep.repaired','upkeep.requeued','upkeep.restarted') "
        "AND created_at >= ? ORDER BY created_at",
        (since,),
    ):
        details = json.loads(row["details_json"] or "{}")
        kind = str(details.get("rule") or "")
        if kind == STUCK and row["action"] == "upkeep.repaired":
            continue
        entry = totals.setdefault(
            kind, {"kind": kind, "label": LABELS.get(kind, kind), "count": 0, "last_at": None}
        )
        entry["count"] += int(details.get("count") or 0)
        entry["last_at"] = row["created_at"]
        entry["detail"] = details.get("reason")
    return sorted(totals.values(), key=lambda entry: -entry["count"])


def restarts(state: Any, service: str) -> list[str]:
    return list(upkeep_tables.load(state, f"restarts:{service}").get("at") or [])


def note_restart(state: Any, service: str, now: datetime, reason: str) -> None:
    recent = (now - timedelta(hours=1)).isoformat()
    held = [at for at in restarts(state, service) if at >= recent]
    upkeep_tables.save(
        state, f"restarts:{service}", {"at": [*held, now.isoformat()], "reason": reason}, now=now
    )
    items.receipt(
        state,
        "restarted",
        rule=RESTART,
        count=1,
        size=0,
        reason=f"{service}: {reason}",
        entity=service,
        label=service,
    )


def may_restart(state: Any, service: str, now: datetime, per_hour: int) -> bool:
    recent = (now - timedelta(hours=1)).isoformat()
    return len([at for at in restarts(state, service) if at >= recent]) < per_hour
