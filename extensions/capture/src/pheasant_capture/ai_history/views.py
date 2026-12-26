from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import model, settings
from pheasant_capture.ai_history.errors import HistoryNotFound
from pheasant_capture.ai_history.store import Row, one, rows
from pheasant_capture.service import _principal

VIEWS = ("timeline", "channels", "sessions", "topics")
MAX_PAGE = 200
EXCERPT = 2000
CHANNEL_OF = "COALESCE(c.channel_id, g.channel_id)"
JOINED = (
    " FROM ai_turns t JOIN ai_conversations c ON c.conversation_id=t.conversation_id"
    " JOIN ai_groups g ON g.group_id=c.group_id"
)
SPAN_TURNS = (
    f"{JOINED} JOIN ai_topic_spans sp ON sp.conversation_id=t.conversation_id"
    " AND t.exchange BETWEEN sp.first_exchange AND sp.last_exchange"
)
COUNTED = "COUNT(DISTINCT (t.conversation_id, t.exchange))"
SPAN_ONLY = (
    " FROM ai_conversations c JOIN ai_groups g ON g.group_id=c.group_id"
    " JOIN ai_topic_spans sp ON sp.conversation_id=c.conversation_id"
    " AND sp.last_exchange>=sp.first_exchange AND sp.first_exchange<=c.exchanges"
)
SPANNED = "SUM(LEAST(sp.last_exchange, c.exchanges) - GREATEST(sp.first_exchange, 1) + 1)"
SPAN_NEWEST = (
    "CASE WHEN sp.last_exchange>=c.exchanges THEN c.last_at ELSE (SELECT t.at FROM ai_turns t"
    " WHERE t.conversation_id=sp.conversation_id AND t.exchange BETWEEN sp.first_exchange"
    " AND sp.last_exchange ORDER BY t.at DESC, t.turn_id DESC LIMIT 1) END"
)


@dataclass(frozen=True)
class Filters:
    channel: str | None = None
    topic: str | None = None
    session: str | None = None
    conversation: str | None = None
    product: str | None = None
    voice: str | None = None
    since: Any = None
    until: Any = None


def when(value: Any) -> float:
    from pheasant_capture.trail import _when

    return _when(value, 0.0)


def encode(*parts: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(parts).encode()).decode().rstrip("=")


def decode(cursor: str | None, size: int) -> list[Any] | None:
    if not cursor:
        return None
    try:
        parts = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except ValueError as exc:
        raise InvalidRequest("cursor is not one this view gave out") from exc
    if not isinstance(parts, list) or len(parts) != size:
        raise InvalidRequest("cursor belongs to another view")
    return parts


def page_size(limit: Any) -> int:
    return max(1, min(int(limit or 50), MAX_PAGE))


def find(state: Any, principal: str, kind: str, named: str) -> Row:
    table, key, name = {
        "channel": ("ai_channels", "channel_id", "name"),
        "topic": ("ai_topics", "topic_id", "name"),
        "conversation": ("ai_conversations", "conversation_id", "title"),
        "session": ("ai_sessions", "session_id", ""),
    }[kind]
    wanted = str(named or "").strip()
    held = one(state, f"SELECT * FROM {table} WHERE {key}=? AND principal=?", (wanted, principal))
    if held is None and name and wanted:
        low = wanted.lower()
        found = rows(
            state,
            f"SELECT * FROM {table} WHERE principal=? AND (lower({name})=?"
            " OR lower(aliases_json)::jsonb @> to_jsonb(ARRAY[?::text]))"
            f" ORDER BY (lower({name})=?) DESC, {key} LIMIT 2",
            (principal, low, low, low),
        )
        held = found[0] if found else None
    if held is None and kind == "channel" and wanted:
        held = _by_repository(state, principal, wanted)
    hops = 0
    while held is not None and held.get("joined_into") and hops < 20:
        held = one(state, f"SELECT * FROM {table} WHERE {key}=?", (held["joined_into"],))
        hops += 1
    if held is None:
        raise HistoryNotFound(kind, wanted)
    return held


