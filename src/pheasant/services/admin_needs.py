from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from pheasant.security.authorization import PermissionDenied, allowed, require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import ServiceError

logger = logging.getLogger(__name__)
SHARE = 80.0
Found = dict[str, Any] | None


def _many(count: int, one: str, more: str) -> str:
    return f"{count:,} {one if count == 1 else more}"


def _need(name: str, says: str, link: str, urgent: bool = False) -> Found:
    return {"name": name, "says": says, "link": link, "urgent": urgent}


def _suspended(context: ServiceContext) -> Found:
    from pheasant.telemetry import spend

    if not spend.read_controls(context.config, context.state).get("suspended"):
        return None
    return _need("suspended", "Access is switched off for everyone", "/admin?tab=controls", True)


def _spending(context: ServiceContext) -> Found:
    from pheasant.services import region_controls

    told = region_controls.describe(context)["spend"]
    used = told["percent_used"]
    if not told["enforced"] or used is None or used < SHARE:
        return None
    says = f"{used:.0f}% of this month's spending limit is used"
    return _need("spending", says, "/admin?tab=limits", used >= 100)


def _sources(context: ServiceContext) -> Found:
    from pheasant.services import kb_scope
    from pheasant.sync import failures

    kb_id = context.knowledge_base()
    rows = [{"s": name} for name in failures.paused(context.state)]
    held = kb_scope.visible_rows(context, kb_id, rows, key="s")
    if not held:
        return None
    says = _many(len(held), "source stopped", "sources stopped") + " after failing three times"
    return _need("sources", says, "/syncs", True)


def _findings(context: ServiceContext) -> Found:
    from pheasant.persistence import guard_tables

    rows = guard_tables.finding_rows(context.state, context.knowledge_base(), status="open")
    if not rows:
        return None
    says = _many(len(rows), "sensitive finding", "sensitive findings") + " to look at"
    return _need("guard", says, "/admin?tab=guard")


def _conflicts(context: ServiceContext) -> Found:
    from pheasant.services import conflicts

    total = conflicts.list_conflicts(context, limit=1)["total"]
    if not total:
        return None
    says = _many(total, "disagreement", "disagreements") + " between sources to settle"
    return _need("conflicts", says, "/admin?tab=answers")


def _proposals(context: ServiceContext) -> Found:
    from pheasant.services import proposals

    told = proposals.list_proposals(context, limit=1)
    waiting = int(told["counts"].get("pending") or 0) if told["can_review"] else 0
    if not waiting:
        return None
    says = _many(waiting, "proposed record", "proposed records") + " to review"
    return _need("proposals", says, "/artifacts")


def _wiki(context: ServiceContext) -> Found:
    from pheasant.services import wiki

    told = wiki.status(context)
    if not told["enabled"] or not told["held"]:
        return None
    says = _many(int(told["held"]), "wiki page", "wiki pages") + " to publish or drop"
    return _need("wiki", says, "/wiki?view=held")


def _stewards(context: ServiceContext) -> Found:
    from pheasant.services import stewardship

    waiting = len(stewardship.list_suggestions(context)["suggestions"])
    if not waiting:
        return None
    says = _many(waiting, "suggested owner", "suggested owners") + " to confirm"
    return _need("stewards", says, "/sources")


CHECKS: tuple[tuple[str, Callable[[ServiceContext], Found]], ...] = (
    ("security.manage", _suspended),
    ("security.manage", _spending),
    ("sources.manage", _sources),
    ("settings.manage", _findings),
    ("settings.manage", _conflicts),
    ("artifacts.manage", _proposals),
    ("sources.manage", _stewards),
    ("artifacts.manage", _wiki),
)


def needs(context: ServiceContext) -> dict[str, Any]:
    require_permission("settings.manage")
    found, unread = [], []
    for permission, check in CHECKS:
        if not allowed(permission):
            continue
        try:
            one = check(context)
        except (ServiceError, PermissionDenied):
            continue
        except Exception:  # noqa: BLE001 - one broken check never hides the others
            logger.warning("an Admin check could not be read", exc_info=True)
            unread.append(check.__name__.strip("_"))
            continue
        if one is not None:
            found.append(one)
    found.sort(key=lambda one: not one["urgent"])
    return {"needs": found, "unread": unread}
