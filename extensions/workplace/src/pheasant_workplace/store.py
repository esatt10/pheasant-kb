"""Reads and writes of the ``workplace_`` tables, and the region's settings row."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

PLATFORMS = ("slack", "teams")
#: The notices a person can have sent to them as messages.
KINDS = ("watch_change", "watch_notice", "gap_assigned")
#: A one-time link code lives this long: long enough to open a page and sign
#: in, short enough that a code someone saw over a shoulder is soon worthless.
CODE_SECONDS = 600
#: Platform deliveries remembered for de-duplication (Slack retries for hours).
EVENT_SECONDS = 2 * 24 * 3600
SECTION = "workplace"
DEFAULT_SETTINGS: dict[str, Any] = {
    # Where links in messages point (the web app's address). Unset: the
    # identity settings' public URL, then PHEASANT_PUBLIC_URL.
    "public_url": "",
    # A channel nobody bound answers nothing; a direct message answers from
    # every source the person may read, under their own access.
    "unbound_channels": "refuse",
    "direct_messages": True,
    # Where "save" puts a thread when its channel's binding names none.
    "save_source": "workplace-threads",
}


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _kb(services: Any) -> str:
    return services.config.knowledge_base_id


@dataclass(frozen=True)
class Binding:
    platform: str
    channel_id: str
    label: str = ""
    knowledge_base: str | None = None
    sources: tuple[str, ...] = ()
    save_source: str | None = None
    created_by: str = ""
    updated_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "channel_id": self.channel_id,
            "label": self.label,
            "knowledge_base": self.knowledge_base,
            "sources": list(self.sources),
            "save_source": self.save_source,
            "created_by": self.created_by,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class Link:
    platform: str
    team_id: str
    user_id: str
    principal: str
    identity: dict[str, Any] = field(default_factory=dict)
    user_name: str = ""
    created_by: str = ""
    created_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "team_id": self.team_id,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "principal": self.principal,
            "auth_method": self.identity.get("method"),
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


# --- settings ---------------------------------------------------------------


def settings(services: Any) -> dict[str, Any]:
    rows = services.state.rows(
        "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?",
        (_kb(services), SECTION),
    )
    saved = json.loads(rows[0]["data_json"]) if rows else {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in saved.items() if k in DEFAULT_SETTINGS}}


def save_settings(services: Any, data: dict[str, Any], actor: str) -> None:
    services.state.execute(
        "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
        "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
        "data_json=excluded.data_json, updated_at=excluded.updated_at, "
        "updated_by=excluded.updated_by",
        (_kb(services), SECTION, json.dumps(data), now_iso(), actor),
    )


# --- bindings ---------------------------------------------------------------


def _binding(row: Any) -> Binding:
    return Binding(
        platform=row["platform"],
        channel_id=row["channel_id"],
        label=row["label"] or "",
        knowledge_base=row["knowledge_base"],
        sources=tuple(json.loads(row["sources_json"] or "[]")),
        save_source=row["save_source"],
        created_by=row["created_by"],
        updated_at=row["updated_at"],
    )


def bindings(services: Any) -> list[Binding]:
    rows = services.state.rows(
        "SELECT * FROM workplace_bindings WHERE kb_id=? ORDER BY platform, label, channel_id",
        (_kb(services),),
    )
    return [_binding(row) for row in rows]


def binding(services: Any, platform: str, channel_id: str) -> Binding | None:
    rows = services.state.rows(
        "SELECT * FROM workplace_bindings WHERE kb_id=? AND platform=? AND channel_id=?",
        (_kb(services), platform, channel_id),
    )
    return _binding(rows[0]) if rows else None


def put_binding(services: Any, value: Binding) -> None:
    services.state.execute(
        "INSERT INTO workplace_bindings(kb_id, platform, channel_id, label, knowledge_base, "
        "sources_json, save_source, created_by, updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id, platform, channel_id) DO UPDATE SET label=excluded.label, "
        "knowledge_base=excluded.knowledge_base, sources_json=excluded.sources_json, "
        "save_source=excluded.save_source, created_by=excluded.created_by, "
        "updated_at=excluded.updated_at",
        (
            _kb(services),
            value.platform,
            value.channel_id,
            value.label,
            value.knowledge_base,
            json.dumps(list(value.sources)),
            value.save_source,
            value.created_by,
            now_iso(),
        ),
    )


def delete_binding(services: Any, platform: str, channel_id: str) -> bool:
    gone = services.state.execute_returning(
        "DELETE FROM workplace_bindings WHERE kb_id=? AND platform=? AND channel_id=? "
        "RETURNING channel_id",
        (_kb(services), platform, channel_id),
    )
    return bool(gone)


# --- links ------------------------------------------------------------------


def _link(row: Any) -> Link:
    return Link(
        platform=row["platform"],
        team_id=row["team_id"],
        user_id=row["user_id"],
        principal=row["principal"],
        identity=json.loads(row["identity_json"] or "{}"),
        user_name=row["user_name"] or "",
        created_by=row["created_by"],
        created_at=row["created_at"],
    )


def link(services: Any, platform: str, team_id: str, user_id: str) -> Link | None:
    rows = services.state.rows(
        "SELECT * FROM workplace_links WHERE kb_id=? AND platform=? AND team_id=? AND user_id=?",
        (_kb(services), platform, team_id, user_id),
    )
    return _link(rows[0]) if rows else None


def links(services: Any, principal: str | None = None) -> list[Link]:
    sql, params = "SELECT * FROM workplace_links WHERE kb_id=?", [_kb(services)]
    if principal is not None:
        sql, params = sql + " AND principal=?", [*params, principal]
    rows = services.state.rows(sql + " ORDER BY platform, user_name, user_id", tuple(params))
    return [_link(row) for row in rows]


def put_link(services: Any, value: Link) -> None:
    services.state.execute(
        "INSERT INTO workplace_links(kb_id, platform, team_id, user_id, user_name, principal, "
        "identity_json, created_by, created_at) VALUES(?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id, platform, team_id, user_id) DO UPDATE SET "
        "user_name=excluded.user_name, principal=excluded.principal, "
        "identity_json=excluded.identity_json, created_by=excluded.created_by, "
        "created_at=excluded.created_at",
        (
            _kb(services),
            value.platform,
            value.team_id,
            value.user_id,
            value.user_name,
            value.principal,
            json.dumps(value.identity),
            value.created_by,
            now_iso(),
        ),
    )


def delete_link(services: Any, platform: str, team_id: str, user_id: str) -> Link | None:
    found = link(services, platform, team_id, user_id)
    if found is None:
        return None
    services.state.execute(
        "DELETE FROM workplace_links WHERE kb_id=? AND platform=? AND team_id=? AND user_id=?",
        (_kb(services), platform, team_id, user_id),
    )
    services.state.execute(
        "DELETE FROM workplace_delivery WHERE kb_id=? AND principal=? AND platform=? "
        "AND team_id=? AND user_id=?",
        (_kb(services), found.principal, platform, team_id, user_id),
    )
    return found


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode("utf-8")).hexdigest()


def new_code(services: Any, platform: str, team_id: str, user_id: str, user_name: str) -> str:
    """A one-time code for this chat account; only its hash is stored."""

    code = "-".join(secrets.token_hex(3).upper() for _ in range(2))
    services.state.execute(
        "DELETE FROM workplace_link_codes WHERE kb_id=? AND (expires_at<? OR "
        "(platform=? AND team_id=? AND user_id=?))",
        (_kb(services), time.time(), platform, team_id, user_id),
    )
    services.state.execute(
        "INSERT INTO workplace_link_codes(code_hash, kb_id, platform, team_id, user_id, "
        "user_name, expires_at) VALUES(?,?,?,?,?,?,?)",
        (
            _hash(code),
            _kb(services),
            platform,
            team_id,
            user_id,
            user_name,
            time.time() + CODE_SECONDS,
        ),
    )
    return code


def peek_code(services: Any, code: str) -> dict[str, Any] | None:
    rows = services.state.rows(
        "SELECT platform, team_id, user_id, user_name, expires_at FROM workplace_link_codes "
        "WHERE code_hash=? AND kb_id=? AND expires_at>=?",
        (_hash(code), _kb(services), time.time()),
    )
    return dict(rows[0]) if rows else None


def take_code(services: Any, code: str) -> dict[str, Any] | None:
    """Spend a code: the delete is the claim, so two claims of one code cannot both win."""

    rows = services.state.execute_returning(
        "DELETE FROM workplace_link_codes WHERE code_hash=? AND kb_id=? AND expires_at>=? "
        "RETURNING platform, team_id, user_id, user_name",
        (_hash(code), _kb(services), time.time()),
    )
    return dict(rows[0]) if rows else None


# --- platform deliveries, turns, conversations ------------------------------


def first_delivery(services: Any, platform: str, event_id: str) -> bool:
    """True the first time a platform delivery is seen; a retry reads False."""

    services.state.execute(
        "DELETE FROM workplace_events WHERE kb_id=? AND received_at<?",
        (_kb(services), time.time() - EVENT_SECONDS),
    )
    rows = services.state.execute_returning(
        "INSERT INTO workplace_events(kb_id, platform, event_id, received_at) VALUES(?,?,?,?) "
        "ON CONFLICT(kb_id, platform, event_id) DO NOTHING RETURNING event_id",
        (_kb(services), platform, event_id, time.time()),
    )
    return bool(rows)


def turns(services: Any, platform: str, thread_key: str, limit: int = 6) -> list[dict[str, Any]]:
    rows = services.state.rows(
        "SELECT principal, question, answer, created_at FROM workplace_turns WHERE kb_id=? "
        "AND platform=? AND thread_key=? ORDER BY seq DESC LIMIT ?",
        (_kb(services), platform, thread_key, limit),
    )
    return [dict(row) for row in reversed(rows)]


def add_turn(
    services: Any, platform: str, thread_key: str, principal: str, question: str, answer: str
) -> None:
    services.state.execute(
        "INSERT INTO workplace_turns(kb_id, platform, thread_key, seq, principal, question, "
        "answer, created_at) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (
            _kb(services),
            platform,
            thread_key,
            time.time_ns(),
            principal,
            question,
            answer,
            now_iso(),
        ),
    )


def remember_conversation(
    services: Any, platform: str, team_id: str, user_id: str, service_url: str, conversation: str
) -> None:
    services.state.execute(
        "INSERT INTO workplace_conversations(kb_id, platform, team_id, user_id, service_url, "
        "conversation_id, updated_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id, platform, team_id, user_id) DO UPDATE SET "
        "service_url=excluded.service_url, conversation_id=excluded.conversation_id, "
        "updated_at=excluded.updated_at",
        (_kb(services), platform, team_id, user_id, service_url, conversation, now_iso()),
    )


def conversation(services: Any, platform: str, team_id: str, user_id: str) -> dict | None:
    rows = services.state.rows(
        "SELECT service_url, conversation_id FROM workplace_conversations WHERE kb_id=? "
        "AND platform=? AND team_id=? AND user_id=?",
        (_kb(services), platform, team_id, user_id),
    )
    return dict(rows[0]) if rows else None


# --- notice delivery --------------------------------------------------------


def delivery(services: Any, principal: str) -> list[dict[str, Any]]:
    rows = services.state.rows(
        "SELECT * FROM workplace_delivery WHERE kb_id=? AND principal=? ORDER BY platform",
        (_kb(services), principal),
    )
    return [
        {
            "platform": row["platform"],
            "team_id": row["team_id"],
            "user_id": row["user_id"],
            "kinds": json.loads(row["kinds_json"] or "[]"),
            "quiet_start": row["quiet_start"],
            "quiet_end": row["quiet_end"],
            "tz": row["tz"],
        }
        for row in rows
    ]


def put_delivery(
    services: Any,
    principal: str,
    platform: str,
    team_id: str,
    user_id: str,
    kinds: list[str],
    quiet_start: str | None = None,
    quiet_end: str | None = None,
    tz: str | None = None,
) -> None:
    services.state.execute(
        "INSERT INTO workplace_delivery(kb_id, principal, platform, team_id, user_id, "
        "kinds_json, quiet_start, quiet_end, tz, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(kb_id, principal, platform) DO UPDATE SET team_id=excluded.team_id, "
        "user_id=excluded.user_id, kinds_json=excluded.kinds_json, "
        "quiet_start=excluded.quiet_start, quiet_end=excluded.quiet_end, tz=excluded.tz, "
        "updated_at=excluded.updated_at",
        (
            _kb(services),
            principal,
            platform,
            team_id,
            user_id,
            json.dumps(kinds),
            quiet_start,
            quiet_end,
            tz,
            now_iso(),
        ),
    )


def subscribers(services: Any, principals: list[str], kind: str) -> list[dict[str, Any]]:
    """Every destination of ``principals`` that takes ``kind``."""

    if not principals:
        return []
    marks = ",".join("?" for _ in principals)
    rows = services.state.rows(
        f"SELECT * FROM workplace_delivery WHERE kb_id=? AND principal IN ({marks})",  # noqa: S608
        (_kb(services), *principals),
    )
    return [dict(row) for row in rows if kind in json.loads(row["kinds_json"] or "[]")]


def claim_notice(
    services: Any, notice_key: str, principal: str, platform: str, kind: str, text: str
) -> bool:
    """Record a notice for one destination; False when another pass already did."""

    rows = services.state.execute_returning(
        "INSERT INTO workplace_deliveries(kb_id, notice_key, principal, platform, kind, text, "
        "status, created_at) VALUES(?,?,?,?,?,?,'pending',?) "
        "ON CONFLICT(kb_id, notice_key, platform) DO NOTHING RETURNING notice_key",
        (_kb(services), notice_key, principal, platform, kind, text, now_iso()),
    )
    return bool(rows)


def pending(services: Any, limit: int = 50) -> list[dict[str, Any]]:
    rows = services.state.rows(
        "SELECT * FROM workplace_deliveries WHERE kb_id=? AND status='pending' "
        "ORDER BY created_at LIMIT ?",
        (_kb(services), limit),
    )
    return [dict(row) for row in rows]


def start_sending(services: Any, notice_key: str, platform: str) -> bool:
    """Move one pending notice to ``sending``; only one pass can, so it goes once."""

    rows = services.state.execute_returning(
        "UPDATE workplace_deliveries SET status='sending' WHERE kb_id=? AND notice_key=? "
        "AND platform=? AND status='pending' RETURNING notice_key",
        (_kb(services), notice_key, platform),
    )
    return bool(rows)


def finish_sending(
    services: Any, notice_key: str, platform: str, *, error: str | None = None
) -> None:
    services.state.execute(
        "UPDATE workplace_deliveries SET status=?, error=?, delivered_at=? WHERE kb_id=? "
        "AND notice_key=? AND platform=?",
        (
            "failed" if error else "sent",
            (error or None) and error[:500],
            None if error else now_iso(),
            _kb(services),
            notice_key,
            platform,
        ),
    )


def recent_deliveries(services: Any, principal: str | None, limit: int = 20) -> list[dict]:
    sql = (
        "SELECT notice_key, principal, platform, kind, status, error, created_at, delivered_at "
        "FROM workplace_deliveries WHERE kb_id=?"
    )
    params: list[Any] = [_kb(services)]
    if principal is not None:
        sql, params = sql + " AND principal=?", [*params, principal]
    rows = services.state.rows(sql + " ORDER BY created_at DESC LIMIT ?", (*params, limit))
    return [dict(row) for row in rows]


def cursor(services: Any, feed: str) -> str | None:
    rows = services.state.rows(
        "SELECT position FROM workplace_cursors WHERE kb_id=? AND feed=?", (_kb(services), feed)
    )
    return rows[0]["position"] if rows else None


def set_cursor(services: Any, feed: str, position: str) -> None:
    services.state.execute(
        "INSERT INTO workplace_cursors(kb_id, feed, position) VALUES(?,?,?) "
        "ON CONFLICT(kb_id, feed) DO UPDATE SET position=excluded.position",
        (_kb(services), feed, position),
    )


def subscribers_exist(services: Any) -> bool:
    """Whether anyone takes notices as messages (a pass with nobody to tell is skipped)."""

    rows = services.state.rows(
        "SELECT 1 AS one FROM workplace_delivery WHERE kb_id=? LIMIT 1", (_kb(services),)
    )
    return bool(rows)
