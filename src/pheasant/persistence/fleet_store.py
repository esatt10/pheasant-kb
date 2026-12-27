from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import cache_key
from pheasant.persistence.usage_ledger import USAGE_SCHEMA

FREE, CLAIMED = "free", "claimed"
PLACEMENTS = ("fill_first", "spread")
OPEN, APPROVED, DECLINED, FULFILLED = "open", "approved", "declined", "fulfilled"
RESOLUTIONS = (APPROVED, DECLINED, FULFILLED)
SNAPSHOT_SECONDS = 15.0
OPEN_RETRY_SECONDS = 60.0
logger = logging.getLogger(__name__)


class FleetDirectoryUnavailable(RuntimeError):
    pass


FLEET_SCHEMA = (
    """\
CREATE TABLE IF NOT EXISTS fleet_slots (
  slot TEXT PRIMARY KEY,
  kb_id TEXT NOT NULL,
  url TEXT,
  status TEXT NOT NULL,
  name TEXT,
  description TEXT,
  admins_json TEXT,
  claimed_by TEXT,
  claimed_at TEXT,
  registered_at TEXT NOT NULL,
  heartbeat_at TEXT NOT NULL,
  version TEXT,
  documents INTEGER,
  indexed_bytes INTEGER,
  limit_gb REAL
);
CREATE TABLE IF NOT EXISTS fleet_requests (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  slot TEXT NOT NULL,
  requested_by TEXT NOT NULL,
  tenant_id TEXT,
  quantity INTEGER NOT NULL,
  reason TEXT,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  resolved_at TEXT,
  resolved_by TEXT,
  note TEXT
);
CREATE TABLE IF NOT EXISTS fleet_workspaces (
  workspace_id TEXT PRIMARY KEY,
  slot TEXT NOT NULL,
  tenant_id TEXT,
  placed_at TEXT NOT NULL
);
"""
    + USAGE_SCHEMA
)

_SLOT_COLUMNS = (
    "slot,kb_id,url,status,name,description,admins_json,claimed_by,claimed_at,"
    "registered_at,heartbeat_at,version,documents,indexed_bytes,limit_gb"
)
_REQUEST_COLUMNS = (
    "id,kind,slot,requested_by,tenant_id,quantity,reason,status,created_at,"
    "resolved_at,resolved_by,note"
)
_LOCK = threading.Lock()
_STORES: dict[str, Any] = {}
_FAILED: dict[str, tuple[float, str]] = {}
_ADMINS: dict[tuple[int, str], tuple[float, list[dict[str, Any]]]] = {}


FLEET_TABLES = ("fleet_slots", "fleet_requests", "fleet_workspaces")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def open_store(config: Any) -> Any | None:
    fleet = getattr(config, "fleet", None)
    if fleet is None or not fleet.enabled or not str(fleet.slot).strip():
        return None
    dsn = os.environ.get(str(fleet.dsn_env or ""), "").strip()
    target = dsn
    if not target:
        return None
    with _LOCK:
        store = _STORES.get(target)
        if store is not None:
            return store
        from pheasant.persistence.backends import open_backend
        from pheasant.persistence.state_store import StateStore

        failed = _FAILED.get(target)
        if failed is not None and failed[0] > time.monotonic():
            raise FleetDirectoryUnavailable(failed[1])
        store = StateStore(backend=open_backend(dsn, pool_size=2, scoped=False))
        try:
            from pheasant.persistence import schema_check, usage_ledger

            if config.storage.manage_schema:
                store.backend.executescript(FLEET_SCHEMA)
                usage_ledger.protect(store)
            elif not all(schema_check.have(store, table) for table in FLEET_TABLES):
                raise schema_check.SchemaNotReady(
                    f"The fleet directory is not ready. Run `{schema_check.MIGRATE_COMMAND}` "
                    f"with {fleet.dsn_env} set to the login that owns it."
                )
        except Exception as exc:
            store.close()
            _FAILED[target] = (time.monotonic() + OPEN_RETRY_SECONDS, str(exc))
            logger.warning(
                "The fleet directory could not be opened; retrying in %d s: %s",
                int(OPEN_RETRY_SECONDS),
                exc,
            )
            raise
        _FAILED.pop(target, None)
        _STORES[target] = store
        return store


