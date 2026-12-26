from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.persistence import upkeep_tables
from pheasant.sync.cancellation import SOURCE_STALE_SECONDS
from pheasant.upkeep import pressure, rules

logger = logging.getLogger(__name__)

LATEST = "measured"
SIZES = "sizes"
DAYS_KEPT = 90
DOCUMENTS = ("sources", "artifacts", "chunks", "chunks_fts", "symbols", "artifact_terms")
LINKS = ("graph_nodes", "graph_edges", "graph_nodes_fts")
VERSIONS = ("document_versions", "chunk_versions")

STUCK = (
    "SELECT r.id, r.source_id, r.task_id, r.mode, r.requested_at, r.claimed_at "
    "FROM sync_requests r WHERE r.state='claimed' AND r.claimed_at < ? "
    "AND NOT EXISTS (SELECT 1 FROM sync_runs s WHERE s.source_id=r.source_id "
    "AND s.heartbeat_at > ?) ORDER BY r.claimed_at LIMIT ?"
)


def stuck_requests(state: Any, minutes: float, now: datetime, limit: int = 500) -> list[dict]:
    claimed = (now - timedelta(minutes=minutes)).isoformat()
    alive = (now - timedelta(seconds=SOURCE_STALE_SECONDS)).isoformat()
    return [dict(row) for row in state.rows(STUCK, (claimed, alive, limit))]


def table_bytes(state: Any) -> dict[str, int]:
    rows = state.rows(
        "SELECT COALESCE(p.relname, c.relname) AS name, "
        "SUM(pg_total_relation_size(c.oid)) AS bytes FROM pg_class c "
        "JOIN pg_namespace n ON n.oid=c.relnamespace AND n.nspname=current_schema() "
        "LEFT JOIN pg_inherits i ON i.inhrelid=c.oid LEFT JOIN pg_class p ON p.oid=i.inhparent "
        "WHERE c.relkind='r' GROUP BY 1"
    )
    return {str(row["name"]): int(row["bytes"] or 0) for row in rows}


def storage(env: rules.Env) -> list[dict[str, Any]]:
    tables = table_bytes(env.state)
    base = Path(env.config.pheasant.state_path)
    history = [
        path
        for folder in (
            [p for p in (base / "graphs").iterdir() if p.is_dir()]
            if (base / "graphs").is_dir()
            else []
        )
        for path in folder.glob("graph.*.json.zst")
    ]
    held = env.state.rows(
        "SELECT COUNT(*) AS n, COALESCE(SUM(bytes),0) AS bytes, MIN(remove_after) AS next "
        "FROM upkeep_items WHERE state='held'"
    )[0]
    counts = env.state.rows(
        "SELECT (SELECT COUNT(*) FROM artifacts) AS documents, "
        "(SELECT COUNT(*) FROM chunks) AS passages"
    )[0]
    known = {*DOCUMENTS, *LINKS, *VERSIONS}
    kinds = [
        (
            "documents",
            "Documents and search",
            sum(tables.get(name, 0) for name in DOCUMENTS),
            int(counts["documents"]),
        ),
        ("links", "Links between documents", sum(tables.get(name, 0) for name in LINKS), None),
        ("versions", "Past versions", sum(tables.get(name, 0) for name in VERSIONS), None),
        ("vectors", "Vectors", rules.folder_size(base / "vectors"), int(counts["passages"])),
        ("media", "Images and pages", rules.folder_size(base / "media"), None),
        ("history", "Links history", sum(rules.folder_size(p) for p in history), len(history)),
        ("held", "Held, can be restored", int(held["bytes"]), int(held["n"])),
        (
            "exports",
            "Exports and packs",
            rules.folder_size(Path(env.config.pheasant.exports_path)),
            None,
        ),
        (
            "bookkeeping",
            "Logs and bookkeeping",
            sum(size for name, size in tables.items() if name not in known),
            None,
        ),
    ]
    return [
        {
            "kind": kind,
            "label": label,
            "bytes": size,
            "count": count,
            **({"next_leaves_at": held["next"]} if kind == "held" and held["next"] else {}),
        }
        for kind, label, size, count in kinds
    ]


def days_left(points: list[dict[str, Any]], percent: float) -> float | None:
    if len(points) < 2:
        return None
    first, last = points[0], points[-1]
    began = datetime.fromisoformat(first["at"])
    ended = datetime.fromisoformat(last["at"])
    span = (ended - began).total_seconds() / 86400
    grown = float(last["used"]) - float(first["used"])
    if span < 1.0 or grown <= 0:
        return None
    room = float(last["total"]) * percent / 100.0 - float(last["used"])
    return round(max(0.0, room / (grown / span)), 1)


def _daily(env: rules.Env, kinds: list[dict[str, Any]], disks: list[pressure.Disk]) -> dict:
    held = upkeep_tables.load(env.state, SIZES)
    day = env.now.date().isoformat()
    days = dict(held.get("days") or {})
    today = dict(days.get(day) or {})
    for kind in kinds:
        today[kind["kind"]] = max(int(today.get(kind["kind"], 0)), int(kind["bytes"]))
    days[day] = today
    for old in sorted(days)[:-DAYS_KEPT]:
        del days[old]
    used = dict(held.get("disks") or {})
    for disk in disks:
        points = [p for p in used.get(disk.kind, []) if p["at"][:13] != env.now.isoformat()[:13]]
        oldest = (env.now - timedelta(days=14)).isoformat()
        points = [p for p in points if p["at"] >= oldest]
        points.append(
            {
                "at": env.now.isoformat(timespec="seconds"),
                "used": disk.total - disk.free,
                "total": disk.total,
            }
        )
        used[disk.kind] = points
    data = {"days": days, "disks": used}
    upkeep_tables.save(env.state, SIZES, data, now=env.now)
    return data


def describe_disk(
    config: Any, disk: pressure.Disk, points: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    settings = config.upkeep.disk
    left = days_left(points or [], float(settings.tidy_percent))
    level = pressure.level_of(disk, settings)
    if level == pressure.OK and left is not None and left < float(settings.days_left):
        level = pressure.TIDY
    return {
        "kind": disk.kind,
        "label": disk.label,
        "total_bytes": disk.total,
        "free_bytes": disk.free,
        "percent": round(disk.percent, 1),
        "level": level,
        "days_to_tidy_level": left,
    }


def describe_memory(config: Any) -> dict[str, Any]:
    found = pressure.memory()
    step = pressure.step(config)
    return {
        "limit_bytes": found.limit,
        "used_bytes": found.used,
        "percent": round(found.percent, 1) if found.percent is not None else None,
        "stalled_percent": found.stalled,
        "easing": step,
        "easing_detail": pressure.EASE[step] or None,
    }


def measure(env: rules.Env) -> dict[str, Any]:
    started = time.monotonic()
    kinds = storage(env)
    disks = pressure.disks(env.config, fresh=True)
    history = _daily(env, kinds, disks)
    stuck = stuck_requests(env.state, float(env.settings.stuck_minutes), env.now)
    result = {
        "at": env.now.isoformat(timespec="seconds"),
        "storage": kinds,
        "disks": [
            describe_disk(env.config, disk, history["disks"].get(disk.kind)) for disk in disks
        ],
        "memory": describe_memory(env.config),
        "stuck": {
            "count": len(stuck),
            "oldest_at": stuck[0]["claimed_at"] if stuck else None,
        },
    }
    result["seconds"] = round(time.monotonic() - started, 3)
    upkeep_tables.save(env.state, LATEST, result, now=env.now)
    return result


def now() -> datetime:
    return datetime.now(UTC)