def _by_repository(state: Any, principal: str, named: str) -> Row | None:
    low = named.lower().replace("\\", "/").rstrip("/")
    group = one(
        state,
        "SELECT channel_id FROM ai_groups WHERE principal=? AND kind='repository' AND"
        " (lower(name)=? OR lower(native_id) IN (?, ?)) ORDER BY updated_at DESC LIMIT 1",
        (
            principal,
            low.rsplit("/", 1)[-1] if "/" not in low else low,
            f"root:{low}",
            f"remote:{low}",
        ),
    )
    if group is None:
        return None
    return one(state, "SELECT * FROM ai_channels WHERE channel_id=?", (group["channel_id"],))


class Scope:
    def __init__(self, state: Any, principal: str, given: Filters) -> None:
        self.given = given
        self.channel = (
            find(state, principal, "channel", given.channel)["channel_id"]
            if given.channel
            else None
        )
        self.topic = (
            find(state, principal, "topic", given.topic)["topic_id"] if given.topic else None
        )
        self.conversation = (
            find(state, principal, "conversation", given.conversation)["conversation_id"]
            if given.conversation
            else None
        )
        self.session = (
            find(state, principal, "session", given.session)["session_id"]
            if given.session
            else None
        )
        if given.product and given.product not in model.PRODUCTS:
            raise InvalidRequest(f"product is one of {', '.join(model.PRODUCTS)}")
        if given.voice and given.voice not in model.VOICES:
            raise InvalidRequest(f"voice is one of {', '.join(model.VOICES)}")
        self.since = when(given.since) if given.since not in (None, "") else None
        self.until = when(given.until) if given.until not in (None, "") else None
        self.principal = principal

    def conversations(self) -> tuple[list[str], list[Any]]:
        clauses, params = ["c.principal=?", "c.held_until IS NULL"], [self.principal]
        if self.channel:
            clauses.append(f"{CHANNEL_OF}=?")
            params.append(self.channel)
        if self.given.product:
            clauses.append("c.product=?")
            params.append(self.given.product)
        if self.conversation:
            clauses.append("c.conversation_id=?")
            params.append(self.conversation)
        return clauses, params

    def turns(self) -> tuple[list[str], list[Any]]:
        clauses, params = self.conversations()
        clauses.append("t.principal=?")
        params.append(self.principal)
        if self.session:
            clauses.append("t.session_id=?")
            params.append(self.session)
        if self.given.voice:
            clauses.append("t.voice=?")
            params.append(self.given.voice)
        if self.topic:
            clauses.append(
                "EXISTS (SELECT 1 FROM ai_topic_spans sp WHERE sp.conversation_id=t.conversation_id"
                " AND sp.topic_id=? AND t.exchange BETWEEN sp.first_exchange AND sp.last_exchange)"
            )
            params.append(self.topic)
        if self.since is not None:
            clauses.append("t.at>=?")
            params.append(self.since)
        if self.until is not None:
            clauses.append("t.at<?")
            params.append(self.until)
        return clauses, params

    def plain(self) -> bool:
        g = self.given
        return not (self.topic or self.session or g.voice)


def speaker(row: Row) -> str:
    voice = str(row["voice"])
    product = model.PRODUCTS[str(row["product"])]
    if voice == "you":
        return f"You, in {product}"
    if voice == "assistant":
        named = row.get("speaker") or product
        return f"{named} ({row['model']})" if row.get("model") else str(named)
    if voice == "tool":
        return f"Tool {row.get('speaker') or ''}".strip() + f", in {product}"
    if voice == "other":
        return str(row.get("speaker") or "Someone else")
    return f"{product} added"


