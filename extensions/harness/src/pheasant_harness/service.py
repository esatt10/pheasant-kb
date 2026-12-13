"""Harness operations, implemented once. HTTP and MCP are adapters over these."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any

from pheasant.security.authorization import allowed
from pheasant.security.identity import current_identity
from pheasant.services.inventory import ARTIFACT_SCOPE, MEMORY_ARTIFACT_TYPE
from pheasant_harness import connections as connections_mod
from pheasant_harness import discovery as discovery_mod
from pheasant_harness import investigate, python_sandbox, runner
from pheasant_harness import outputs as outputs_mod
from pheasant_harness.broker import TOOLS
from pheasant_harness.common import (
    POLICY_VERSION,
    WORKFLOW_VERSION,
    AccessDenied,
    HarnessError,
    NotFound,
)
from pheasant_harness.context import harness_for
from pheasant_harness.coordinator import Coordinator
from pheasant_harness.delivery import ADAPTERS
from pheasant_harness.models import (
    ApprovalRequest,
    ConnectionPolicyRequest,
    DiscoverRequest,
    GrepRequest,
    ReadRequest,
    RegisterRequest,
    ResumeRequest,
    StartRequest,
)
from pheasant_harness.planner import default_criteria
from pheasant_harness.registry import indexed_source_uri
from pheasant_harness.sandbox import isolation_manifest
from pheasant_harness.verify import GRADER_VERSION


def actor() -> str:
    identity = current_identity()
    return identity.principal if identity else "local"


def is_operator() -> bool:
    return allowed("security.manage") or allowed("settings.manage")


def _llm(services: Any):
    try:
        from pheasant.assistant.answering import resolve_llm

        return resolve_llm(services.config)
    except Exception:  # noqa: BLE001 - no model is the standalone default
        return None


def _coordinator(services: Any) -> Coordinator:
    return Coordinator(harness_for(services), llm=_llm(services))


def _kb(services: Any, knowledge_base: str | None) -> None:
    services.knowledge_base(knowledge_base)


def _pooled(services: Any, knowledge_base: str | None = None) -> str:
    """The pooled knowledge base a call runs in, or "" for the configured one."""

    kb_id = services.knowledge_base(knowledge_base)
    return "" if kb_id == services.config.knowledge_base_id else kb_id


# -- registry ------------------------------------------------------------------


def _direct(purpose: str):
    """Requests a person makes through the API are audited as theirs."""
    return connections_mod.caller(actor=actor(), purpose=purpose)


def register(services: Any, request: RegisterRequest, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    with _direct("register"):
        return _register(services, request)


def _register(services: Any, request: RegisterRequest) -> dict:
    return harness_for(services).registry.register(
        request.uri,
        actor(),
        resolver=request.resolver,
        label=request.label,
        scope=request.scope,
        freshness_policy=request.freshness_policy,
        operations=request.operations,
        classification=request.classification,
    )


def registrations(services: Any, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    return {"registrations": harness_for(services).registry.list(actor())}


def may_register_indexed_sources(services: Any) -> bool:
    acl = bool(getattr(getattr(services.config, "security", None), "acl_enforced", False))
    return not acl or allowed("sources.manage")


def _indexed_sources(services: Any) -> dict[str, str | None]:
    harness = harness_for(services)
    rows = harness.state.rows(
        "SELECT DISTINCT s.name FROM sources s JOIN artifacts a ON a.source_id = s.id "
        f"WHERE {ARTIFACT_SCOPE} ORDER BY s.name",
        (MEMORY_ARTIFACT_TYPE,),
    )
    authorized = {
        reg["scope"]["source"]: reg["id"]
        for reg in harness.registry.list(actor())
        if reg["resolver"] == "pheasant"
        and reg["authorized"]
        and not reg["scope"].get("prefix")
        and {"resolve", "read"}.issubset(reg["operations"])
    }
    may_register = may_register_indexed_sources(services)
    return {
        row["name"]: authorized.get(row["name"])
        for row in rows
        if may_register or row["name"] in authorized
    }


def kb_sources(services: Any) -> dict:
    _kb(services, None)
    return {"sources": list(_indexed_sources(services))}


def resolve(
    services: Any,
    registration_id: str,
    version_selector: str | None = None,
    knowledge_base: str | None = None,
) -> dict:
    _kb(services, knowledge_base)
    with _direct("resolve"):
        revision = harness_for(services).registry.resolve(
            registration_id, actor(), version_selector
        )
    return {
        **revision.handle(),
        "unreadable": [e["path"] for e in revision.entries if e["kind"] == "unreadable"],
    }


def set_grant(
    services: Any,
    registration_id: str,
    principal: str,
    granted: bool,
    knowledge_base: str | None = None,
) -> dict:
    _kb(services, knowledge_base)
    registry = harness_for(services).registry
    reg = (
        registry.require(registration_id, actor(), "resolve")
        if not is_operator()
        else registry.get(registration_id)
    )
    if granted:
        registry.grant(reg.id, principal, actor())
        return {"registration_id": reg.id, "principal": principal, "granted": True}
    return registry.revoke(reg.id, principal)


# -- direct inspection -----------------------------------------------------------


def _revision(services, registration_id: str, revision: str | None):
    harness = harness_for(services)
    if revision:
        return harness.registry.revision(registration_id, revision, actor())
    return harness.registry.resolve(registration_id, actor())


def enumerate_entries(
    services: Any,
    registration_id: str,
    revision: str | None = None,
    prefix: str = "",
    cursor: str | None = None,
    limit: int = 200,
    knowledge_base: str | None = None,
) -> dict:
    _kb(services, knowledge_base)
    harness = harness_for(services)
    harness.registry.require(registration_id, actor(), "enumerate")
    with _direct("enumerate"):
        return investigate.enumerate_entries(
            _revision(services, registration_id, revision), prefix, cursor, limit
        )


def grep(services: Any, request: GrepRequest, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    harness = harness_for(services)
    reg = harness.registry.require(request.registration_id, actor(), "grep")
    with _direct("grep"):
        return investigate.grep(
            harness.registry.resolver(reg),
            _revision(services, reg.id, request.revision),
            request.pattern,
            request.options,
            request.cursor,
        )


def read(services: Any, request: ReadRequest, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    harness = harness_for(services)
    reg = harness.registry.require(request.registration_id, actor(), "read")
    with _direct("read"):
        return investigate.read_range(
            harness.registry.resolver(reg),
            _revision(services, reg.id, request.revision),
            request.path,
            request.start_line,
            request.end_line,
        )


def discover(services: Any, request: DiscoverRequest, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    harness = harness_for(services)
    regs = [
        harness.registry.get(r["id"]) for r in harness.registry.list(actor()) if r["authorized"]
    ]
    return discovery_mod.discover(
        harness,
        request.question,
        filters=request.filters,
        cursor=request.cursor,
        limit=request.limit,
        registrations=regs,
    )


# -- runs ----------------------------------------------------------------------------


def start_run(
    services: Any, request: StartRequest, knowledge_base: str | None = None, background: bool = True
) -> dict:
    _kb(services, knowledge_base)
    coordinator = _coordinator(services)
    with _direct("start"):
        run_request = request.request
        if request.source_names:
            selected = list(dict.fromkeys(request.source_names))
            available = _indexed_sources(services)
            if any(name not in available for name in selected):
                raise AccessDenied(
                    "A selected KB source is unavailable. Refresh the source picker."
                )
            registry = coordinator.harness.registry
            indexed_inputs = [
                available[name]
                or registry.register(indexed_source_uri(name), actor(), label=name)["id"]
                for name in selected
            ]
            run_request = run_request.model_copy(
                update={"inputs": list(dict.fromkeys([*run_request.inputs, *indexed_inputs]))}
            )
        status = coordinator.start(
            run_request,
            actor=actor(),
            client_key=request.client_key,
            tenant=request.request.tenant,
            knowledge_base=_pooled(services, knowledge_base) or None,
        )
    if background:
        runner.ensure_runner(coordinator.harness, coordinator.llm)
    return status


def _owned(services: Any, run_id: str) -> Coordinator:
    coordinator = _coordinator(services)
    run = coordinator.runs.get(run_id)
    if run["actor"] != actor() and not is_operator():
        raise NotFound(f"Unknown harness run: {run_id}")
    return coordinator


def list_runs(
    services: Any,
    limit: int = 50,
    knowledge_base: str | None = None,
    *,
    for_activity: bool = False,
) -> dict:
    _kb(services, knowledge_base)
    harness = harness_for(services)
    who = actor()
    rows = harness.runs.list(
        actor=None if is_operator() else who,
        limit=limit,
        activity_for=who if for_activity else None,
        knowledge_base=_pooled(services, knowledge_base),
    )
    return {
        "runs": [
            {
                "run_id": r["id"],
                "state": r["state"],
                "workload": r["workload"],
                "tenant": r["tenant"],
                "actor": r["actor"],
                "question": r["request"].get("question") or r["request"].get("q"),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "last_seq": r["last_seq"],
                "result_status": (r["result"] or {}).get("status"),
            }
            for r in rows
        ]
    }


#: A run's ledger state as an Activity state (``pheasant.services.activity``).
#: ``accepted`` is queued for the runner; ``waiting`` waits on something outside
#: the run (an approval, an uncertain effect someone must check).
_ACTIVITY_STATE = {
    "accepted": "waiting",
    "waiting": "waiting",
    "running": "running",
    "verifying": "running",
    "delivering": "running",
    "reconciling": "running",
}


_WAITING_DETAIL = "Waiting on a person or an outside system"


def activity_items(services: Any, limit: int = 50, knowledge_base: str | None = None) -> list[dict]:
    """Visible runs not dismissed by this viewer, in the Activity shape."""

    items = []
    for run in list_runs(services, limit=limit, knowledge_base=knowledge_base, for_activity=True)[
        "runs"
    ]:
        state = run["state"]
        done = state not in _ACTIVITY_STATE
        question = (run.get("question") or "").strip()
        items.append(
            {
                "id": run["run_id"],
                "kind": "run",
                "label": f"Harness: {question[:80]}" if question else f"Harness {run['workload']}",
                "state": "done" if done else _ACTIVITY_STATE[state],
                "outcome": state if done else None,
                "phase": state,
                "detail": _WAITING_DETAIL if state == "waiting" else None,
                "origin": "harness",
                "started_at": datetime.fromtimestamp(run["created_at"], UTC).isoformat(),
                "finished_at": datetime.fromtimestamp(run["updated_at"], UTC).isoformat()
                if done
                else None,
                "link": f"/harness?run={run['run_id']}",
            }
        )
    return items


def run_status(services: Any, run_id: str, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    return _owned(services, run_id).status(run_id)


REDACTED = "[withheld: the caller may no longer read this source]"


def _readable(services: Any) -> set[str]:
    registry = harness_for(services).registry
    who = actor()
    return {r["id"] for r in registry.list(who) if r["authorized"]}


def _redact(detail: dict, readable: set[str]) -> dict:
    """Derived data inherits its source's restrictions: revoked text leaves every view."""
    withheld = set()
    for item in detail["evidence"]:
        if item["registration_id"] and item["registration_id"] not in readable:
            item["extract"] = REDACTED
            item["flags"] = {**item["flags"], "withheld": True}
            withheld.add(item["id"])
    for step in detail["steps"]:
        reg_id = step["args"].get("registration_id")
        if reg_id and reg_id not in readable:
            step["observation"] = {"withheld": True}
    if withheld:
        detail["context_preview"] = REDACTED
    detail["withheld_evidence"] = sorted(withheld)
    return detail