def close_all() -> None:
    with _LOCK:
        for store in _STORES.values():
            try:
                store.close()
            except Exception:  # noqa: BLE001, S110 - closing is best effort
                pass
        _STORES.clear()
        _FAILED.clear()
        _ADMINS.clear()


def _slot(row: Any) -> dict[str, Any]:
    record = dict(row)
    record["admins"] = json.loads(record.pop("admins_json", None) or "[]")
    return record


def register(  # noqa: PLR0913 - one argument per registered fact
    store: Any,
    *,
    slot: str,
    kb_id: str,
    url: str,
    claimed: bool,
    name: str | None,
    version: str | None,
    limit_gb: float | None,
) -> None:
    now = _now()
    store.execute(
        f"INSERT INTO fleet_slots({_SLOT_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(slot) DO UPDATE SET kb_id=excluded.kb_id, url=excluded.url, "
        "heartbeat_at=excluded.heartbeat_at, version=excluded.version, "
        "limit_gb=excluded.limit_gb",
        (
            slot,
            kb_id,
            url,
            CLAIMED if claimed else FREE,
            name if claimed else None,
            None,
            "[]",
            "operator" if claimed else None,
            now if claimed else None,
            now,
            now,
            version,
            None,
            None,
            limit_gb,
        ),
    )


def heartbeat(store: Any, slot: str, *, documents: int, indexed_bytes: int) -> None:
    store.execute(
        "UPDATE fleet_slots SET heartbeat_at=?, documents=?, indexed_bytes=? WHERE slot=?",
        (_now(), documents, indexed_bytes, slot),
    )


def slots(store: Any) -> list[dict[str, Any]]:
    return [
        _slot(row) for row in store.rows(f"SELECT {_SLOT_COLUMNS} FROM fleet_slots ORDER BY slot")
    ]


def get_slot(store: Any, slot: str) -> dict[str, Any] | None:
    found = store.rows(f"SELECT {_SLOT_COLUMNS} FROM fleet_slots WHERE slot=?", (slot,))
    return _slot(found[0]) if found else None


def claim(
    store: Any, *, name: str, description: str, admins: list[dict[str, Any]], claimed_by: str
) -> dict[str, Any] | None:
    for _attempt in range(8):
        free = store.rows(
            "SELECT slot FROM fleet_slots WHERE status=? ORDER BY slot LIMIT 1", (FREE,)
        )
        if not free:
            return None
        won = store.execute_returning(
            "UPDATE fleet_slots SET status=?, name=?, description=?, admins_json=?, "
            "claimed_by=?, claimed_at=? WHERE slot=? AND status=? RETURNING slot",
            (
                CLAIMED,
                name,
                description,
                json.dumps(admins),
                claimed_by,
                _now(),
                free[0]["slot"],
                FREE,
            ),
        )
        if won:
            with _LOCK:
                _ADMINS.clear()
            return get_slot(store, str(free[0]["slot"]))
    return None


def set_admins(store: Any, slot: str, admins: list[dict[str, Any]]) -> None:
    store.execute("UPDATE fleet_slots SET admins_json=? WHERE slot=?", (json.dumps(admins), slot))
    with _LOCK:
        _ADMINS.clear()


def admins(store: Any, slot: str) -> list[dict[str, Any]]:
    key, now = (cache_key.of(store), slot), time.monotonic()
    with _LOCK:
        cached = _ADMINS.get(key)
    if cached and cached[0] > now:
        return cached[1]
    row = get_slot(store, slot)
    found = list(row["admins"]) if row else []
    with _LOCK:
        _ADMINS[key] = (now + SNAPSHOT_SECONDS, found)
    return found


def slot_admins(config: Any) -> list[dict[str, Any]]:
    fleet = getattr(config, "fleet", None)
    if fleet is None or not fleet.enabled:
        return []
    try:
        store = open_store(config)
        return admins(store, str(fleet.slot)) if store is not None else []
    except Exception:  # noqa: BLE001 - a directory that is down must not sign anyone out wrongly
        return []


