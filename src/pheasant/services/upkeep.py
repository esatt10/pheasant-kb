from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.deployment import memory_plan
from pheasant.persistence import upkeep_tables, workspace_scope
from pheasant.persistence.upkeep_tables import stamp
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant.services.upkeep_errors import (
    HeldItemGone,
    NewerCopyInPlace,
    PreviewNeeded,
    UnknownHeldItem,
)
from pheasant.upkeep import caretaker, items, measure, pressure, preview, registry, repairs, rules

logger = logging.getLogger(__name__)

HEALTHY = "healthy"
TIDYING = "tidying"
NEEDS_YOU = "needs_you"
WORDS = {HEALTHY: "Healthy", TIDYING: "Tidying", NEEDS_YOU: "Needs you"}
CACHE_SECONDS = 5.0
READ_SECONDS = 0.15
APPLY_WAIT_SECONDS = 25.0
LINK = "/admin?tab=health"

_cache: dict[str, Any] = {"at": 0.0, "value": None}


def forget() -> None:
    _cache.update(at=0.0, value=None)


def _whole_region(context: ServiceContext) -> bool:
    from pheasant.services import workspaces
    from pheasant.services.usage import is_operator

    if is_operator(context.config):
        return True
    return len(workspaces.directory(context)) <= 1


def _sees(context: ServiceContext, kb_id: str | None, whole: bool) -> bool:
    from pheasant.services import kb_scope

    if not kb_id or kb_id == context.config.knowledge_base_id:
        return whole
    row = kb_scope.lifecycle_row(context.state, kb_id)
    if row is None:
        return whole
    return kb_scope.visible(row, context.state, context.config)


def _read(context: ServiceContext) -> dict[str, Any]:
    state = context.state
    with workspace_scope.pool(), workspace_scope.system():
        held = {
            str(row["key"]): json.loads(row["data_json"])
            for row in state.rows("SELECT key, data_json FROM upkeep_state")
        }
        waiting = repairs.open_repairs(state, repairs.NEEDS_YOU)
        done = repairs.last_days(state, datetime.now(UTC))
    return {"state": held, "waiting": waiting, "repairs": done}


def _known(context: ServiceContext, database_ready: bool) -> dict[str, Any] | None:
    from pheasant.request_budget import activate

    now = time.monotonic()
    if _cache["value"] is not None and now - _cache["at"] < CACHE_SECONDS:
        return _cache["value"]
    if not database_ready:
        return _cache["value"]
    try:
        with activate(now + (READ_SECONDS if _cache["value"] is not None else 2.0)):
            _cache.update(value=_read(context), at=now)
    except Exception:  # noqa: BLE001 - the last measurement still answers
        logger.debug("Upkeep's last measurement could not be read", exc_info=True)
    return _cache["value"]


def health(context: ServiceContext, components: list[dict[str, Any]]) -> dict[str, Any]:
    config = context.config
    database_ready = all(p["state"] in ("ready", "warming") for p in components[:1])
    known = _known(context, database_ready) or {"state": {}, "waiting": [], "repairs": []}
    held = known["state"]
    whole = _whole_region(context) if database_ready else False
    measured = held.get(measure.LATEST) or {}
    room = pressure.machine()
    memory = measure.describe_memory(config)
    if room is not None:
        memory["machine_bytes"] = room[0]
        memory["machine_used_bytes"] = room[0] - room[1]
        memory["machine_percent"] = round(100.0 * (room[0] - room[1]) / room[0], 1)
    points = (held.get(measure.SIZES) or {}).get("disks") or {}
    disks = [
        measure.describe_disk(config, disk, points.get(disk.kind))
        for disk in pressure.disks(config)
    ]
    limits = memory_plan.comparison(room[0] if room else None)
    round_now = held.get(caretaker.ACTIVE) or {}
    needs = _needs(components, disks, limits, known["waiting"], held.get(caretaker.PROBLEMS))
    if not config.upkeep.enabled:
        needs = [need for need in needs if need["kind"] == "service"]
    busy = _recent(round_now.get("at"), 120) and bool(round_now.get("doing"))
    state = NEEDS_YOU if needs else TIDYING if busy or memory["easing"] else HEALTHY
    out: dict[str, Any] = {
        "health": state,
        "health_label": WORDS[state],
        "health_message": _sentence(state, needs, memory),
        "pressure": _pressure(disks, memory),
    }
    if not whole:
        return out
    return {
        **out,
        "needs": needs,
        "memory": memory,
        "memory_limits": limits,
        "disks": disks,
        "storage": measured.get("storage") or [],
        "stuck": measured.get("stuck") or {"count": 0, "oldest_at": None},
        "measured_at": measured.get("at"),
        "last_round": held.get(caretaker.ROUND),
        "repairs": known["repairs"],
    }