def run_detail(services: Any, run_id: str, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    detail = _redact(coordinator.detail(run_id), _readable(services))
    detail["connection_calls"] = coordinator.harness.connections.calls(run_id=run_id, limit=500)
    detail["outputs"] = outputs_mod.outputs(coordinator.harness, coordinator.runs.get(run_id))
    return detail


def run_events(
    services: Any,
    run_id: str,
    after_seq: int = 0,
    limit: int = 500,
    knowledge_base: str | None = None,
) -> dict:
    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    events = coordinator.runs.events(run_id, after_seq, limit, operator=is_operator())
    return {
        "run_id": run_id,
        "events": events,
        "next_after_seq": events[-1]["seq"] if events else after_seq,
        "state": coordinator.runs.get(run_id)["state"],
    }


def run_outputs(services: Any, run_id: str, knowledge_base: str | None = None) -> dict:
    """What a run made and where it went: folder, full path, files as a tree."""
    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    return outputs_mod.outputs(coordinator.harness, coordinator.runs.get(run_id))


#: The longest one wait call holds a request: under common proxy idle limits.
WAIT_SECONDS = 55.0


def _wait_look(coordinator: Coordinator, run_id: str, after_seq: int) -> dict | None:
    """The wait's answer if something changed (new events, or the run ended), else None."""

    from pheasant_harness.store import TERMINAL_STATES

    run = coordinator.runs.get(run_id)
    events = coordinator.runs.events(run_id, after_seq, 500, operator=is_operator())
    if not events and run["state"] not in TERMINAL_STATES:
        return None
    return _wait_answer(coordinator, run_id, after_seq, events, timed_out=False)


def _wait_answer(
    coordinator: Coordinator, run_id: str, after_seq: int, events: list, *, timed_out: bool
) -> dict:
    return {
        "run_id": run_id,
        "events": events,
        "next_after_seq": events[-1]["seq"] if events else after_seq,
        "timed_out": timed_out,
        "status": coordinator.status(run_id),
    }


def wait_run(
    services: Any,
    run_id: str,
    after_seq: int = 0,
    timeout: float = 25.0,
    knowledge_base: str | None = None,
) -> dict:
    """Hold until the run's journal moves past ``after_seq``, it ends, or time runs out.

    An agent following a run polled ``harness_run_status`` in a loop. This is
    the same answer once something changed: the new events and the run's
    status, or ``timed_out`` when nothing did (call again with the same
    ``after_seq``). It waits on the journal's own notification
    (``journal_push``), re-reading at most every ``BACKSTOP_SECONDS``.
    """

    import time

    from pheasant_harness import journal_push

    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    deadline = time.monotonic() + max(0.0, min(float(timeout), WAIT_SECONDS))
    while True:
        found = _wait_look(coordinator, run_id, after_seq)
        if found is not None:
            return found
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _wait_answer(coordinator, run_id, after_seq, [], timed_out=True)
        journal_push.wait(run_id, after_seq, min(remaining, journal_push.BACKSTOP_SECONDS))


async def wait_run_async(
    services: Any,
    run_id: str,
    after_seq: int = 0,
    timeout: float = 25.0,
    knowledge_base: str | None = None,
) -> dict:
    """``wait_run`` for an event loop: reads in a thread, waits without one."""

    import asyncio
    import time

    from pheasant_harness import journal_push

    _kb(services, knowledge_base)
    coordinator = await asyncio.to_thread(_owned, services, run_id)
    deadline = time.monotonic() + max(0.0, min(float(timeout), WAIT_SECONDS))
    while True:
        found = await asyncio.to_thread(_wait_look, coordinator, run_id, after_seq)
        if found is not None:
            return found
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return await asyncio.to_thread(
                _wait_answer, coordinator, run_id, after_seq, [], timed_out=True
            )
        await journal_push.wait_async(
            run_id, after_seq, min(remaining, journal_push.BACKSTOP_SECONDS)
        )


def decide_approval(
    services: Any,
    run_id: str,
    operation_id: str,
    request: ApprovalRequest,
    knowledge_base: str | None = None,
) -> dict:
    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    with _direct("approval"):
        status = coordinator.decide_approval(
            run_id,
            operation_id,
            request.decision,
            actor(),
            operator=is_operator(),
            note=request.note,
        )
    if status["state"] == "delivering":
        runner.ensure_runner(coordinator.harness, coordinator.llm)
    return status


# -- connections -----------------------------------------------------------------------


def _require_policy_admin() -> None:
    from pheasant.security.authorization import allowed

    if not allowed("security.manage"):
        raise AccessDenied(
            "setting what the harness may do through a connection needs security.manage"
        )


def connections(services: Any, knowledge_base: str | None = None) -> dict:
    """Connected accounts, what the harness could do through each, and what it may."""
    _kb(services, knowledge_base)
    if not is_operator():
        raise AccessDenied("listing connections and their policies is an operator's view")
    gateway = harness_for(services).connections
    return {
        "connections": gateway.connections(),
        "actions": connections_mod.ACTIONS,
        "never": list(connections_mod.NEVER),
        "providers": {
            name: {
                "actions": list(cls.actions),
                "resource_grammar": cls.grammar,
                "download_hosts": list(cls.download_hosts),
            }
            for name, cls in connections_mod.ADAPTERS.items()
        },
        "defaults": {
            "limits": connections_mod.DEFAULT_LIMITS,
            "approval": connections_mod.DEFAULT_APPROVAL,
        },
    }


def set_connection_policy(
    services: Any,
    connection: str,
    request: ConnectionPolicyRequest,
    knowledge_base: str | None = None,
) -> dict:
    _kb(services, knowledge_base)
    _require_policy_admin()
    return harness_for(services).connections.set_policy(
        connection, request.model_dump(mode="json"), actor()
    )


def disable_connection_policy(
    services: Any, connection: str, knowledge_base: str | None = None
) -> dict:
    _kb(services, knowledge_base)
    _require_policy_admin()
    return harness_for(services).connections.disable(connection, actor())


def connection_policy_history(
    services: Any, connection: str, knowledge_base: str | None = None
) -> dict:
    _kb(services, knowledge_base)
    if not is_operator():
        raise AccessDenied("a connection's policy history is an operator's view")
    gateway = harness_for(services).connections
    if gateway.policy(connection) is None:
        raise NotFound(f"connection {connection!r} has no harness policy")
    return {"connection": connection, "versions": gateway.history(connection)}


def connection_calls(
    services: Any,
    run_id: str | None = None,
    connection: str | None = None,
    limit: int = 200,
    knowledge_base: str | None = None,
) -> dict:
    """Every request the harness made, or refused to make, through a connection."""
    _kb(services, knowledge_base)
    if run_id:
        _owned(services, run_id)
    elif not is_operator():
        raise AccessDenied("the region-wide connection audit is an operator's view; name a run")
    calls = harness_for(services).connections.calls(
        run_id=run_id, connection=connection, limit=limit
    )
    return {
        "calls": calls,
        "summary": {
            outcome: sum(1 for c in calls if c["outcome"] == outcome)
            for outcome in ("allowed", "cached", "denied", "failed")
        },
    }


def usable_connections(services: Any, knowledge_base: str | None = None) -> dict:
    """The connections a run may work through now, as a composer offers them.

    Only connections whose harness policy is enabled, with what each allows and
    the locations its resource patterns name. No limits, no audit, no secret:
    this is what a person picking a repository needs, not what an operator
    reviewing the policy does.
    """
    _kb(services, knowledge_base)
    gateway = harness_for(services).connections
    out = []
    for item in gateway.connections():
        policy = item.get("policy")
        if not item["supported"] or not policy or not policy["enabled"]:
            continue
        if item["status"] != "connected":
            continue
        out.append(
            {
                "name": item["name"],
                "provider": item["provider"],
                "account": item["account"],
                "actions": policy["actions"],
                "locations": connections_mod.suggestions(item["provider"], policy["resources"]),
                "write_resources": policy["write_resources"],
                "approval": policy["approval"],
                "resource_grammar": item["resource_grammar"],
            }
        )
    return {"connections": out}


def browse_connection(
    services: Any,
    connection: str,
    location: str = "",
    path: str = "",
    ref: str | None = None,
    knowledge_base: str | None = None,
) -> dict:
    """Branches, folders and files reachable through a connection, under its policy."""
    _kb(services, knowledge_base)
    with _direct("browse"):
        return connections_mod.browse(harness_for(services), connection, location, path, ref)


def attach_files(
    services: Any,
    files: list[tuple[str, bytes]],
    label: str | None = None,
    sync: bool = True,
    keep_in_uploads: bool = True,
    knowledge_base: str | None = None,
) -> dict:
    """Attach files to future runs; keep them in Pheasant's uploads source too."""
    from pheasant_harness import attachments

    _kb(services, knowledge_base)
    return attachments.attach(
        harness_for(services),
        files,
        actor(),
        label=label,
        sync=sync,
        keep_in_uploads=keep_in_uploads,
    )


def attachment_documents(
    services: Any, registration_id: str, knowledge_base: str | None = None
) -> dict:
    """The Pheasant document each file of an attachment became, with its metadata."""
    import json as _json

    from pheasant_harness import attachments

    _kb(services, knowledge_base)
    harness = harness_for(services)
    registration = harness.registry.get(registration_id)
    if registration.resolver != "attachment" or not harness.registry.authorized(
        registration, actor()
    ):
        raise NotFound(f"Unknown attachment: {registration_id}")
    batch = registration.scope.get("batch")
    entries = _json.loads(harness.blobs.get_text(registration.scope["manifest"]))
    landed = {row["path"]: row for row in attachments.uploads_for(harness, batch)}
    return {
        "registration_id": registration_id,
        "batch": batch,
        "files": [
            {
                key: entry.get(key)
                for key in (
                    "path",
                    "kind",
                    "size",
                    "mime_type",
                    "artifact_type",
                    "indexable",
                    "text_from",
                    "archive",
                    "derived_from",
                    "reason",
                )
            }
            | {"pheasant_document": (landed.get(entry["path"]) or {}).get("artifact_id")}
            for entry in entries
        ],
        "uploads": list(landed.values()),
    }


# -- telemetry -----------------------------------------------------------------------


def _require_telemetry_admin() -> None:
    from pheasant.security.authorization import allowed

    if not allowed("security.manage"):
        raise AccessDenied("harness telemetry spans every caller's runs and needs security.manage")


def telemetry(services: Any, window_hours: float = 168, knowledge_base: str | None = None) -> dict:
    """Runs, spend, checks, deliveries, connection calls and where telemetry goes (operator)."""
    from pheasant_harness import telemetry as telemetry_mod

    _kb(services, knowledge_base)
    _require_telemetry_admin()
    if not 0 < float(window_hours) <= 24 * 90:
        raise HarnessError("window_hours must be between 0 and 2160 (90 days)")
    return telemetry_mod.overview(harness_for(services), window_hours=float(window_hours))


def run_trace(services: Any, run_id: str, knowledge_base: str | None = None) -> dict:
    """One run's trace, span by span, as it is (or will be) exported."""
    from pheasant_harness import telemetry as telemetry_mod

    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    run = coordinator.runs.get(run_id)
    spans = telemetry_mod.run_spans(coordinator.harness, run)
    return {"run_id": run_id, "trace_id": telemetry_mod.trace_id(run_id), "spans": spans}


def test_telemetry(services: Any, destination: str, knowledge_base: str | None = None) -> dict:
    """Send one test signal to a telemetry destination and say what happened (operator)."""
    from pheasant_harness import telemetry as telemetry_mod

    _kb(services, knowledge_base)
    _require_telemetry_admin()
    try:
        return telemetry_mod.test_destination(harness_for(services), destination, actor())
    except ValueError as exc:
        raise HarnessError(str(exc)) from exc


def advance_run(services: Any, run_id: str, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    return _owned(services, run_id).tick(run_id)


def resume_run(
    services: Any, run_id: str, request: ResumeRequest, knowledge_base: str | None = None
) -> dict:
    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    status = coordinator.resume(run_id, actor(), request.input)
    runner.ensure_runner(coordinator.harness, coordinator.llm)
    return status


def cancel_run(services: Any, run_id: str, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    return _owned(services, run_id).cancel(run_id, actor())


def resolve_effect(
    services: Any,
    run_id: str,
    operation_id: str,
    disposition: str,
    knowledge_base: str | None = None,
) -> dict:
    _kb(services, knowledge_base)
    return _owned(services, run_id).resolve_effect(run_id, operation_id, disposition, actor())


def artifact(services: Any, run_id: str, digest: str, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    coordinator = _owned(services, run_id)
    rows = coordinator.harness.state.rows(
        "SELECT * FROM harness_artifacts WHERE run_id=? AND digest=?", (run_id, digest)
    )
    if not rows:
        raise NotFound(f"Unknown artifact {digest} in run {run_id}")
    row = rows[0]
    import json as _json

    cited = set(_json.loads(row["provenance_json"]).get("cites") or [])
    if cited:
        readable = _readable(services)
        sources = coordinator.harness.state.rows(
            "SELECT id, registration_id FROM harness_evidence WHERE run_id=?", (run_id,)
        )
        blocked = {
            r["registration_id"]
            for r in sources
            if r["id"] in cited and r["registration_id"] and r["registration_id"] not in readable
        }
        if blocked:
            raise AccessDenied(
                f"artifact {digest[:19]} is derived from sources you may no longer read"
            )
    data = coordinator.harness.blobs.get(digest.removeprefix("tree:"))
    textual = row["media_type"].startswith(
        ("text/", "application/json", "application/vnd.pheasant")
    )
    return {
        "digest": digest,
        "kind": row["kind"],
        "name": row["name"],
        "media_type": row["media_type"],
        "parent_digest": row["parent_digest"],
        "content": data.decode("utf-8", errors="replace") if textual else None,
        "content_base64": None if textual else base64.b64encode(data).decode(),
        "bytes": len(data),
    }


def integrity(services: Any, run_id: str, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    return _owned(services, run_id).integrity(run_id)


# -- operations ----------------------------------------------------------------------


def sandboxes(services: Any, run_id: str | None = None, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    return {
        "sandboxes": harness_for(services).sandboxes.list(run_id),
        "isolation": isolation_manifest(),
    }


def reap(services: Any, knowledge_base: str | None = None) -> dict:
    _kb(services, knowledge_base)
    return harness_for(services).sandboxes.reap()


def contract(services: Any, knowledge_base: str | None = None) -> dict:
    """What this harness supports, derived from the code that implements it."""
    _kb(services, knowledge_base)
    has_model = _llm(services) is not None
    return {
        "workflow_version": WORKFLOW_VERSION,
        "policy_version": POLICY_VERSION,
        "verifier": GRADER_VERSION,
        "tools": {
            name: {
                "args": sorted(spec["args"]),
                "effect": spec["effect"],
                "capability": spec["capability"],
            }
            for name, spec in TOOLS.items()
        },
        "workloads": {
            w: [
                c["id"]
                for c in default_criteria({"workload": w, "test_command": ["true"], "facts": [1]})
            ]
            for w in ("answer", "summarize", "build_content", "code_change")
        },
        "delivery_adapters": {
            name: cls(harness_for(services)).describe() for name, cls in ADAPTERS.items()
        },
        "resolvers": ["git", "folder", "pheasant", "connection", "attachment"],
        "connections": {
            "actions": connections_mod.ACTIONS,
            "never": list(connections_mod.NEVER),
            "providers": {
                name: {"actions": list(cls.actions), "resource_grammar": cls.grammar}
                for name, cls in connections_mod.ADAPTERS.items()
            },
            "default": "nothing: a connection is unusable until an operator sets its policy",
        },
        "isolation": isolation_manifest(),
        "states": [
            "accepted",
            "running",
            "waiting",
            "verifying",
            "delivering",
            "reconciling",
            "succeeded",
            "partial",
            "failed",
            "cancelled",
        ],
        "model_planner": has_model,
        "python_sandbox": has_model and python_sandbox.endpoint() is not None,
    }
