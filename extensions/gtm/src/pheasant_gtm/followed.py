from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.security.identity import current_identity
from pheasant.services.usage import is_operator
from pheasant_gtm import catalog_service, catalog_store
from pheasant_gtm import run_service as gtm
from pheasant_gtm.run_store import RunStore


WELL = ("complete", "published", "unchanged", "idle")
BADLY = ("failed", "stopped", "interrupted", "security_upgrade_required")


def of_run(run_id: str, says: str) -> dict[str, Any]:
    return {"says": says, "run": {"id": run_id}}


def of_company(source: str, company: str, says: str) -> dict[str, Any]:
    names = {"source": source, "company": company, "at": time.time()}
    return {"says": says, "run": {"id": f"{local_name(source)}/{company}", **names}}


def follow(context: Any, kb_id: str, run: Mapping[str, Any]) -> dict[str, Any]:
    state, micros = (_company if run.get("company") else _run)(context, kb_id, run)
    told = {"id": run["id"], "state": state, "link": "/gtm", **_ended(state)}
    return {**told, "cost": micros / 1_000_000} if is_operator(context.config) else told


def _ended(state: str) -> dict[str, bool]:
    return {"ended": state in (*WELL, *BADLY), "ok": state in WELL}


def _run(context: Any, kb_id: str, run: Mapping[str, Any]) -> tuple[str, int]:
    held = gtm.operation(context, kb_id, gtm.status, str(run["id"]))
    identity = current_identity()
    row = RunStore(context.state, kb_id, identity.principal if identity else "").get(str(run["id"]))
    spent = json.loads(row["payload_json"]).get("cost") if row else None
    return "paused" if held.get("paused") else held["phase"], int((spent or {}).get("micros", 0))


def _company(context: Any, kb_id: str, run: Mapping[str, Any]) -> tuple[str, int]:
    company, source = str(run["company"]), local_name(str(run["source"]))
    held = catalog_service.activity(context, source, kb_id)
    costs = catalog_store.company_costs(context.state, kb_id, "")
    micros = sum(
        one["micros"]
        for one in costs
        if one["company_id"] == company and local_name(one["source"]) == source
    )
    for one in (*held["companies"], *held["finished"]):
        ended_before = float(one.get("ended_at") or run.get("at") or 0) < float(run.get("at") or 0)
        if one["company_id"] == company and not ended_before:
            return one.get("outcome") or one["stage_label"], micros
    return "waiting" if company in held["waiting_companies"] else "idle", micros