def _recent(moment: Any, seconds: float) -> bool:
    if not moment:
        return False
    return datetime.now(UTC) - datetime.fromisoformat(str(moment)) < timedelta(seconds=seconds)


def _needs(
    components: list[dict[str, Any]],
    disks: list[dict[str, Any]],
    limits: dict[str, Any] | None,
    waiting: list[dict[str, Any]],
    problems: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [
        {
            "id": f"service:{part['name']}",
            "kind": "service",
            "title": f"The {part['label'].lower()} is not answering",
            "detail": "Saved work is safe. Questions work again once it answers.",
        }
        for part in components
        if part["state"] == "unavailable"
    ]
    for disk in disks:
        if disk["level"] not in (pressure.PAUSE, pressure.REFUSE):
            continue
        full = disk["level"] == pressure.REFUSE
        out.append(
            {
                "id": f"disk:{disk['kind']}",
                "kind": "disk",
                "title": f"{disk['label']} is almost full",
                "detail": f"{disk['free_bytes'] / 1024**3:.1f} GB is left. "
                + (
                    "You can still ask and delete. New content waits."
                    if full
                    else "Asking and small changes work. Large loads and exports wait."
                ),
            }
        )
    if limits is not None and limits["too_high"]:
        out.append(
            {
                "id": "memory-limits",
                "kind": "memory_limits",
                "title": "Docker may use more memory than this computer can spare",
                "detail": f"The limits add up to {limits['limits_bytes'] / 1024**3:.1f} GB and "
                f"Docker has {limits['machine_bytes'] / 1024**3:.1f} GB.",
            }
        )
    causes: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for repair in waiting:
        causes.setdefault((repair["kind"], repair["cause"]), []).append(repair)
    for (kind, cause), group in causes.items():
        names = ", ".join(str(repair["subject"]) for repair in group[:3])
        more = f" and {len(group) - 3} more" if len(group) > 3 else ""
        tries = group[0]["tries"]
        out.append(
            {
                "id": f"repair:{group[0]['id']}",
                "kind": "repair",
                "title": f"{repairs.LABELS.get(kind, kind)}: {names}{more}",
                "detail": f"{cause.capitalize()}. Tried {tries} times today.",
                "repairs": [repair["id"] for repair in group],
                "last_at": max(str(repair["last_at"]) for repair in group),
            }
        )
    for problem in (problems or {}).get("items") or []:
        out.append(
            {
                "id": f"upkeep:{problem['id']}",
                "kind": "upkeep",
                "title": f"{problem['label']} could not be tidied",
                "detail": f"{problem['error']} Everything else was tidied, and it tries again.",
            }
        )
    return out


def _sentence(state: str, needs: list[dict[str, Any]], memory: dict[str, Any]) -> str:
    if state == NEEDS_YOU:
        down = any(need["kind"] == "service" for need in needs)
        start = "Part of Pheasant is not answering." if down else "Pheasant is working."
        count = "One thing needs" if len(needs) == 1 else f"{len(needs)} things need"
        return f"{start} {count} you."
    if state == TIDYING:
        if memory["easing"]:
            return f"Pheasant is working. Memory is short, so it is {memory['easing_detail']}."
        return "Pheasant is working and tidying up."
    return "Everything is working."


def _pressure(disks: list[dict[str, Any]], memory: dict[str, Any]) -> dict[str, Any] | None:
    worst = max(disks, key=lambda disk: pressure.LEVELS.index(disk["level"]), default=None)
    if worst is not None and worst["level"] == pressure.REFUSE:
        return {
            "kind": "disk",
            "level": worst["level"],
            "message": "You can still ask and delete. New content waits, because the disk is "
            "almost full.",
        }
    if worst is not None and worst["level"] == pressure.PAUSE:
        return {
            "kind": "disk",
            "level": worst["level"],
            "message": "Asking and small changes work as usual. Large loads and exports wait, "
            "because the disk is filling up.",
        }
    if memory["easing"]:
        return {
            "kind": "memory",
            "level": str(memory["easing"]),
            "message": "Asking works as usual. Loading continues more slowly, because this "
            "computer is short of memory.",
        }
    return None


def describe(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    whole = _whole_region(context)
    state = context.state
    with workspace_scope.pool(), workspace_scope.system():
        rows = items.listed(state, (items.HELD, items.RESTORING, items.MOVING))
        recent = [
            row
            for row in items.listed(state, (items.RESTORED,))
            if _recent(row["finished_at"], 86400)
        ]
        receipts = state.rows(
            "SELECT id, created_at, actor, action, entity_id, knowledge_base, details_json "
            "FROM audit_events WHERE entity_type='upkeep' ORDER BY created_at DESC LIMIT 100"
        )
        waiting = repairs.open_repairs(state, repairs.NEEDS_YOU, repairs.WORKING)
        first = upkeep_tables.load(state, caretaker.FIRST_LOOK).get("until")
        last = upkeep_tables.load(state, caretaker.ROUND)
    held = [preview.shown(row) for row in rows if _sees(context, row["kb_id"], whole)]
    settings = context.config.upkeep
    return {
        "enabled": bool(settings.enabled),
        "preview_until": first if first and first > stamp() else None,
        "rules": _rules(context) if whole else [],
        "kept": _kept() if whole else [],
        "held": held,
        "held_bytes": sum(entry["bytes"] for entry in held),
        "restored": [preview.shown(row) for row in recent if _sees(context, row["kb_id"], whole)],
        "receipts": [
            {
                "id": row["id"],
                "at": row["created_at"],
                "actor": row["actor"],
                "action": str(row["action"]).removeprefix("upkeep."),
                "item": row["entity_id"],
                **json.loads(row["details_json"] or "{}"),
            }
            for row in receipts
            if _sees(context, row["knowledge_base"], whole)
        ],
        "repairs": waiting if whole else [],
        "last_round": last if whole else None,
        "can_apply": _may_apply(context, whole),
    }


def _may_apply(context: ServiceContext, whole: bool) -> bool:
    from pheasant.security.authorization import allowed

    return whole and allowed("security.manage")


def _rules(context: ServiceContext) -> list[dict[str, Any]]:
    days = int(context.config.upkeep.hold_days)
    return [
        {"id": tidy.id, "label": tidy.label, "when": tidy.reason, "action": "goes by itself"}
        for tidy in rules.tidies(preview.extension_rules())
    ] + [
        {
            "id": rule.id,
            "label": rule.label,
            "when": rule.reason,
            "action": f"held for {days} days first",
        }
        for rule in rules.HOLDS
    ]


def _kept() -> list[dict[str, Any]]:
    seen: dict[tuple[str, str, str], int] = {}
    for kept in [*registry.tables().values(), *registry.folders().values()]:
        key = (kept.owner, kept.kind, kept.rule)
        seen[key] = seen.get(key, 0) + 1
    return [
        {"owner": owner, "kind": kind, "rule": rule, "stores": count}
        for (owner, kind, rule), count in seen.items()
    ]


def _largest(context: ServiceContext) -> list[dict[str, Any]]:
    rows = context.state.rows(
        "SELECT s.knowledge_base_id AS kb, SUM(a.size_bytes) AS bytes, COUNT(*) AS documents "
        "FROM artifacts a JOIN sources s ON s.id=a.source_id GROUP BY 1 "
        "ORDER BY 2 DESC NULLS LAST LIMIT 20"
    )
    return [
        {
            "knowledge_base": str(row["kb"]),
            "bytes": int(row["bytes"] or 0),
            "documents": int(row["documents"]),
        }
        for row in rows
        if str(row["kb"]) != context.config.knowledge_base_id
        and _sees(context, str(row["kb"]), True)
    ][:3]


def look(context: ServiceContext, *, at: datetime | None = None) -> dict[str, Any]:
    require_permission("security.manage")
    whole = _whole_region(context)
    if not whole:
        from pheasant.services.errors import OperatorRequired

        raise OperatorRequired("preview or start a tidy")
    env = rules.Env(context.config, context.state, (at or datetime.now(UTC)).replace(microsecond=0))
    with workspace_scope.pool(), workspace_scope.system():
        found = preview.build(env)
    for entry in found["to_hold"]:
        if not _sees(context, entry["knowledge_base"], True):
            entry["label"] = "An item of a private knowledge base"
            entry["knowledge_base"] = None
    return {
        **found,
        "applied": False,
        "your_call": _largest(context),
        "message": _preview_sentence(found),
    }


def _size(size: int) -> str:
    if size >= 1024**3:
        return f"{size / 1024**3:.1f} GB"
    if size >= 1024**2:
        return f"{size / 1024**2:.0f} MB"
    return f"{max(0, size) / 1024:.0f} KB"


def _preview_sentence(found: dict[str, Any]) -> str:
    now, later = found["frees_now_bytes"], found["holds_bytes"]
    if not found["goes_now"] and not found["to_hold"]:
        return "There is nothing to tidy."
    parts = []
    if found["goes_now"]:
        parts.append(f"free {_size(now)} now")
    if found["to_hold"]:
        parts.append(f"free {_size(later)} in {found['hold_days']} days")
    return f"This would {' and '.join(parts)}. Your documents, notes and saved work stay."


def _actor() -> str:
    identity = current_identity()
    return identity.principal if identity is not None and identity.principal else "operator"


def _ask(context: ServiceContext, action: str, data: dict[str, Any]) -> dict[str, Any]:
    request_id = uuid.uuid4().hex
    state = context.state
    with workspace_scope.pool(), workspace_scope.system():
        state.execute(
            "INSERT INTO upkeep_requests(id, action, data_json, actor, state, requested_at) "
            "VALUES(?,?,?,?,'asked',?)",
            (request_id, action, json.dumps(data), _actor(), stamp()),
        )
        until = time.monotonic() + APPLY_WAIT_SECONDS
        while time.monotonic() < until:
            row = state.rows(
                "SELECT state, result_json FROM upkeep_requests WHERE id=?", (request_id,)
            )[0]
            if row["state"] != "asked":
                forget()
                return {
                    "request": request_id,
                    "status": row["state"],
                    **json.loads(row["result_json"] or "{}"),
                }
            time.sleep(0.25)
    return {"request": request_id, "status": "asked"}


def run(context: ServiceContext, *, apply: bool = False, preview_id: str | None = None) -> dict:
    if not apply:
        return look(context)
    if not preview_id:
        raise PreviewNeeded()
    try:
        moment = preview.moment_of(preview_id)
    except preview.UnknownPreviewError as exc:
        raise InvalidRequest(str(exc)) from exc
    now_is = look(context, at=moment)
    if now_is["id"] != preview_id:
        fresh = look(context)
        return {**fresh, "changed": True, "message": "The list changed. " + fresh["message"]}
    done = _ask(context, "apply", {"preview": preview_id})
    if done.get("changed"):
        return {**look(context), "changed": True}
    return {"applied": done["status"] == "done", **done}


def _item(context: ServiceContext, item_id: str) -> dict[str, Any]:
    with workspace_scope.pool(), workspace_scope.system():
        item = items.get(context.state, item_id)
    if item is None or item["state"] == items.UNUSED:
        raise UnknownHeldItem(item_id)
    if not _sees(context, item["kb_id"], _whole_region(context)):
        raise UnknownHeldItem(item_id)
    return item


def restore(context: ServiceContext, item_id: str) -> dict[str, Any]:
    require_permission("sources.manage")
    item = _item(context, item_id)
    if item["state"] == items.RESTORED:
        return {"status": "done", "id": item_id, "state": items.RESTORED, "label": item["label"]}
    if item["state"] in (items.REMOVED, items.REMOVING):
        raise HeldItemGone(item["label"])
    done = _ask(context, "restore", {"id": item_id})
    if done.get("error") == "NewerCopyInPlaceError":
        raise NewerCopyInPlace(item["label"])
    if done.get("error") == "AlreadyRemovedError":
        raise HeldItemGone(item["label"])
    if item["rule"] == items.DELETED:
        from pheasant.services import holding

        holding.with_its_file(context, item_id)
    return {"id": item_id, "label": item["label"], **done}


def remove(context: ServiceContext, item_id: str) -> dict[str, Any]:
    require_permission("security.manage")
    item = _item(context, item_id)
    if item["state"] not in (items.HELD, items.REMOVING, items.REMOVED):
        raise UnknownHeldItem(item_id)
    return {"id": item_id, "label": item["label"], **_ask(context, "remove", {"id": item_id})}


def decide(context: ServiceContext, repair_ids: list[str], choice: str) -> dict[str, Any]:
    require_permission("security.manage")
    if choice not in ("again", "drop"):
        raise InvalidRequest("choice must be again or drop")
    changed = []
    for repair_id in repair_ids:
        row = repairs.decide(context.state, repair_id, choice, datetime.now(UTC))
        if row is None:
            continue
        changed.append(row["id"])
        if choice == "again":
            mode = "incremental" if row["kind"] == repairs.STUCK else "repair"
            _ask_quietly(context, {"source": row["subject"], "mode": mode})
    forget()
    return {"changed": changed, "choice": choice}


def _ask_quietly(context: ServiceContext, data: dict[str, Any]) -> None:
    context.state.execute(
        "INSERT INTO upkeep_requests(id, action, data_json, actor, state, requested_at) "
        "VALUES(?,?,?,?,'asked',?)",
        (uuid.uuid4().hex, "resync", json.dumps(data), _actor(), stamp()),
    )
