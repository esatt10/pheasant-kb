from __future__ import annotations

import json
import re
import time
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history.model import PRODUCTS, SESSION_GAP
from pheasant_capture.service import _principal

KEY = "ai_history"
DEFAULTS: dict[str, Any] = {
    "products": {name: False for name in PRODUCTS},
    "paused": False,
    "left_out": [],
    "other_people": [],
    "tool_output": False,
    "retention_days": None,
    "session_gap_minutes": int(SESSION_GAP / 60),
    "agent_address": False,
    "reminders": {},
    "bundle_folder": None,
    "suggestions_dismissed": [],
}
HOME = ("knowledge_base", "source", "address_id")


def fresh() -> dict[str, Any]:
    return json.loads(json.dumps(DEFAULTS))


def _held(state: Any, principal: str) -> dict[str, Any]:
    rows = state.rows("SELECT settings_json FROM trail_settings WHERE principal=?", (principal,))
    return json.loads(rows[0]["settings_json"]) if rows else {}


def merged(held: dict[str, Any]) -> dict[str, Any]:
    out = fresh()
    own = held.get(KEY) or {}
    for name, value in own.items():
        if name == "products" and isinstance(value, dict):
            out["products"].update({k: bool(v) for k, v in value.items() if k in PRODUCTS})
        elif name in DEFAULTS or name in HOME:
            out[name] = value
    return out


def load(state: Any, principal: str) -> dict[str, Any]:
    return merged(_held(state, principal))


def save(state: Any, principal: str, value: dict[str, Any]) -> None:
    from pheasant_capture.trail import _iso

    state.execute(
        "INSERT INTO trail_settings(principal, private_owner, settings_json, updated_at)"
        " VALUES(?,?,?,?) ON CONFLICT(principal) DO UPDATE SET settings_json ="
        " (trail_settings.settings_json::jsonb || excluded.settings_json::jsonb)::text,"
        " updated_at=excluded.updated_at",
        (principal, principal, json.dumps({KEY: value}, sort_keys=True), _iso(time.time())),
    )


def _strings(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise InvalidRequest(f"{name} is a list of names or ids")
    return sorted({v.strip() for v in value if v.strip()})


def _checked(patch: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(patch) - set(DEFAULTS))
    if unknown:
        raise InvalidRequest(f"unknown AI history settings: {', '.join(unknown)}")
    out = dict(patch)
    if "products" in out:
        named = out["products"]
        if not isinstance(named, dict) or set(named) - set(PRODUCTS):
            raise InvalidRequest(f"products are {', '.join(PRODUCTS)}, each true or false")
        out["products"] = {k: bool(v) for k, v in named.items()}
    for name in ("left_out", "other_people", "suggestions_dismissed"):
        if name in out:
            out[name] = _strings(out[name], name)
    for name in ("paused", "tool_output", "agent_address"):
        if name in out:
            out[name] = bool(out[name])
    if out.get("retention_days") is not None and not 1 <= int(out["retention_days"]) <= 3650:
        raise InvalidRequest("retention_days is between 1 and 3650, or null to keep everything")
    if out.get("bundle_folder") is not None:
        out["bundle_folder"] = str(out["bundle_folder"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}", out["bundle_folder"]):
            raise InvalidRequest("bundle_folder is a plain folder name, or null for none")
    if "session_gap_minutes" in out and not 5 <= int(out["session_gap_minutes"]) <= 1440:
        raise InvalidRequest("session_gap_minutes is between 5 and 1440")
    if "reminders" in out:
        reminders = out["reminders"]
        if not isinstance(reminders, dict) or set(reminders) - set(PRODUCTS):
            raise InvalidRequest("reminders names products, each with a number of days or null")
        out["reminders"] = {k: int(v) for k, v in reminders.items() if v}
        if any(not 1 <= v <= 365 for v in out["reminders"].values()):
            raise InvalidRequest("a reminder is every 1 to 365 days")
    return out


def view(value: dict[str, Any]) -> dict[str, Any]:
    out = {name: value[name] for name in DEFAULTS}
    on = value["agent_address"] and value.get("address_id")
    out["agent_card"] = f"/a2a/{value['address_id']}/.well-known/agent-card.json" if on else None
    return out


def get(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    return view(load(context.state, _principal()))


def put(context: ServiceContext, patch: dict[str, Any]) -> dict[str, Any]:
    require_permission("knowledge.use")
    from pheasant.services import audit
    from pheasant_capture.ai_history import agent_address, bundle, home

    principal = _principal()
    checked = _checked(dict(patch or {}))
    before = load(context.state, principal)
    after = json.loads(json.dumps(before))
    for name, value in checked.items():
        if name in ("products", "reminders"):
            after[name] = {**after[name], **value}
            if name == "reminders":
                after[name] = {
                    k: v for k, v in after[name].items() if k in value or k in before[name]
                }
                for gone in [k for k, v in (patch.get("reminders") or {}).items() if not v]:
                    after[name].pop(gone, None)
        else:
            after[name] = value
    if any(after["products"].values()) and not after.get("source"):
        after.update(home.ensure(context, principal))
    if after["agent_address"] and not after.get("address_id"):
        after["address_id"] = agent_address.new_address()
    changed = sorted(k for k in DEFAULTS if before.get(k) != after.get(k))
    save(context.state, principal, after)
    if changed:
        audit.record(
            context.state,
            "ai_history.settings_changed",
            "ai_history",
            principal,
            details={"changed": changed, "products": after["products"]},
            actor=principal,
        )
    if "bundle_folder" in changed:
        bundle.drop_folder(context.config, principal)
    if "agent_address" in changed and not after["agent_address"]:
        home.close_address(context, after)
    return {**view(after), "changed": changed}