def turn_view(row: Row, *, full: bool = False) -> dict[str, Any]:
    text = str(row["text"])
    cut = not full and len(text) > EXCERPT
    return {
        "kind": "turn",
        "id": row["turn_id"],
        "at": model.iso(row["at"]),
        "voice": row["voice"],
        "said": model.VOICE_WORDS[str(row["voice"])],
        "speaker": speaker(row),
        "model": row.get("model"),
        "text": text[:EXCERPT] if cut else text,
        "cut": cut,
        "exchange": int(row["exchange"]),
        "product": row["product"],
        "product_name": model.PRODUCTS[str(row["product"])],
        "conversation": {"id": row["conversation_id"], "title": row.get("title")},
        "channel": {"id": row.get("in_channel"), "name": row.get("channel_name")},
        "session": {"id": row["session_id"], "guessed": not row.get("reported")},
        "topics": row.get("topics") or [],
        "cite": row["turn_id"],
        "mark": row.get("mark"),
        "may_be_pasted": row["voice"] == "you" and model.may_be_pasted(text),
        "masked": json.loads(row.get("masked_json") or "[]"),
    }


def change_view(row: Row) -> dict[str, Any]:
    return {
        "kind": "change",
        "id": row["change_id"],
        "seq": int(row["seq"]),
        "at": model.iso(row["at"]),
        "action": row["action"],
        "object": row["object"],
        "object_id": row["object_id"],
        "made_by": "You" if row["made_by"] == row["principal"] else row["made_by"],
        "before": _shown(row["before_json"]),
        "after": _shown(row["after_json"]),
        "can_undo": row["made_by"] == row["principal"]
        and not row["undone_by"]
        and bool(json.loads(row["before_json"]).get("rows")),
        "undone": bool(row["undone_by"]),
    }


def _shown(text: str) -> dict[str, Any]:
    return {k: v for k, v in json.loads(text or "{}").items() if k != "rows"}


TURN_COLUMNS = (
    "t.*, c.title, ch.channel_id AS in_channel, ch.name AS channel_name, ss.reported,"
    " (SELECT m.mark FROM ai_turn_marks m WHERE m.turn_id=t.turn_id) AS mark"
)


def turn_rows(
    state: Any, scope: Scope, before: tuple[float, str] | None, limit: int, *, oldest: bool = False
) -> list[Row]:
    clauses, params = scope.turns()
    if before is not None:
        clauses.append(f"(t.at, t.turn_id) {'>' if oldest else '<'} (?::float8, ?)")
        params += [before[0], before[1]]
    way = "ASC" if oldest else "DESC"
    picked = (
        f"SELECT t.turn_id AS id{JOINED} WHERE {' AND '.join(clauses)}"
        f" ORDER BY t.at {way}, t.turn_id {way} LIMIT ?"
    )
    found = rows(
        state,
        f"SELECT {TURN_COLUMNS} FROM ({picked}) p JOIN ai_turns t ON t.turn_id=p.id"
        " JOIN ai_conversations c ON c.conversation_id=t.conversation_id"
        " JOIN ai_groups g ON g.group_id=c.group_id"
        f" LEFT JOIN ai_channels ch ON ch.channel_id={CHANNEL_OF}"
        " LEFT JOIN ai_sessions ss ON ss.session_id=t.session_id"
        f" ORDER BY t.at {way}, t.turn_id {way}",
        (*params, limit),
    )
    return with_topics(state, found)


def with_topics(state: Any, found: list[Row]) -> list[Row]:
    talks = sorted({str(r["conversation_id"]) for r in found})
    if not talks:
        return found
    clause, params = state.dialect.in_clause("sp.conversation_id", talks)
    spans: dict[str, list[Row]] = {}
    for span in rows(
        state,
        "SELECT sp.*, tp.name, tp.state FROM ai_topic_spans sp JOIN ai_topics tp"
        f" ON tp.topic_id=sp.topic_id WHERE sp.last_exchange>0 AND {clause}"
        " ORDER BY sp.first_exchange, tp.name",
        params,
    ):
        spans.setdefault(str(span["conversation_id"]), []).append(span)
    for row in found:
        row["topics"] = [
            {
                "id": s["topic_id"],
                "name": s["name"],
                "suggested": s["state"] == "suggested",
                "set_by": "You" if s["set_by"] == "you" else "pheasant",
            }
            for s in spans.get(str(row["conversation_id"]), [])
            if int(s["first_exchange"]) <= int(row["exchange"]) <= int(s["last_exchange"])
        ]
    return found


