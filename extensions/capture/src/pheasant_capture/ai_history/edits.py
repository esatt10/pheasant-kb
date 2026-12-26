from __future__ import annotations

import json
import time
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import model, settings, store, views
from pheasant_capture.ai_history.errors import HistoryChanged, HistoryNotFound, HistoryOff
from pheasant_capture.ai_history.store import Row, one, rows
from pheasant_capture.service import _principal

KEYS = {
    "ai_channels": "channel_id",
    "ai_groups": "group_id",
    "ai_conversations": "conversation_id",
    "ai_topics": "topic_id",
    "ai_topic_spans": "span_id",
}
NAME = {"channel": "name", "conversation": "title", "topic": "name"}
TABLE = {"channel": "ai_channels", "conversation": "ai_conversations", "topic": "ai_topics"}
REVISED = frozenset(TABLE.values())
ACTIONS = {
    "channel": ("rename", "join", "split"),
    "conversation": ("rename", "move"),
    "topic": ("rename", "join", "split", "move", "confirm"),
}


class Edit:
    def __init__(self, context: ServiceContext, principal: str, source: str) -> None:
        self.context = context
        self.state = context.state
        self.principal = principal
        self.source = source
        self.before: list[list[Any]] = []

    def set(self, table: str, row: Row, **values: Any) -> None:
        key = KEYS[table]
        self.before.append([table, row[key], {k: row.get(k) for k in values}, dict(values)])
        names = ", ".join(f"{k}=?" for k in values)
        bump = ", revision=revision+1" if table in REVISED else ""
        self.state.conn.execute(
            f"UPDATE {table} SET {names}{bump} WHERE {key}=? AND principal=?",
            (*values.values(), row[key], self.principal),
        )

    def record(self, action: str, kind: str, row: Row, before: Row, after: Row, **ids: Any) -> str:
        return store.change(
            self.state,
            self.principal,
            self.source,
            action=action,
            kind=kind,
            object_id=str(row[KEYS[TABLE[kind]]]),
            made_by=self.principal,
            before={**before, "rows": self.before},
            after=after,
            **ids,
        )


def _source(context: ServiceContext, principal: str) -> str:
    source = settings.load(context.state, principal).get("source")
    if not source:
        raise HistoryOff()
    return str(source)