def admin_tenants(config: Any) -> set[str]:
    return {str(a.get("tenant_id") or "") for a in slot_admins(config)} - {""}


def add_request(  # noqa: PLR0913 - one argument per column
    store: Any,
    *,
    kind: str,
    slot: str,
    requested_by: str,
    tenant_id: str,
    quantity: int,
    reason: str,
) -> dict[str, Any]:
    identifier = f"fr_{secrets.token_hex(6)}"
    store.execute(
        f"INSERT INTO fleet_requests({_REQUEST_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (identifier, kind, slot, requested_by, tenant_id, quantity, reason, OPEN, _now())
        + (None, None, None),
    )
    return get_request(store, identifier) or {}


def get_request(store: Any, identifier: str) -> dict[str, Any] | None:
    found = store.rows(f"SELECT {_REQUEST_COLUMNS} FROM fleet_requests WHERE id=?", (identifier,))
    return dict(found[0]) if found else None


def requests(store: Any) -> list[dict[str, Any]]:
    found = store.rows(
        f"SELECT {_REQUEST_COLUMNS} FROM fleet_requests ORDER BY created_at DESC, id"
    )
    return [dict(row) for row in found]


def resolve_request(
    store: Any, identifier: str, *, status: str, resolved_by: str, note: str
) -> dict[str, Any] | None:
    store.execute(
        "UPDATE fleet_requests SET status=?, resolved_at=?, resolved_by=?, note=? WHERE id=?",
        (status, _now(), resolved_by, note, identifier),
    )
    return get_request(store, identifier)


def placements(store: Any) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in store.rows(
            "SELECT workspace_id, slot, tenant_id, placed_at FROM fleet_workspaces "
            "ORDER BY slot, workspace_id"
        )
    ]


def placement_of(store: Any, workspace_id: str) -> dict[str, Any] | None:
    found = store.rows(
        "SELECT workspace_id, slot, tenant_id, placed_at FROM fleet_workspaces "
        "WHERE workspace_id=?",
        (workspace_id,),
    )
    return dict(found[0]) if found else None


def workspace_counts(store: Any) -> dict[str, int]:
    return {
        str(row["slot"]): int(row["n"])
        for row in store.rows("SELECT slot, COUNT(*) AS n FROM fleet_workspaces GROUP BY slot")
    }


def record_placement(
    store: Any, workspace_id: str, slot: str, tenant_id: str | None, unit_capacity: int
) -> bool:
    store.execute(
        "INSERT INTO fleet_workspaces(workspace_id, slot, tenant_id, placed_at) "
        "SELECT ?, ?, ?, ? WHERE (SELECT COUNT(*) FROM fleet_workspaces WHERE slot=?) < ? "
        "ON CONFLICT(workspace_id) DO NOTHING",
        (workspace_id, slot, tenant_id or None, _now(), slot, unit_capacity),
    )
    placed = placement_of(store, workspace_id)
    return placed is not None and placed["slot"] == slot


def choose_slot(
    candidates: list[str], counts: dict[str, int], unit_capacity: int, strategy: str
) -> str | None:
    open_slots = [slot for slot in sorted(candidates) if counts.get(slot, 0) < unit_capacity]
    if not open_slots:
        return None
    if strategy == "spread":
        return min(open_slots, key=lambda slot: (counts.get(slot, 0), slot))
    return min(open_slots, key=lambda slot: (-counts.get(slot, 0), slot))


def place(
    store: Any, workspace_id: str, tenant_id: str | None, unit_capacity: int, strategy: str
) -> dict[str, Any] | None:
    existing = placement_of(store, workspace_id)
    if existing is not None:
        return existing
    candidates = [str(slot["slot"]) for slot in slots(store)]
    for _attempt in range(8):
        chosen = choose_slot(candidates, workspace_counts(store), unit_capacity, strategy)
        if chosen is None:
            return None
        if record_placement(store, workspace_id, chosen, tenant_id, unit_capacity):
            return placement_of(store, workspace_id)
        existing = placement_of(store, workspace_id)
        if existing is not None:
            return existing
    return None