def timeline(
    context: ServiceContext, given: Filters, cursor: str | None = None, limit: Any = 50
) -> dict[str, Any]:
    principal = _principal()
    scope = Scope(context.state, principal, given)
    size = page_size(limit)
    mark = decode(cursor, 2)
    before = (float(mark[0]), str(mark[1])) if mark else None
    found = [
        (float(r["at"]), str(r["turn_id"]), turn_view(r))
        for r in turn_rows(context.state, scope, before, size + 1)
    ]
    if scope.plain():
        found += [
            (float(r["at"]), str(r["change_id"]), change_view(r))
            for r in _changes(context.state, scope, before, size + 1)
        ]
    found.sort(key=lambda e: (e[0], e[1]), reverse=True)
    page = found[:size]
    more = len(found) > size
    return {
        "view": "timeline",
        "items": [entry for _at, _id, entry in page],
        "count": len(page),
        "next": encode(page[-1][0], page[-1][1]) if more and page else None,
    }


def _changes(state: Any, scope: Scope, before: tuple[float, str] | None, limit: int) -> list[Row]:
    clauses, params = ["principal=?", "action<>'forgot'"], [scope.principal]
    if scope.channel:
        clauses.append(
            "(channel_id=? OR conversation_id IN (SELECT c.conversation_id FROM ai_conversations c"
            f" JOIN ai_groups g ON g.group_id=c.group_id WHERE {CHANNEL_OF}=?))"
        )
        params += [scope.channel, scope.channel]
    if scope.conversation:
        clauses.append("conversation_id=?")
        params.append(scope.conversation)
    if scope.given.product:
        clauses.append(
            "conversation_id IN (SELECT conversation_id FROM ai_conversations"
            " WHERE principal=? AND product=?)"
        )
        params += [scope.principal, scope.given.product]
    for value, sign in ((scope.since, ">="), (scope.until, "<")):
        if value is not None:
            clauses.append(f"at{sign}?")
            params.append(value)
    if before is not None:
        clauses.append("(at, change_id) < (?::float8, ?)")
        params += [before[0], before[1]]
    return rows(
        state,
        f"SELECT * FROM ai_changes WHERE {' AND '.join(clauses)}"
        " ORDER BY at DESC, change_id DESC LIMIT ?",
        (*params, limit),
    )


def _needs_turns(scope: Scope) -> bool:
    g = scope.given
    return bool(
        scope.topic
        or scope.session
        or g.voice
        or scope.since is not None
        or scope.until is not None
    )


def _conversation_clause(scope: Scope) -> tuple[str, list[Any]]:
    clauses, params = scope.conversations()
    if _needs_turns(scope):
        inner, given = scope.turns()
        clauses.append(
            f"c.conversation_id IN (SELECT t.conversation_id{JOINED} WHERE {' AND '.join(inner)})"
        )
        params += given
    return " AND ".join(clauses), params


def channels(
    context: ServiceContext, given: Filters, cursor: str | None = None, limit: Any = 50
) -> dict[str, Any]:
    principal = _principal()
    scope = Scope(context.state, principal, given)
    size = page_size(limit)
    mark = decode(cursor, 2)
    where, params = _conversation_clause(scope)
    after, more = (
        ("HAVING (MAX(c.last_at), ch.channel_id) < (?::float8, ?)", mark) if mark else ("", [])
    )
    found = rows(
        context.state,
        "SELECT ch.*, MAX(c.last_at) AS newest, MIN(c.started_at) AS oldest,"
        " COUNT(*) AS conversations, SUM(c.exchanges) AS exchanges"
        " FROM ai_conversations c JOIN ai_groups g ON g.group_id=c.group_id"
        f" JOIN ai_channels ch ON ch.channel_id={CHANNEL_OF} WHERE {where}"
        f" GROUP BY ch.channel_id {after} ORDER BY newest DESC, ch.channel_id DESC LIMIT ?",
        (*params, *more, size + 1),
    )
    page = found[:size]
    ids = [r["channel_id"] for r in page]
    groups = _groups(context.state, principal, ids)
    return {
        "view": "channels",
        "items": [channel_view(r, groups.get(r["channel_id"], [])) for r in page],
        "count": len(page),
        "next": encode(float(page[-1]["newest"]), page[-1]["channel_id"])
        if len(found) > size
        else None,
        "suggestions": suggestions(context, principal) if not mark and not given.channel else [],
    }