def _name(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > 200:
        raise InvalidRequest("a name is 1 to 200 characters")
    return text


def _current(state: Any, principal: str, kind: str, named: str, revision: Any) -> Row:
    held = views.find(state, principal, kind, named)
    if revision is None:
        raise InvalidRequest("send the revision you read, so a newer change is never overwritten")
    if int(revision) != int(held["revision"]):
        raise HistoryChanged(kind, str(held[NAME[kind]]), int(held["revision"]))
    return held


def change(
    context: ServiceContext, kind: str, named: str, action: str, revision: Any, **given: Any
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if action not in ACTIONS.get(kind, ()):
        raise InvalidRequest(f"a {kind} takes {', '.join(ACTIONS.get(kind, ()))}")
    principal = _principal()
    source = _source(context, principal)
    with store.writing(context.state, principal):
        held = _current(context.state, principal, kind, named, revision)
        edit = Edit(context, principal, source)
        change_id = globals()[f"_{action}_{kind}" if action != "rename" else "_rename"](
            edit, kind, held, given
        )
    return {**state_of(context, principal, kind, str(held[KEYS[TABLE[kind]]])), "change": change_id}


def state_of(context: ServiceContext, principal: str, kind: str, object_id: str) -> dict[str, Any]:
    held = views.find(context.state, principal, kind, object_id)
    return {
        "kind": kind,
        "id": held[KEYS[TABLE[kind]]],
        "name": held[NAME[kind]],
        "also_known_as": json.loads(held["aliases_json"]),
        "revision": int(held["revision"]),
    }


def _rename(edit: Edit, kind: str, held: Row, given: Row) -> str:
    name = _name(given.get("name"))
    column = NAME[kind]
    old = str(held[column])
    set_by = "title_set_by" if kind == "conversation" else "name_set_by"
    from_words = held[set_by] in ("words", "pheasant")
    values: Row = {
        column: name,
        set_by: "you",
        "aliases_json": held["aliases_json"]
        if from_words
        else store.aliases_with(held["aliases_json"], old, name),
    }
    if kind == "topic":
        values["state"] = "set"
    edit.set(TABLE[kind], held, **values)
    ids = {f"{kind}_id": held[KEYS[TABLE[kind]]]} if kind != "topic" else {}
    return edit.record("renamed", kind, held, {"name": old}, {"name": name}, **ids)


def _join_channel(edit: Edit, kind: str, held: Row, given: Row) -> str:
    into = views.find(edit.state, edit.principal, "channel", str(given.get("into") or ""))
    if into["channel_id"] == held["channel_id"]:
        raise InvalidRequest("a channel cannot join itself")
    for row in rows(
        edit.state, "SELECT * FROM ai_groups WHERE channel_id=?", (held["channel_id"],)
    ):
        edit.set("ai_groups", row, channel_id=into["channel_id"])
    for row in rows(
        edit.state, "SELECT * FROM ai_conversations WHERE channel_id=?", (held["channel_id"],)
    ):
        edit.set("ai_conversations", row, channel_id=into["channel_id"])
    edit.set(
        "ai_channels",
        into,
        aliases_json=store.aliases_with(into["aliases_json"], held["name"], into["name"]),
    )
    edit.set("ai_channels", held, joined_into=into["channel_id"])
    return edit.record(
        "joined",
        "channel",
        into,
        {"name": held["name"]},
        {"name": into["name"]},
        channel_id=into["channel_id"],
    )


def _new_channel(edit: Edit, name: str) -> Row:
    now = time.time()
    row = {
        "channel_id": model.make_id("ch", edit.principal, "split", now, name),
        **store.owned(edit.principal, edit.source),
        "name": name,
        "name_set_by": "you",
        "created_at": now,
        "updated_at": now,
    }
    store.insert(edit.state.conn, "ai_channels", [row])
    return {**row, "joined_into": None}


def _split_channel(edit: Edit, kind: str, held: Row, given: Row) -> str:
    groups = [str(g) for g in given.get("groups") or ()]
    talks = [str(c) for c in given.get("conversations") or ()]
    if not groups and not talks:
        raise InvalidRequest("split names the groups or conversations that leave the channel")
    made = _new_channel(edit, _name(given.get("name")))
    moved = 0
    for table, ids in (("ai_groups", groups), ("ai_conversations", talks)):
        clause, params = edit.state.dialect.in_clause(KEYS[table], ids)
        for row in rows(
            edit.state,
            f"SELECT * FROM {table} WHERE principal=? AND {clause}",
            (edit.principal, *params),
        ):
            edit.set(table, row, channel_id=made["channel_id"])
            moved += 1
    if moved != len(groups) + len(talks):
        raise HistoryNotFound("group or conversation", ", ".join([*groups, *talks]))
    edit.before.append(["ai_channels", made["channel_id"], {"joined_into": held["channel_id"]}, {}])
    return edit.record(
        "split",
        "channel",
        held,
        {"name": held["name"]},
        {"name": made["name"], "id": made["channel_id"]},
        channel_id=held["channel_id"],
    )


def _move_conversation(edit: Edit, kind: str, held: Row, given: Row) -> str:
    into = views.find(edit.state, edit.principal, "channel", str(given.get("channel") or ""))
    group = one(edit.state, "SELECT * FROM ai_groups WHERE group_id=?", (held["group_id"],)) or {}
    was = held["channel_id"] or group.get("channel_id")
    old = one(edit.state, "SELECT name FROM ai_channels WHERE channel_id=?", (was,)) or {}
    edit.set("ai_conversations", held, channel_id=into["channel_id"])
    return edit.record(
        "moved",
        "conversation",
        held,
        {"channel": old.get("name")},
        {"channel": into["name"]},
        conversation_id=held["conversation_id"],
        channel_id=into["channel_id"],
    )


def _join_topic(edit: Edit, kind: str, held: Row, given: Row) -> str:
    into = views.find(edit.state, edit.principal, "topic", str(given.get("into") or ""))
    if into["topic_id"] == held["topic_id"]:
        raise InvalidRequest("a topic cannot join itself")
    for row in rows(
        edit.state, "SELECT * FROM ai_topic_spans WHERE topic_id=?", (held["topic_id"],)
    ):
        edit.set("ai_topic_spans", row, topic_id=into["topic_id"], set_by="you")
    edit.set(
        "ai_topics",
        into,
        state="set",
        aliases_json=store.aliases_with(into["aliases_json"], held["name"], into["name"]),
    )
    edit.set("ai_topics", held, joined_into=into["topic_id"])
    return edit.record("joined", "topic", into, {"name": held["name"]}, {"name": into["name"]})


def _new_topic(edit: Edit, name: str) -> Row:
    now = time.time()
    row = {
        "topic_id": model.make_id("tp", edit.principal, "own", now, name),
        **store.owned(edit.principal, edit.source),
        "name": name,
        "name_set_by": "you",
        "state": "set",
        "created_at": now,
        "updated_at": now,
    }
    store.insert(edit.state.conn, "ai_topics", [row])
    return row


def _split_topic(edit: Edit, kind: str, held: Row, given: Row) -> str:
    talks = [str(c) for c in given.get("conversations") or ()]
    clause, params = edit.state.dialect.in_clause("conversation_id", talks)
    spans = rows(
        edit.state,
        f"SELECT * FROM ai_topic_spans WHERE topic_id=? AND {clause}",
        (held["topic_id"], *params),
    )
    if not spans:
        raise InvalidRequest("split names the conversations that leave the topic")
    made = _new_topic(edit, _name(given.get("name")))
    for row in spans:
        edit.set("ai_topic_spans", row, topic_id=made["topic_id"], set_by="you")
    edit.before.append(["ai_topics", made["topic_id"], {"joined_into": held["topic_id"]}, {}])
    return edit.record(
        "split",
        "topic",
        held,
        {"name": held["name"]},
        {"name": made["name"], "id": made["topic_id"]},
    )


def _move_topic(edit: Edit, kind: str, held: Row, given: Row) -> str:
    talk = views.find(
        edit.state, edit.principal, "conversation", str(given.get("conversation") or "")
    )
    first = int(given.get("first") or 1)
    last = int(given.get("last") or talk["exchanges"])
    if not 1 <= first <= last <= int(talk["exchanges"]):
        raise InvalidRequest(f"exchanges run from 1 to {talk['exchanges']}")
    spans = rows(
        edit.state,
        "SELECT * FROM ai_topic_spans WHERE conversation_id=? AND first_exchange<=?"
        " AND last_exchange>=?",
        (talk["conversation_id"], last, first),
    )
    now = time.time()
    for row in spans:
        start, end = int(row["first_exchange"]), int(row["last_exchange"])
        pieces = [(a, b) for a, b in ((start, first - 1), (last + 1, end)) if a <= b]
        a, b = pieces[0] if pieces else (0, -1)
        edit.set("ai_topic_spans", row, first_exchange=a, last_exchange=b)
        if len(pieces) == 2:
            _add_span(edit, talk, row["topic_id"], *pieces[1], row["set_by"], now)
    _add_span(edit, talk, held["topic_id"], first, last, "you", now)
    edit.set("ai_topics", held, state="set")
    return edit.record(
        "moved",
        "topic",
        held,
        {},
        {"name": held["name"], "conversation": talk["title"], "exchanges": [first, last]},
        conversation_id=talk["conversation_id"],
    )


def _add_span(
    edit: Edit, talk: Row, topic: str, first: int, last: int, by: str, now: float
) -> None:
    span = {
        "span_id": model.make_id("sp", talk["conversation_id"], topic, first, last, now),
        **store.owned(edit.principal, edit.source),
        "conversation_id": talk["conversation_id"],
        "topic_id": topic,
        "first_exchange": first,
        "last_exchange": last,
        "set_by": by,
    }
    store.insert(edit.state.conn, "ai_topic_spans", [span])
    edit.before.append(
        ["ai_topic_spans", span["span_id"], {"first_exchange": 0, "last_exchange": -1}, {}]
    )


def _confirm_topic(edit: Edit, kind: str, held: Row, given: Row) -> str:
    edit.set("ai_topics", held, state="set", name_set_by="you")
    for row in rows(
        edit.state,
        "SELECT * FROM ai_topic_spans WHERE topic_id=? AND set_by<>'you'",
        (held["topic_id"],),
    ):
        edit.set("ai_topic_spans", row, set_by="you")
    return edit.record("confirmed", "topic", held, {}, {"name": held["name"]})


def undo(context: ServiceContext, change_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    with store.writing(context.state, principal) as conn:
        held = one(
            context.state,
            "SELECT * FROM ai_changes WHERE change_id=? AND principal=?",
            (change_id, principal),
        )
        if held is None:
            raise HistoryNotFound("change", change_id)
        steps = json.loads(held["before_json"]).get("rows") or []
        if held["undone_by"] or held["made_by"] != principal or not steps:
            raise InvalidRequest("that change cannot be undone")
        for table, key, _was, now in steps:
            _unchanged(context.state, table, key, now)
        edit = Edit(context, principal, str(held["source_id"]))
        for table, key, was, _now in reversed(steps):
            row = one(context.state, f"SELECT * FROM {table} WHERE {KEYS[table]}=?", (key,))
            if row is not None:
                edit.set(table, row, **was)
        made = store.change(
            context.state,
            principal,
            str(held["source_id"]),
            action="undid",
            kind=str(held["object"]),
            object_id=str(held["object_id"]),
            made_by=principal,
            before=views._shown(held["after_json"]),
            after=views._shown(held["before_json"]),
            conversation_id=held["conversation_id"],
            channel_id=held["channel_id"],
        )
        conn.execute("UPDATE ai_changes SET undone_by=? WHERE change_id=?", (made, change_id))
    return {"undone": change_id, "change": made}


def _unchanged(state: Any, table: str, key: str, now: Row) -> None:
    row = one(state, f"SELECT * FROM {table} WHERE {KEYS[table]}=?", (key,))
    if row is None:
        raise HistoryNotFound("item", key)
    if any(row.get(k) != v for k, v in now.items()):
        kind = next((k for k, t in TABLE.items() if t == table), "item")
        raise HistoryChanged(
            kind, str(row.get(NAME.get(kind, "")) or key), int(row.get("revision") or 0)
        )


def keep_apart(context: ServiceContext, suggestion: str) -> dict[str, Any]:
    held = settings.get(context)["suggestions_dismissed"]
    return settings.put(context, {"suggestions_dismissed": [*held, suggestion]})
