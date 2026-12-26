from __future__ import annotations

import json
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from pheasant_capture.ai_history import model
from pheasant_capture.ai_history.model import Batch, Conversation, Group, Turn

LOCK = 721119862
Row = dict[str, Any]


@contextmanager
def writing(state: Any, principal: str) -> Iterator[Any]:
    with state.conn:
        state.conn.execute(
            "SELECT pg_advisory_xact_lock(?, hashtext(?))::text AS held", (LOCK, principal)
        )
        yield state.conn


def rows(state: Any, sql: str, params: Iterable[Any] = ()) -> list[Row]:
    return [dict(r) for r in state.rows(sql, tuple(params))]


def one(state: Any, sql: str, params: Iterable[Any] = ()) -> Row | None:
    found = rows(state, sql, params)
    return found[0] if found else None


def next_seq(state: Any, count: int = 1) -> list[int]:
    if count < 1:
        return []
    return [
        int(r["n"])
        for r in state.rows(
            "SELECT nextval('ai_history_seq') AS n FROM generate_series(1, ?::int)", (count,)
        )
    ]


def insert(conn: Any, table: str, items: list[Row], conflict: str = "") -> None:
    if not items:
        return
    names = list(items[0])
    conn.executemany(
        f"INSERT INTO {table}({', '.join(names)}) VALUES({', '.join('?' for _ in names)}) "
        f"{conflict or 'ON CONFLICT DO NOTHING'}",
        [tuple(item[n] for n in names) for item in items],
    )


def owned(principal: str, source: str) -> Row:
    return {"principal": principal, "source_id": source, "private_owner": principal}


def change(
    state: Any,
    principal: str,
    source: str,
    *,
    action: str,
    kind: str,
    object_id: str,
    made_by: str,
    before: Any = None,
    after: Any = None,
    conversation_id: str | None = None,
    channel_id: str | None = None,
    at: float | None = None,
) -> str:
    seq = next_seq(state)[0]
    change_id = model.make_id("ed", principal, seq)
    insert(
        state.conn,
        "ai_changes",
        [
            {
                "change_id": change_id,
                **owned(principal, source),
                "seq": seq,
                "at": at or time.time(),
                "action": action,
                "object": kind,
                "object_id": object_id,
                "conversation_id": conversation_id,
                "channel_id": channel_id,
                "made_by": made_by,
                "before_json": json.dumps(before or {}, sort_keys=True),
                "after_json": json.dumps(after or {}, sort_keys=True),
            }
        ],
    )
    return change_id


def aliases_with(held: str, name: str, current: str) -> str:
    names = [n for n in json.loads(held or "[]") if n != current]
    if name and name != current and name not in names:
        names.append(name)
    return json.dumps(names[-20:])


def renumber(state: Any, talk_id: str) -> None:
    moved = {
        int(r["old"]): int(r["new"])
        for r in rows(
            state,
            "SELECT MIN(exchange) AS old,"
            " row_number() OVER (ORDER BY MIN(at), MIN(seq)) AS new"
            " FROM ai_turns WHERE conversation_id=? GROUP BY exchange_key",
            (talk_id,),
        )
    }
    if all(old == new for old, new in moved.items()):
        return
    state.conn.execute(
        "UPDATE ai_turns t SET exchange=n.new FROM (SELECT exchange_key,"
        " row_number() OVER (ORDER BY MIN(at), MIN(seq)) AS new FROM ai_turns"
        " WHERE conversation_id=? GROUP BY exchange_key) n"
        " WHERE t.conversation_id=? AND t.exchange_key=n.exchange_key AND t.exchange<>n.new",
        (talk_id, talk_id),
    )
    for span in rows(
        state,
        "SELECT * FROM ai_topic_spans WHERE conversation_id=? AND set_by='you'",
        (talk_id,),
    ):
        first = moved.get(int(span["first_exchange"]), int(span["first_exchange"]))
        last = moved.get(int(span["last_exchange"]), int(span["last_exchange"]))
        state.conn.execute(
            "UPDATE ai_topic_spans SET first_exchange=?, last_exchange=? WHERE span_id=?",
            (min(first, last), max(first, last), span["span_id"]),
        )
    state.conn.execute(
        "DELETE FROM ai_topic_spans WHERE conversation_id=? AND set_by<>'you'", (talk_id,)
    )
    state.conn.execute(
        "UPDATE ai_conversations SET topics_at=0 WHERE conversation_id=?", (talk_id,)
    )