def _groups(state: Any, principal: str, channel_ids: list[str]) -> dict[str, list[Row]]:
    clause, params = state.dialect.in_clause(CHANNEL_OF, channel_ids)
    out: dict[str, list[Row]] = {}
    for row in rows(
        state,
        f"SELECT {CHANNEL_OF} AS in_channel, g.group_id, g.product, g.kind, g.name, g.guessed,"
        " MAX(c.last_at) AS newest, COUNT(c.conversation_id) AS conversations"
        " FROM ai_groups g JOIN ai_conversations c ON c.group_id=g.group_id"
        f" AND c.held_until IS NULL WHERE g.principal=? AND {clause}"
        " GROUP BY 1, 2 ORDER BY newest DESC",
        (principal, *params),
    ):
        out.setdefault(str(row["in_channel"]), []).append(row)
    return out


def channel_view(row: Row, groups: list[Row]) -> dict[str, Any]:
    return {
        "id": row["channel_id"],
        "name": row["name"],
        "named_by": "You" if row["name_set_by"] == "you" else "Product",
        "also_known_as": json.loads(row["aliases_json"]),
        "revision": int(row["revision"]),
        "newest_at": model.iso(row.get("newest")),
        "oldest_at": model.iso(row.get("oldest")),
        "conversations": int(row.get("conversations") or 0),
        "exchanges": int(row.get("exchanges") or 0),
        "groups": [
            {
                "id": g["group_id"],
                "product": g["product"],
                "product_name": model.PRODUCTS[str(g["product"])],
                "kind": g["kind"],
                "kind_name": model.GROUP_WORDS.get(str(g["kind"]), str(g["kind"])),
                "name": g["name"],
                "guessed": bool(g["guessed"]),
                "newest_at": model.iso(g["newest"]),
                "conversations": int(g["conversations"]),
            }
            for g in groups
        ],
    }


def suggestions(context: ServiceContext, principal: str) -> list[dict[str, Any]]:
    found = rows(
        context.state,
        f"WITH held AS (SELECT DISTINCT {CHANNEL_OF} AS ch, r.kind, r.value FROM ai_refs r"
        " JOIN ai_conversations c ON c.conversation_id=r.conversation_id AND c.held_until IS NULL"
        " JOIN ai_groups g ON g.group_id=c.group_id WHERE r.principal=? AND g.kind<>'none'),"
        " rare AS (SELECT kind, value FROM held GROUP BY 1, 2 HAVING COUNT(*) BETWEEN 2 AND 4)"
        " SELECT a.ch AS one, b.ch AS two, COUNT(*) AS shared FROM held a"
        " JOIN rare USING(kind, value)"
        " JOIN held b ON b.kind=a.kind AND b.value=a.value AND a.ch < b.ch"
        " GROUP BY 1, 2 HAVING COUNT(*) >= 3 ORDER BY shared DESC LIMIT 5",
        (principal,),
    )
    apart = set(settings.load(context.state, principal)["suggestions_dismissed"])
    out = []
    for row in found:
        key = f"{row['one']}+{row['two']}"
        if key in apart:
            continue
        names = {
            r["channel_id"]: r
            for r in rows(
                context.state,
                "SELECT channel_id, name, revision FROM ai_channels WHERE channel_id IN (?, ?)",
                (row["one"], row["two"]),
            )
        }
        if len(names) == 2:
            a, b = names[row["one"]], names[row["two"]]
            out.append(
                {
                    "id": key,
                    "channels": [
                        {"id": c["channel_id"], "name": c["name"], "revision": int(c["revision"])}
                        for c in (a, b)
                    ],
                    "shared": int(row["shared"]),
                    "says": f"{a['name']} and {b['name']} look like the same work. "
                    f"They share {row['shared']} files and links.",
                }
            )
    return out


