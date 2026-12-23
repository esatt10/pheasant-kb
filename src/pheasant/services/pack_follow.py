from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pheasant.persistence import pack_tables
from pheasant.services import ServiceContext
from pheasant.services.pack_errors import NotSubscribed, ReadOnlyPack

MOUNT = "mount"
SUBSCRIBE = "subscribe"
FOLLOWED = (MOUNT, SUBSCRIBE)
WARN_DAYS = 14
STALE_DAYS = 7


def held(context: ServiceContext, kb_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    rows = context.state.rows("SELECT * FROM opened_packs WHERE kb_id=?", (kb_id,))
    if not rows or rows[0]["mode"] not in FOLLOWED:
        raise NotSubscribed(kb_id)
    return dict(rows[0]), json.loads(rows[0]["detail_json"] or "{}")


def save(context: ServiceContext, kb_id: str, **changes: Any) -> dict[str, Any]:
    from pheasant.services.packs import now

    with context.state.conn:
        rows = context.state.conn.execute(
            "SELECT detail_json FROM opened_packs WHERE kb_id=? FOR UPDATE", (kb_id,)
        )
        found = list(rows)
        detail = json.loads(found[0]["detail_json"] or "{}") if found else {}
        for name, value in changes.items():
            if value is None:
                detail.pop(name, None)
            else:
                detail[name] = value
        context.state.conn.execute(
            "UPDATE opened_packs SET detail_json=?, updated_at=? WHERE kb_id=?",
            (json.dumps(detail), now(), kb_id),
        )
    pack_tables.forget_partial()
    return detail


def require_editable_source(context: ServiceContext, source: str) -> None:
    from pheasant.registry.kb_names import owner_of

    require_editable(context, owner_of(source, context.config.knowledge_base_id), source)


def require_editable(context: ServiceContext, kb_id: str, source: str | None = None) -> None:
    row = pack_tables.followed(context.state).get(kb_id)
    if row is None:
        return
    if source is not None and source not in (row["detail"].get("sources") or []):
        from pheasant.services import artifact_scope

        if artifact_scope.is_artifacts_source(source):
            return
    raise ReadOnlyPack(kb_id)


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def today() -> date:
    return datetime.now(UTC).date()


def over(detail: dict[str, Any]) -> bool:
    ends = _day((detail.get("terms") or {}).get("ends_at"))
    return ends is not None and ends <= today()


def _behind(moment: Any, days: int) -> bool:
    try:
        return datetime.fromisoformat(str(moment)) < datetime.now(UTC) - timedelta(days=days)
    except (TypeError, ValueError):
        return False


def _next(action: str, who: str = "anyone who can add sources", **more: Any) -> dict[str, Any]:
    return {"action": action, "who": who, **more}


def status(
    context: ServiceContext, row: dict[str, Any], detail: dict[str, Any]
) -> tuple[str, dict[str, Any] | None] | None:
    if row["mode"] not in FOLLOWED:
        return None
    terms = detail.get("terms") or {}
    latest = detail.get("latest") or {}
    version = int(detail.get("version") or 0)
    if over(detail):
        if detail.get("closed"):
            return "ended", _next("ask the publisher for a new pack", "the publisher")
        return "ended", _next("nothing: it stays as it was, without updates", "nobody")
    if detail.get("pending"):
        if detail.get("failed"):
            return "update waiting", _next("wait, or send the update again", "nobody")
        return "updating", _next("wait: the version you have keeps answering", "nobody")
    if detail.get("withdrawn_key"):
        return "key withdrawn", _next(
            "check the new key with the publisher, then trust it", "an Admin, signed in"
        )
    if detail.get("held_back"):
        was = detail["held_back"]
        return "update held", _next(
            f"version {was['version']} finds {was['after']:.0f}% of your questions' documents, "
            f"and this one {was['before']:.0f}%: update with accept_worse=true to take it"
        )
    if int(latest.get("version") or 0) > version and detail.get("skipped") != latest.get("version"):
        automatic = detail.get("updates") == "auto"
        return ("catching up" if automatic else "update ready"), _next(
            f"update to version {latest['version']}",
            "nobody" if automatic else "anyone who can add sources",
        )
    if flags(context, str(row["kb_id"]), limit=1):
        return "needs review", _next("read your notes whose source changed, then keep or fix them")
    if row["mode"] == SUBSCRIBE and _behind(detail.get("checked_at"), STALE_DAYS):
        return "stale", _next(f"it answers from version {version}; it checks again when online")
    if row["mode"] == SUBSCRIBE and detail.get("latest_expired"):
        return "can't confirm latest", _next(
            "the publisher's signed record is over 7 days old", "the publisher"
        )
    ends = _day(terms.get("ends_at"))
    if ends is not None and (ends - today()).days <= WARN_DAYS:
        after = "closes" if terms.get("at_end") == "lock" else "stays, without updates"
        return "ending soon", _next(f"it ends on {ends.isoformat()} and then {after}")
    if detail.get("redaction") and not _behind(detail["redaction"]["at"], WARN_DAYS):
        return "redaction applied", None
    return None


def flags(context: ServiceContext, kb_id: str, limit: int = 100) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in context.state.rows(
            "SELECT kind, item, reason, path, version, created_at FROM pack_flags WHERE kb_id=? "
            "ORDER BY created_at DESC, item LIMIT ?",
            (kb_id, limit),
        )
    ]


def clear_flag(context: ServiceContext, kb_id: str, item: str) -> dict[str, Any]:
    from pheasant.security.authorization import require_permission

    require_permission("knowledge.use")
    held(context, kb_id)
    context.state.execute("DELETE FROM pack_flags WHERE kb_id=? AND item=?", (kb_id, item))
    return {"knowledge_base": kb_id, "needs_review": flags(context, kb_id)}


def block(context: ServiceContext, row: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    if row["mode"] not in FOLLOWED:
        return {}
    kb_id = str(row["kb_id"])
    latest = detail.get("latest") or {}
    return {
        "version": detail.get("version"),
        "latest_version": latest.get("version"),
        "updates": detail.get("updates") if row["mode"] == SUBSCRIBE else None,
        "feed": (detail.get("feed") or {}).get("kind"),
        "checked_at": detail.get("checked_at"),
        "index": detail.get("index") or "region",
        "ends_at": (detail.get("terms") or {}).get("ends_at"),
        "at_end": (detail.get("terms") or {}).get("at_end"),
        "redaction": detail.get("redaction"),
        "problem": detail.get("problem"),
        "questions": detail.get("questions") or [],
        "needs_review": flags(context, kb_id),
        "versions": [
            {
                "version": int(found["version"]),
                "digest": found["digest"],
                "held_at": found["held_at"],
                "current": found["digest"] == row["digest"],
            }
            for found in context.state.rows(
                "SELECT * FROM pack_held WHERE kb_id=? ORDER BY version DESC", (kb_id,)
            )
        ],
    }