def recount(state: Any, talk_id: str) -> None:
    state.conn.execute(
        "UPDATE ai_conversations c SET exchanges=n.exchanges, turns=n.turns,"
        " started_at=LEAST(c.started_at, n.first), last_at=GREATEST(c.last_at, n.last)"
        " FROM (SELECT COUNT(DISTINCT exchange_key) AS exchanges, COUNT(*) AS turns,"
        " MIN(at) AS first, MAX(at) AS last FROM ai_turns WHERE conversation_id=?) n"
        " WHERE c.conversation_id=?",
        (talk_id, talk_id),
    )


class Writer:
    def __init__(
        self,
        state: Any,
        principal: str,
        source: str,
        batch: Batch,
        mask: Any,
        *,
        gap: float,
        output: bool,
    ) -> None:
        self.state = state
        self.principal = principal
        self.source = source
        self.batch = batch
        self.mask = mask
        self.gap = gap
        self.output = output
        self.now = time.time()
        self.owned = owned(principal, source)
        self.turns: list[Row] = []
        self.calls: list[Row] = []
        self.duplicates = 0
        self.forgotten = 0
        self.touched: dict[str, str] = {}
        self.restored: list[str] = []

    def conn(self) -> Any:
        return self.state.conn

    def group(self, group: Group) -> Row:
        group_id = model.group_id(
            self.principal, self.batch.product, group.kind, group.native_id or "none"
        )
        name = (self.mask(group.name) or model.PRODUCTS[self.batch.product]).strip()[:200]
        held = one(self.state, "SELECT * FROM ai_groups WHERE group_id=?", (group_id,))
        if held is None:
            channel_id = model.make_id("ch", self.principal, group_id)
            insert(
                self.conn(),
                "ai_channels",
                [
                    {
                        "channel_id": channel_id,
                        **self.owned,
                        "name": name,
                        "created_at": self.now,
                        "updated_at": self.now,
                    }
                ],
            )
            held = {
                "group_id": group_id,
                **self.owned,
                "product": self.batch.product,
                "kind": group.kind,
                "native_id": self.mask(group.native_id or "none"),
                "name": name,
                "channel_id": channel_id,
                "instructions": self.mask(group.instructions) or None,
                "instructions_name": group.instructions_name,
                "created_at": self.now,
                "updated_at": self.now,
            }
            insert(self.conn(), "ai_groups", [held])
            change(
                self.state,
                self.principal,
                self.source,
                action="added",
                kind="channel",
                object_id=channel_id,
                made_by="pheasant",
                after={"name": name},
                channel_id=channel_id,
            )
            return held
        if group.name and name != held["name"]:
            self._renamed_group(held, name)
        if group.instructions:
            text = self.mask(group.instructions)
            if text != held.get("instructions"):
                self.conn().execute(
                    "UPDATE ai_groups SET instructions=?, instructions_name=?, updated_at=?"
                    " WHERE group_id=?",
                    (text, group.instructions_name, self.now, group_id),
                )
        return held

    def _renamed_group(self, held: Row, name: str) -> None:
        self.conn().execute(
            "UPDATE ai_groups SET name=?, updated_at=? WHERE group_id=?",
            (name, self.now, held["group_id"]),
        )
        channel = one(
            self.state, "SELECT * FROM ai_channels WHERE channel_id=?", (held["channel_id"],)
        )
        if channel is None or channel["name"] == name:
            return
        yours = channel["name_set_by"] == "you"
        shown = channel["name"] if yours else name
        other = name if yours else channel["name"]
        self.conn().execute(
            "UPDATE ai_channels SET name=?, aliases_json=?, revision=revision+1, updated_at=?"
            " WHERE channel_id=?",
            (
                shown,
                aliases_with(channel["aliases_json"], other, shown),
                self.now,
                channel["channel_id"],
            ),
        )
        change(
            self.state,
            self.principal,
            self.source,
            action="renamed",
            kind="channel",
            object_id=channel["channel_id"],
            made_by=model.PRODUCTS[self.batch.product],
            before={"name": channel["name"]},
            after={"name": shown, "also_known_as": other},
            channel_id=channel["channel_id"],
        )

    def conversation(self, talk: Conversation) -> Row | None:
        conversation_id = talk.same_as or model.conversation_id(
            self.principal, self.batch.product, talk.native_id
        )
        if self._was_forgotten("conversation", conversation_id):
            self.forgotten += len(talk.turns)
            return None
        held = one(
            self.state, "SELECT * FROM ai_conversations WHERE conversation_id=?", (conversation_id,)
        )
        if not talk.turns and held is None:
            return None
        if talk.same_as:
            if held is None:
                return None
            kept = one(self.state, "SELECT * FROM ai_groups WHERE group_id=?", (held["group_id"],))
            self._update(held, talk, kept or {"group_id": held["group_id"]})
            return held
        group = self.group(talk.group)
        if held is None:
            started = min(t.at for t in talk.turns)
            spoken = next((t.text for t in talk.turns if t.voice == "you"), talk.turns[0].text)
            parent = (
                model.conversation_id(self.principal, self.batch.product, talk.parent)
                if talk.parent
                else None
            )
            branch = (
                model.conversation_id(self.principal, self.batch.product, talk.branch_of)
                if talk.branch_of
                else None
            )
            given = talk.title and talk.title_from_product
            held = {
                "conversation_id": conversation_id,
                **self.owned,
                "product": self.batch.product,
                "native_id": talk.native_id,
                "group_id": group["group_id"],
                "channel_id": None,
                "parent_id": parent,
                "branch_of": branch,
                "title": self.mask(talk.title or model.first_words(spoken))[:300],
                "title_set_by": "product" if given else "words",
                "aliases_json": "[]",
                "guessed": int(talk.guessed),
                "routes_json": json.dumps([self.batch.route]),
                "revision": 1,
                "exchanges": 0,
                "turns": 0,
                "started_at": started,
                "last_at": started,
            }
            insert(self.conn(), "ai_conversations", [held])
            return {**held, "held_until": None}
        self._update(held, talk, group)
        return held

    def _update(self, held: Row, talk: Conversation, group: Row) -> None:
        routes = json.loads(held["routes_json"])
        if self.batch.route not in routes:
            routes.append(self.batch.route)
            self.conn().execute(
                "UPDATE ai_conversations SET routes_json=? WHERE conversation_id=?",
                (json.dumps(routes), held["conversation_id"]),
            )
        if talk.group.kind != "none" and held["group_id"] != group["group_id"]:
            old = one(
                self.state, "SELECT kind FROM ai_groups WHERE group_id=?", (held["group_id"],)
            )
            if old is None or old["kind"] == "none" or self.batch.product in model.EXPORTED:
                self.conn().execute(
                    "UPDATE ai_conversations SET group_id=? WHERE conversation_id=?",
                    (group["group_id"], held["conversation_id"]),
                )
                held["group_id"] = group["group_id"]
        title = self.mask(talk.title).strip()[:300] if talk.title_from_product else ""
        if not title or title == held["title"] or title in json.loads(held["aliases_json"]):
            return
        yours = held["title_set_by"] == "you"
        shown = held["title"] if yours else title
        other = title if yours else held["title"]
        self.conn().execute(
            "UPDATE ai_conversations SET title=?, title_set_by=?, aliases_json=?,"
            " revision=revision+1 WHERE conversation_id=?",
            (
                shown,
                "you" if yours else "product",
                aliases_with(held["aliases_json"], other, shown)
                if held["title_set_by"] != "words"
                else held["aliases_json"],
                held["conversation_id"],
            ),
        )
        change(
            self.state,
            self.principal,
            self.source,
            action="renamed",
            kind="conversation",
            object_id=held["conversation_id"],
            made_by=model.PRODUCTS[self.batch.product],
            before={"name": held["title"]},
            after={"name": shown, "also_known_as": other},
            conversation_id=held["conversation_id"],
        )

    def _was_forgotten(self, kind: str, value: str) -> bool:
        return bool(
            self.state.rows(
                "SELECT 1 AS x FROM ai_forgotten WHERE principal=? AND kind=? AND digest=?",
                (self.principal, kind, model.digest(value)),
            )
        )

    def put(self) -> None:
        for talk in self.batch.conversations.values():
            held = self.conversation(talk)
            if held is None:
                continue
            Talk(self, talk, held).write()

    def product_row(self) -> None:
        newest = max(
            (t.at for c in self.batch.conversations.values() for t in c.turns), default=None
        )
        self.conn().execute(
            "INSERT INTO ai_products(principal, product, source_id, private_owner, route, reader,"
            " newest_at, received_at, unknown_json) VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(principal, product) DO UPDATE SET route=excluded.route,"
            " reader=excluded.reader, received_at=excluded.received_at,"
            " newest_at=GREATEST(ai_products.newest_at, excluded.newest_at),"
            " unknown_json=CASE WHEN excluded.unknown_json='{}' THEN ai_products.unknown_json"
            " ELSE excluded.unknown_json END",
            (
                self.principal,
                self.batch.product,
                self.source,
                self.principal,
                self.batch.route,
                self.batch.reader,
                newest,
                self.now,
                json.dumps(self.batch.unknown, sort_keys=True),
            ),
        )