def sessions(
    context: ServiceContext, given: Filters, cursor: str | None = None, limit: Any = 50
) -> dict[str, Any]:
    principal = _principal()
    scope = Scope(context.state, principal, given)
    size = page_size(limit)
    clauses, params = scope.conversations()
    clauses += ["s.principal=?"]
    params.append(principal)
    if scope.session:
        clauses.append("s.session_id=?")
        params.append(scope.session)
    if _needs_turns(scope):
        inner, given_params = scope.turns()
        clauses.append(f"s.session_id IN (SELECT t.session_id{JOINED} WHERE {' AND '.join(inner)})")
        params += given_params
    if mark := decode(cursor, 2):
        clauses.append("(s.started_at, s.session_id) < (?::float8, ?)")
        params += mark
    found = rows(
        context.state,
        f"SELECT s.*, c.title, c.product, {CHANNEL_OF} AS in_channel, ch.name AS channel_name,"
        " (SELECT COUNT(DISTINCT x.exchange) FROM ai_turns x"
        " WHERE x.conversation_id=s.conversation_id"
        " AND x.session_id=s.session_id) AS exchanges"
        " FROM ai_sessions s JOIN ai_conversations c ON c.conversation_id=s.conversation_id"
        " JOIN ai_groups g ON g.group_id=c.group_id"
        f" LEFT JOIN ai_channels ch ON ch.channel_id={CHANNEL_OF}"
        f" WHERE {' AND '.join(clauses)} ORDER BY s.started_at DESC, s.session_id DESC LIMIT ?",
        (*params, size + 1),
    )
    page = found[:size]
    return {
        "view": "sessions",
        "items": [
            {
                "id": r["session_id"],
                "number": int(r["number"]),
                "conversation": {"id": r["conversation_id"], "title": r["title"]},
                "channel": {"id": r["in_channel"], "name": r["channel_name"]},
                "product": r["product"],
                "product_name": model.PRODUCTS[str(r["product"])],
                "started_at": model.iso(r["started_at"]),
                "ended_at": model.iso(r["ended_at"]),
                "exchanges": int(r["exchanges"]),
                "guessed": not r["reported"],
                "says": "From the product" if r["reported"] else "Guessed from a pause",
            }
            for r in page
        ],
        "count": len(page),
        "next": encode(float(page[-1]["started_at"]), page[-1]["session_id"])
        if len(found) > size
        else None,
    }


def topics(
    context: ServiceContext, given: Filters, cursor: str | None = None, limit: Any = 50
) -> dict[str, Any]:
    principal = _principal()
    scope = Scope(context.state, principal, given)
    size = page_size(limit)
    given_turns = scope.session or scope.given.voice
    if given_turns or scope.since is not None or scope.until is not None:
        clauses, params = scope.turns()
        source, newest, exchanges = SPAN_TURNS, "MAX(t.at)", COUNTED
    else:
        clauses, params = scope.conversations()
        source, newest, exchanges = SPAN_ONLY, f"MAX({SPAN_NEWEST})", SPANNED
        if scope.topic:
            clauses.append("sp.topic_id=?")
            params.append(scope.topic)
    after, more = "", []
    if mark := decode(cursor, 2):
        after, more = f"HAVING ({newest}, tp.topic_id) < (?::float8, ?)", mark
    found = rows(
        context.state,
        "SELECT tp.topic_id, tp.name, tp.name_set_by, tp.aliases_json, tp.state, tp.revision,"
        f" {newest} AS newest, {exchanges} AS exchanges,"
        " COUNT(DISTINCT c.conversation_id) AS conversations"
        f"{source} JOIN ai_topics tp ON tp.topic_id=sp.topic_id AND tp.joined_into IS NULL"
        f" WHERE {' AND '.join(clauses)} GROUP BY tp.topic_id {after}"
        " ORDER BY newest DESC, tp.topic_id DESC LIMIT ?",
        (*params, *more, size + 1),
    )
    page = found[:size]
    return {
        "view": "topics",
        "items": [
            {
                "id": r["topic_id"],
                "name": r["name"],
                "also_known_as": json.loads(r["aliases_json"]),
                "revision": int(r["revision"]),
                "suggested": r["state"] == "suggested",
                "says": "Suggested by pheasant" if r["state"] == "suggested" else "Set by you",
                "exchanges": int(r["exchanges"]),
                "conversations": int(r["conversations"]),
                "newest_at": model.iso(r["newest"]),
            }
            for r in page
        ],
        "count": len(page),
        "next": encode(float(page[-1]["newest"]), page[-1]["topic_id"])
        if len(found) > size
        else None,
    }


