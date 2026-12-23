from __future__ import annotations

from typing import Any

from pheasant.packs.faults import PackFault
from pheasant.services import (
    ServiceContext,
    pack_follow,
    pack_open,
    pack_publish,
    pack_redact,
    pack_updates,
)
from pheasant.services.errors import InvalidRequest
from pheasant.services.pack_errors import from_fault

ACTIONS = ("check", "update", "rollback", "keep_note")
MANAGED = (
    "versions",
    "check",
    "update_pack",
    "rollback",
    "keep_note",
    "follow",
    "publish",
    "redact",
)
PUBLISH_FIELDS = (*pack_publish.SETTINGS, "confirm")


def describe(context: ServiceContext, knowledge_base: str) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    return {
        "knowledge_base": kb_id,
        **pack_publish.describe(context, kb_id),
        "opened": pack_open.state(context, kb_id),
    }


def badges(context: ServiceContext) -> dict[str, dict[str, Any]]:
    found = {}
    for row in context.state.rows("SELECT kb_id FROM opened_packs"):
        held = pack_open.state(context, str(row["kb_id"])) or {}
        found[str(row["kb_id"])] = {
            name: held.get(name)
            for name in ("mode", "status", "publisher", "version", "latest_version", "ends_at")
        }
    return found


def act(
    context: ServiceContext,
    jobs: Any,
    knowledge_base: str,
    action: str,
    pack: str | None = None,
    version: int | None = None,
    accept_worse: bool = False,
    item: str | None = None,
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    try:
        if action == "check":
            pack_updates.check(context, kb_id)
            return pack_open.state(context, kb_id) or {}
        if action == "update":
            return pack_updates.update(context, jobs, kb_id, pack=pack, accept_worse=accept_worse)
        if action == "rollback":
            return pack_updates.rollback(context, jobs, kb_id, version)
        if action == "keep_note":
            return pack_follow.clear_flag(context, kb_id, item or "")
    except PackFault as fault:
        raise from_fault(fault) from fault
    raise InvalidRequest(f"action is one of {', '.join(ACTIONS)}")


def settings(context: ServiceContext, knowledge_base: str, **changes: Any) -> dict[str, Any]:
    return pack_updates.settings(context, context.knowledge_base(knowledge_base), **changes)


def publish(
    context: ServiceContext, jobs: Any, knowledge_base: str, **given: Any
) -> dict[str, Any]:
    chosen = {name: value for name, value in given.items() if value is not None}
    try:
        request = pack_publish.with_settings(context, knowledge_base, chosen)
        return pack_publish.publish(context, jobs, request)
    except PackFault as fault:
        raise from_fault(fault) from fault


def manage(
    context: ServiceContext,
    jobs: Any,
    kb_id: str,
    action: str,
    source: str | None,
    given: dict[str, Any],
) -> dict[str, Any]:
    named = {
        "versions": (lambda: describe(context, kb_id), ()),
        "check": (lambda: act(context, jobs, kb_id, "check"), ()),
        "update_pack": (
            lambda: act(context, jobs, kb_id, "update", **given),
            ("pack", "accept_worse"),
        ),
        "rollback": (lambda: act(context, jobs, kb_id, "rollback", **given), ("version",)),
        "keep_note": (lambda: act(context, jobs, kb_id, "keep_note", **given), ("item",)),
        "follow": (
            lambda: settings(context, kb_id, **given),
            ("updates", "feed", "questions"),
        ),
        "publish": (lambda: publish(context, jobs, kb_id, **given), PUBLISH_FIELDS),
        "redact": (
            lambda: redact(context, kb_id, source or "", **given),
            ("documents", "reason"),
        ),
    }
    run, fields = named[action]
    unknown = sorted(set(given) - set(fields))
    if unknown:
        takes = ", ".join(fields) or "nothing"
        raise InvalidRequest(f"pack for {action} takes {takes}; got {', '.join(unknown)}")
    return run()


def redact(
    context: ServiceContext,
    knowledge_base: str,
    source: str,
    documents: list[str] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    return pack_redact.redact(context, kb_id, source, list(documents or []), reason)