class Talk:
    def __init__(self, writer: Writer, talk: Conversation, held: Row) -> None:
        self.w = writer
        self.talk = talk
        self.id = str(held["conversation_id"])
        self.held = held
        self.exchanges: dict[str, int] = {}
        self.count = int(held["exchanges"])
        self.latest_key: str | None = None
        self.sessions = rows(
            writer.state,
            "SELECT * FROM ai_sessions WHERE conversation_id=? ORDER BY started_at",
            (self.id,),
        )
        self.moved: dict[str, Row] = {}

    def write(self) -> None:
        for at in sorted(self.talk.sittings):
            self._sitting(at)
        fresh = self._fresh(sorted(self.talk.turns, key=lambda t: t.at))
        seqs = next_seq(self.w.state, len(fresh))
        written = [self._turn(turn, seq) for turn, seq in zip(fresh, seqs, strict=True)]
        insert(self.w.conn(), "ai_turns", written)
        self.w.turns += written
        self._calls()
        self._sessions()
        if written and int(self.held["exchanges"]) and self.w.batch.route != "hooks":
            renumber(self.w.state, self.id)
        if written or self.count != int(self.held["exchanges"]):
            self.w.conn().execute(
                "UPDATE ai_conversations SET exchanges=?, turns=turns+?,"
                " started_at=LEAST(started_at, ?), last_at=GREATEST(last_at, ?)"
                " WHERE conversation_id=?",
                (
                    self.count,
                    len(written),
                    min((t["at"] for t in written), default=self.held["started_at"]),
                    max((t["at"] for t in written), default=self.held["last_at"]),
                    self.id,
                ),
            )
        if written:
            self.w.touched[self.id] = str(self.held["group_id"])
            if self.held.get("held_until") is not None:
                self.w.restored.append(self.id)

    def _fresh(self, turns: list[Turn]) -> list[Turn]:
        if not turns:
            return []
        ids = {model.turn_id(self.id, t.key): t for t in turns}
        clause, params = self.w.state.dialect.in_clause("turn_id", list(ids))
        known = {
            str(r["turn_id"])
            for r in self.w.state.rows(f"SELECT turn_id FROM ai_turns WHERE {clause}", params)
        }
        clause, params = self.w.state.dialect.in_clause(
            "digest",
            [model.digest(i) for i in ids]
            + [d for t in turns for d in model.said_digests(self.id, self._hash(t), t.at)],
        )
        gone = {
            str(r["digest"])
            for r in self.w.state.rows(
                f"SELECT digest FROM ai_forgotten WHERE principal=? AND kind='turn' AND {clause}",
                (self.w.principal, *params),
            )
        }
        others = self._other_routes(turns)
        fresh = []
        for turn_id, turn in ids.items():
            said = self._hash(turn)
            if turn_id in known:
                self.w.duplicates += 1
            elif turn.key in self.talk.known:
                self.w.duplicates += 1
                self._seen(self.talk.known[turn.key])
            elif gone and (
                model.digest(turn_id) in gone
                or not gone.isdisjoint(model.said_digests(self.id, said, turn.at))
            ):
                self.w.forgotten += 1
            elif self._same(others.get((turn.voice, said), []), turn):
                self.w.duplicates += 1
            else:
                fresh.append(turn)
        return fresh

    def _hash(self, turn: Turn) -> str:
        return model.match_hash(self.w.principal, turn.voice, self.w.mask(turn.text))

    def _other_routes(self, turns: list[Turn]) -> dict[tuple[str, str], list[Row]]:
        clause, params = self.w.state.dialect.in_clause(
            "match_hash", sorted({self._hash(t) for t in turns})
        )
        found: dict[tuple[str, str], list[Row]] = {}
        for row in rows(
            self.w.state,
            "SELECT turn_id, voice, match_hash, at, seen_json FROM ai_turns"
            f" WHERE principal=? AND conversation_id=? AND {clause} ORDER BY exchange, at",
            (self.w.principal, self.id, *params),
        ):
            found.setdefault((row["voice"], row["match_hash"]), []).append(row)
        return found

    def _same(self, held: list[Row], turn: Turn) -> bool:
        route = self.w.batch.route
        for row in held:
            seen = json.loads(row["seen_json"])
            if route in seen or abs(float(row["at"]) - turn.at) > model.SAME_WITHIN:
                continue
            seen.append(route)
            row["seen_json"] = json.dumps(seen)
            self.w.conn().execute(
                "UPDATE ai_turns SET seen_json=? WHERE turn_id=?",
                (row["seen_json"], row["turn_id"]),
            )
            return True
        return False

    def _seen(self, turn_id: str) -> None:
        route = self.w.batch.route
        self.w.conn().execute(
            "UPDATE ai_turns SET seen_json=(seen_json::jsonb || to_jsonb(?::text))::text"
            " WHERE turn_id=? AND NOT seen_json::jsonb @> to_jsonb(?::text)",
            (route, turn_id, route),
        )

    def _latest(self) -> str:
        if self.latest_key is None:
            row = one(
                self.w.state,
                "SELECT exchange_key FROM ai_turns WHERE conversation_id=?"
                " ORDER BY exchange DESC, seq DESC LIMIT 1",
                (self.id,),
            )
            self.latest_key = str(row["exchange_key"]) if row else "start"
        return self.latest_key

    def _exchange(self, key: str) -> tuple[str, int]:
        if key == model.OPEN:
            key = self._latest()
        if key not in self.exchanges:
            row = one(
                self.w.state,
                "SELECT exchange FROM ai_turns WHERE conversation_id=? AND exchange_key=? LIMIT 1",
                (self.id, key),
            )
            if row is None:
                self.count += 1
            self.exchanges[key] = int(row["exchange"]) if row else self.count
        self.latest_key = key
        return key, self.exchanges[key]

    def _turn(self, turn: Turn, seq: int) -> Row:
        key, number = self._exchange(turn.exchange)
        turn_id = model.turn_id(self.id, turn.key)
        text = self.w.mask(turn.text[: model.MAX_TEXT])
        return {
            "turn_id": turn_id,
            **self.w.owned,
            "conversation_id": self.id,
            "session_id": self._session(turn.at),
            "exchange": number,
            "exchange_key": key,
            "seq": seq,
            "product": self.held["product"],
            "native_id": turn.native_id,
            "voice": turn.voice,
            "model": turn.model,
            "speaker": self.w.mask(turn.speaker) or None,
            "at": turn.at,
            "text": text,
            "match_hash": model.match_hash(self.w.principal, turn.voice, text),
            "masked_json": json.dumps(self.w.mask.found(turn.text, text)),
            "route": self.w.batch.route,
            "reader": self.w.batch.reader,
            "schema": model.SCHEMA,
            "seen_json": json.dumps([self.w.batch.route]),
            "aside": int(turn.aside),
            "artifact_id": model.artifact_of(self.w.source, self.id, turn_id),
        }

    def _sitting(self, at: float) -> None:
        if any(abs(float(s["started_at"]) - at) < 1.0 for s in self.sessions if s["reported"]):
            return
        self._open(at, reported=True)

    def _open(self, at: float, *, reported: bool) -> Row:
        row = {
            "session_id": model.make_id("ss", self.id, "own" if reported else "gap", at),
            **self.w.owned,
            "conversation_id": self.id,
            "number": 0,
            "started_at": at,
            "ended_at": at,
            "reported": int(reported),
        }
        self.sessions.append(row)
        self.sessions.sort(key=lambda s: float(s["started_at"]))
        self.moved[row["session_id"]] = row
        return row

    def _session(self, at: float) -> str:
        own = [s for s in self.sessions if s["reported"] and float(s["started_at"]) <= at + 2.0]
        if own:
            found = own[-1]
        else:
            near = [
                s
                for s in self.sessions
                if float(s["started_at"]) - self.w.gap <= at <= float(s["ended_at"]) + self.w.gap
            ]
            first = not self.sessions and self.w.batch.route == "hooks"
            found = near[-1] if near else self._open(at, reported=first)
        if at > float(found["ended_at"]):
            found["ended_at"] = at
            self.moved[found["session_id"]] = found
        if at < float(found["started_at"]) and not found["reported"]:
            found["started_at"] = at
            self.moved[found["session_id"]] = found
        return str(found["session_id"])

    def _sessions(self) -> None:
        used = {t["session_id"] for t in self.w.turns}
        for number, session in enumerate(self.sessions, start=1):
            if int(session["number"]) != number:
                session["number"] = number
                self.moved[session["session_id"]] = session
        changed = [s for s in self.moved.values() if s["session_id"] in used or s["reported"]]
        insert(
            self.w.conn(),
            "ai_sessions",
            changed,
            "ON CONFLICT(session_id) DO UPDATE SET number=excluded.number,"
            " started_at=excluded.started_at, ended_at=excluded.ended_at",
        )

    def _calls(self) -> None:
        refs: dict[tuple[str, str], list[float]] = {}
        items, outputs = [], []
        root = self._root()
        for call in self.talk.calls:
            key, _number = self._exchange(call.exchange)
            target = self.w.mask(call.target)
            items.append(
                {
                    "call_id": model.make_id("tc", self.id, call.key),
                    **self.w.owned,
                    "conversation_id": self.id,
                    "exchange_key": key,
                    "name": self.w.mask(call.name),
                    "target": target,
                    "ok": None if call.ok is None else int(call.ok),
                    "at": call.at,
                }
            )
            found = _reference(target, root)
            if found:
                refs.setdefault(found, []).append(call.at)
            if self.w.output and call.output:
                outputs.append(
                    Turn(
                        key=f"tool:{call.key}",
                        voice="tool",
                        text=call.output,
                        at=call.at,
                        exchange=key,
                        speaker=call.name,
                    )
                )
        insert(self.w.conn(), "ai_tool_calls", items)
        self.w.calls += items
        fresh = self._fresh(outputs)
        kept = [
            self._turn(t, seq)
            for t, seq in zip(fresh, next_seq(self.w.state, len(fresh)), strict=True)
        ]
        insert(self.w.conn(), "ai_turns", kept)
        self.w.turns += kept
        for turn in self.w.turns:
            if turn["conversation_id"] == self.id:
                for link in model.LINK.findall(turn["text"])[:50]:
                    refs.setdefault(("link", link.rstrip(".,;:")), []).append(turn["at"])
        insert(
            self.w.conn(),
            "ai_refs",
            [
                {
                    "conversation_id": self.id,
                    "kind": kind,
                    "value": value[:500],
                    **self.w.owned,
                    "times": len(times),
                    "last_at": max(times),
                }
                for (kind, value), times in refs.items()
            ],
            "ON CONFLICT(conversation_id, kind, value) DO UPDATE SET"
            " times=ai_refs.times+excluded.times,"
            " last_at=GREATEST(ai_refs.last_at, excluded.last_at)",
        )

    def _root(self) -> str:
        native = self.talk.group.native_id
        return native.removeprefix("root:") if native.startswith("root:") else ""


def _reference(target: str, root: str) -> tuple[str, str] | None:
    if target.startswith(("http://", "https://")):
        return "link", target
    path = target.replace("\\", "/")
    if " " in path or "/" not in path or path.endswith("/"):
        return None
    if root and path.lower().startswith(root + "/"):
        path = path[len(root) + 1 :]
    return "file", path