def products(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    from pheasant.persistence import private_scope

    principal = _principal()
    chosen = settings.load(context.state, principal)
    held = {
        str(r["product"]): r
        for r in rows(context.state, "SELECT * FROM ai_products WHERE principal=?", (principal,))
    }
    counts = {
        str(r["product"]): r
        for r in rows(
            context.state,
            "SELECT product, COUNT(*) AS conversations, SUM(exchanges) AS exchanges,"
            " MAX(last_at) AS newest FROM ai_conversations WHERE principal=?"
            " AND held_until IS NULL GROUP BY product",
            (principal,),
        )
    }
    now = time.time()
    out = [
        _product(name, chosen, held.get(name) or {}, counts.get(name) or {}, now)
        for name in model.PRODUCTS
    ]
    return {
        "view": "products",
        "products": out,
        "settings": settings.view(chosen),
        "available": bool(private_scope.enforced()) and principal != "local",
        "knowledge_base": chosen.get("knowledge_base"),
        "source": chosen.get("source"),
    }


def _product(name: str, chosen: Row, held: Row, count: Row, now: float) -> dict[str, Any]:
    on = bool(chosen["products"][name])
    newest = count.get("newest")
    used, received = held.get("used_at"), held.get("received_at")
    behind = float(used) - float(received or 0.0) if used else 0.0
    gap = on and not chosen["paused"] and name in model.LIVE and behind > 86400.0
    every = chosen["reminders"].get(name)
    due = bool(every and now - float(received or 0.0) > every * 86400.0)
    state = "off" if not on else "paused" if chosen["paused"] else "gap" if gap else "on"
    return {
        "id": name,
        "name": model.PRODUCTS[name],
        "way": "live" if name in model.LIVE else "import",
        "state": state,
        "on": on,
        "newest_at": model.iso(newest),
        "age_seconds": round(now - float(newest)) if newest else None,
        "received_at": model.iso(received),
        "used_at": model.iso(used),
        "gap": gap,
        "gap_says": f"{model.PRODUCTS[name]} was used, but nothing has arrived for over a day."
        if gap
        else None,
        "import_due": due,
        "remind_every_days": every,
        "unread_fields": json.loads(held.get("unknown_json") or "{}"),
        "conversations": int(count.get("conversations") or 0),
        "exchanges": int(count.get("exchanges") or 0),
    }


def conversation(
    context: ServiceContext, conversation_id: str, cursor: str | None = None, limit: Any = 100
) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    held = find(context.state, principal, "conversation", conversation_id)
    if held["held_until"] is not None:
        raise HistoryNotFound("conversation", conversation_id)
    scope = Scope(context.state, principal, Filters(conversation=held["conversation_id"]))
    size = page_size(limit)
    mark = decode(cursor, 2)
    after = (float(mark[0]), str(mark[1])) if mark else None
    found = turn_rows(context.state, scope, after, size + 1, oldest=True)
    page = found[:size]
    keys = sorted({str(r["exchange_key"]) for r in page})
    clause, params = context.state.dialect.in_clause("exchange_key", keys)
    calls: dict[str, list[dict[str, Any]]] = {}
    for call in rows(
        context.state,
        f"SELECT * FROM ai_tool_calls WHERE conversation_id=? AND {clause} ORDER BY at",
        (held["conversation_id"], *params),
    ):
        calls.setdefault(str(call["exchange_key"]), []).append(
            {
                "name": call["name"],
                "target": call["target"],
                "worked": None if call["ok"] is None else bool(call["ok"]),
                "at": model.iso(call["at"]),
            }
        )
    channel = one(
        context.state,
        f"SELECT ch.channel_id, ch.name FROM ai_conversations c JOIN ai_groups g USING(group_id)"
        f" JOIN ai_channels ch ON ch.channel_id={CHANNEL_OF} WHERE c.conversation_id=?",
        (held["conversation_id"],),
    ) or {"channel_id": None, "name": None}
    return {
        "id": held["conversation_id"],
        "title": held["title"],
        "titled_by": {"you": "You", "product": "Product"}.get(held["title_set_by"], "First words"),
        "also_known_as": json.loads(held["aliases_json"]),
        "revision": int(held["revision"]),
        "product": held["product"],
        "product_name": model.PRODUCTS[str(held["product"])],
        "channel": {"id": channel["channel_id"], "name": channel["name"]},
        "routes": json.loads(held["routes_json"]),
        "guessed": bool(held["guessed"]),
        "parent": held["parent_id"],
        "branch_of": held["branch_of"],
        "exchanges": int(held["exchanges"]),
        "started_at": model.iso(held["started_at"]),
        "last_at": model.iso(held["last_at"]),
        "turns": [turn_view(r, full=True) for r in page],
        "tools": {str(r["exchange"]): calls.get(str(r["exchange_key"]), []) for r in page},
        "next": encode(float(page[-1]["at"]), page[-1]["turn_id"]) if len(found) > size else None,
    }


def changes(context: ServiceContext, after: Any = 0, limit: Any = 200) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    try:
        start = int(after or 0)
    except ValueError as exc:
        raise InvalidRequest("after is the last sequence number you read") from exc
    size = max(1, min(int(limit or 200), 1000))
    found = rows(
        context.state,
        "SELECT * FROM (SELECT t.seq, t.at, 'added' AS action, 'turn' AS object, t.turn_id AS id,"
        " t.conversation_id, NULL AS made_by, '{}' AS before_json, '{}' AS after_json"
        " FROM ai_turns t JOIN ai_conversations c ON c.conversation_id=t.conversation_id"
        " AND c.held_until IS NULL WHERE t.principal=? AND t.seq>?"
        " UNION ALL SELECT seq, at, action, object, object_id, conversation_id, made_by,"
        " before_json, after_json FROM ai_changes WHERE principal=? AND seq>?) x"
        " ORDER BY seq LIMIT ?",
        (principal, start, principal, start, size + 1),
    )
    page = found[:size]
    return {
        "changes": [
            {
                "seq": int(r["seq"]),
                "at": model.iso(r["at"]),
                "action": r["action"],
                "object": r["object"],
                "id": r["id"],
                "conversation": r["conversation_id"],
                "made_by": "You" if r["made_by"] == principal else r["made_by"],
                "before": _shown(r["before_json"]),
                "after": _shown(r["after_json"]),
            }
            for r in page
        ],
        "count": len(page),
        "after": int(page[-1]["seq"]) if page else start,
        "more": len(found) > size,
    }


READERS = {"timeline": timeline, "channels": channels, "sessions": sessions, "topics": topics}


def read(
    context: ServiceContext, view: str, given: Filters, cursor: str | None = None, limit: Any = 50
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if view == "products":
        return products(context)
    if view not in READERS:
        raise InvalidRequest(f"view is one of {', '.join((*VIEWS, 'products'))}")
    principal = _principal()
    return {
        **READERS[view](context, given, cursor, limit),
        "schema": model.SCHEMA,
        "newest_per_product": newest(context.state, principal),
    }


def newest(state: Any, principal: str) -> dict[str, str | None]:
    return {
        str(r["product"]): model.iso(r["newest"])
        for r in rows(
            state,
            "SELECT product, MAX(last_at) AS newest FROM ai_conversations WHERE principal=?"
            " AND held_until IS NULL GROUP BY product ORDER BY product",
            (principal,),
        )
    }


def today() -> str:
    return datetime.now(UTC).date().isoformat()
