from __future__ import annotations

import gzip
import json
import re
import shutil
import tempfile
import time
import zipfile
from collections.abc import Iterator
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import yaml

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import atif, model, settings, store
from pheasant_capture.ai_history.errors import HistoryOff, ImportHeld
from pheasant_capture.ai_history.readers.exports.files import Export
from pheasant_capture.ai_history.store import Row, rows
from pheasant_capture.service import _principal

PRODUCT = "bundle"
ROOT = "ai-history"
OWNED = frozenset({"principal", "source_id", "private_owner"})
CARD = re.compile(r"\A---\n(.*?)\n---\n", re.S)
KEYS = {
    "ai_channels": "channel_id",
    "ai_groups": "group_id",
    "ai_topics": "topic_id",
    "ai_conversations": "conversation_id",
    "ai_sessions": "session_id",
    "ai_topic_spans": "span_id",
    "ai_turns": "turn_id",
    "ai_turn_marks": "turn_id",
    "ai_tool_calls": "call_id",
    "ai_refs": "value",
    "ai_changes": "change_id",
}
NAMES = {
    "ai_channels": ("channel", "name"),
    "ai_topics": ("topic", "name"),
    "ai_conversations": ("conversation", "title"),
}


def producer() -> str:
    try:
        return f"pheasant/{'.'.join(version('pheasant-kb').split('.')[:2])}"
    except PackageNotFoundError:
        return "pheasant/2"


def owner_mark(principal: str) -> str:
    return model.digest("ai-history-owner", principal)[:24]


def bare(row: Row, *without: str) -> Row:
    return {k: v for k, v in row.items() if k not in OWNED and k not in without and v is not None}


def _card(front: dict[str, Any], body: str) -> str:
    held = yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=1000)
    return f"---\n{held}---\n\n{body.rstrip()}\n"


def _text(value: str) -> str:
    return re.sub(r"([\\\[\]*_`<>])", r"\\\1", " ".join(str(value).split())) or "Untitled"


class Bundle:
    def __init__(self, state: Any, principal: str) -> None:
        self.state = state
        self.principal = principal
        self.at = time.time()
        self.listed: dict[str, list[str]] = {}

    def _all(self, table: str, order: str) -> list[Row]:
        return rows(
            self.state,
            f"SELECT * FROM {table} WHERE principal=? ORDER BY {order}",
            (self.principal,),
        )

    def _made(self, at: float) -> dict[str, str]:
        return {"by": producer(), "at": atif.moment(at)}

    def files(self) -> Iterator[tuple[str, str]]:
        channels = self._all("ai_channels", "channel_id")
        groups = self._all("ai_groups", "group_id")
        topics = self._all("ai_topics", "topic_id")
        by_group = {g["group_id"]: g for g in groups}
        self.channels = {c["channel_id"]: c for c in channels}
        self.topics = {t["topic_id"]: t for t in topics}
        for channel in channels:
            yield self._channel(
                channel, [g for g in groups if g["channel_id"] == channel["channel_id"]]
            )
        for topic in topics:
            yield self._topic(topic)
        talks = rows(
            self.state,
            "SELECT * FROM ai_conversations WHERE principal=? AND held_until IS NULL"
            " ORDER BY started_at, conversation_id",
            (self.principal,),
        )
        for talk in talks:
            yield from self._talk(talk, by_group.get(talk["group_id"]) or {})
        yield from self._changes()
        for folder, found in sorted(self.listed.items()):
            title = folder.rsplit("/", 1)[-1].replace("-", " ").capitalize()
            yield f"{folder}/index.md", f"# {title}\n\n" + "\n".join(found) + "\n"
        yield "index.md", self._index(len(talks))

    def _list(self, folder: str, name: str, title: str, says: str) -> None:
        self.listed.setdefault(folder, []).append(f"* [{_text(title)}]({name}) - {says}")

    def _retired(self, row: Row, folder: str) -> dict[str, Any]:
        if not row.get("joined_into"):
            return {}
        return {"status": "deprecated", "superseded_by": f"/{folder}/{row['joined_into']}.md"}

    def _channel(self, row: Row, groups: list[Row]) -> tuple[str, str]:
        path = f"{row['channel_id']}.md"
        said = ", ".join(
            sorted({f"{g['name']} ({model.PRODUCTS[str(g['product'])]})" for g in groups})
        )
        self._list("channels", path, row["name"], said or "Joined into another channel")
        front = {
            "type": "AI Channel",
            "title": row["name"],
            "description": said or "A channel that was joined into another.",
            "tags": ["ai-history"],
            "generated": self._made(float(row["updated_at"])),
            **self._retired(row, "channels"),
            "x-pheasant-channel": bare(row, "revision"),
            "x-pheasant-groups": [bare(g, "channel_id") for g in groups],
        }
        known = json.loads(row["aliases_json"])
        body = [f"# {_text(row['name'])}", ""]
        if known:
            body += [f"Also known as {', '.join(_text(k) for k in known)}.", ""]
        body += [f"* {_text(g['name'])}, {model.PRODUCTS[str(g['product'])]}" for g in groups]
        return f"channels/{path}", _card(front, "\n".join(body))

    def _topic(self, row: Row) -> tuple[str, str]:
        path = f"{row['topic_id']}.md"
        says = "Suggested by pheasant" if row["state"] == "suggested" else "Set by the owner"
        self._list("topics", path, row["name"], says)
        front = {
            "type": "AI Topic",
            "title": row["name"],
            "description": says,
            "tags": ["ai-history"],
            "generated": self._made(float(row["updated_at"])),
            **self._topic_status(row),
            "x-pheasant-topic": bare(row, "revision", "vector_json"),
        }
        return f"topics/{path}", _card(front, f"# {_text(row['name'])}\n\n{says}.")

    def _topic_status(self, row: Row) -> dict[str, Any]:
        held = self._retired(row, "topics")
        return held or ({"status": "draft"} if row["state"] == "suggested" else {})

    def _of(self, table: str, talk_id: str, order: str) -> list[Row]:
        return rows(
            self.state,
            f"SELECT * FROM {table} WHERE conversation_id=? ORDER BY {order}",
            (talk_id,),
        )

    def _talk(self, talk: Row, group: Row) -> Iterator[tuple[str, str]]:
        talk_id = str(talk["conversation_id"])
        month = atif.moment(float(talk["started_at"]))[:7]
        folder = f"conversations/{month}"
        channel_id = talk["channel_id"] or group.get("channel_id")
        channel = self.channels.get(channel_id) or {"name": "No channel"}
        spans = self._of("ai_topic_spans", talk_id, "first_exchange, span_id")
        turns = self._of("ai_turns", talk_id, "at, turn_id")
        marks = rows(
            self.state,
            "SELECT m.* FROM ai_turn_marks m JOIN ai_turns t ON t.turn_id=m.turn_id"
            " WHERE t.conversation_id=? ORDER BY m.turn_id",
            (talk_id,),
        )
        product = model.PRODUCTS[str(talk["product"])]
        self._list(
            folder, f"{talk_id}.md", talk["title"], f"{product}, {talk['exchanges']} exchanges"
        )
        front = {
            "type": "AI Conversation",
            "title": talk["title"],
            "description": f"{product}, {talk['exchanges']} exchanges.",
            "resource": f"pheasant://ai/{talk_id}",
            "tags": ["ai-history", str(talk["product"])],
            "generated": self._made(float(talk["last_at"])),
            "x-pheasant-schema": model.SCHEMA,
            "x-pheasant-topics": [
                {
                    "topic": s["topic_id"],
                    "from": int(s["first_exchange"]),
                    "to": int(s["last_exchange"]),
                    "set_by": s["set_by"],
                    "id": s["span_id"],
                }
                for s in spans
            ],
            "x-pheasant-conversation": bare(talk, "revision"),
            "x-pheasant-sessions": [
                bare(s, "conversation_id") for s in self._of("ai_sessions", talk_id, "number")
            ],
            "x-pheasant-refs": [
                bare(r, "conversation_id") for r in self._of("ai_refs", talk_id, "kind, value")
            ],
            "x-pheasant-marks": [bare(m) for m in marks],
        }
        about = ", ".join(
            dict.fromkeys(
                f"[{_text(self.topics[s['topic_id']]['name'])}](/topics/{s['topic_id']}.md)"
                for s in spans
                if s["topic_id"] in self.topics and int(s["last_exchange"]) > 0
            )
        )
        where = f"In [{_text(channel['name'])}](/channels/{channel_id}.md)"
        body = f"{where}{f', about {about}' if about else ''}. [Turns]({talk_id}.atif-e.jsonl)"
        yield f"{folder}/{talk_id}.md", _card(front, body)
        calls = self._of("ai_tool_calls", talk_id, "at, call_id")
        yield f"{folder}/{talk_id}.atif-e.jsonl", "".join(atif.lines(talk, turns, calls, self.at))
        said = {t["turn_id"]: t for t in turns}
        for mark in marks:
            if mark["mark"] == "confirmed":
                yield self._decision(talk, folder, said[mark["turn_id"]], mark)

    def _decision(self, talk: Row, folder: str, turn: Row, mark: Row) -> tuple[str, str]:
        name = f"dc_{str(turn['turn_id']).removeprefix('tn_')}.md"
        title = model.first_words(str(turn["text"]))
        self._list("decisions", name, title, atif.moment(float(mark["at"]))[:10])
        front = {
            "type": "Decision",
            "title": title,
            "description": f"Confirmed by the owner in {model.PRODUCTS[str(talk['product'])]}.",
            "resource": f"pheasant://ai/{turn['turn_id']}",
            "tags": ["ai-history", "decision"],
            "generated": self._made(float(turn["at"])),
            "verified": [{"by": "human:owner", "at": atif.moment(float(mark["at"]))}],
        }
        quoted = "\n".join(f"> {line}" for line in str(turn["text"]).splitlines())
        link = f"[{_text(talk['title'])}](/{folder}/{talk['conversation_id']}.md)"
        voice = model.VOICE_WORDS[str(turn["voice"])]
        return f"decisions/{name}", _card(front, f"{voice}, in {link}:\n\n{quoted}")

    def _changes(self) -> Iterator[tuple[str, str]]:
        held = [c for c in self._all("ai_changes", "seq") if c["action"] != "forgot"]
        yield (
            "changes.jsonl",
            "".join(
                json.dumps(bare(c, "seq"), ensure_ascii=False, sort_keys=True) + "\n" for c in held
            ),
        )

    def _index(self, talks: int) -> str:
        front = {
            "okf_version": "0.3",
            "title": "AI history",
            "description": f"{talks} conversations with AI products, taken out of pheasant.",
            "license": "Private. Not for sharing.",
            "x-pheasant-schema": model.SCHEMA,
            "x-pheasant-owner": owner_mark(self.principal),
        }
        listed = [
            f"* [{f.split('/')[-1].capitalize()}]({f}/) - {len(found)} files"
            for f, found in sorted(self.listed.items())
        ]
        return _card(front, "# AI history\n\n" + "\n".join(listed))


def write_zip(state: Any, principal: str, path: Path) -> int:
    count = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for name, text in Bundle(state, principal).files():
            out.writestr(f"{ROOT}/{name}", text)
            count += 1
    return count


def taken_out(context: ServiceContext) -> Path:
    require_permission("knowledge.use")
    principal = _principal()
    if not settings.load(context.state, principal).get("source"):
        raise HistoryOff()
    with tempfile.NamedTemporaryFile(
        prefix="pheasant-ai-history-", suffix=".zip", delete=False
    ) as f:
        path = Path(f.name)
    try:
        write_zip(context.state, principal, path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def folder_of(config: Any, principal: str, name: str | None = None) -> Path:
    base = Path(config.pheasant.exports_path) / "ai-history" / owner_mark(principal)
    return base / name if name else base


def nightly(state: Any, config: Any) -> int:
    done = 0
    for row in rows(state, "SELECT DISTINCT principal FROM ai_conversations"):
        principal = str(row["principal"])
        name = settings.load(state, principal).get("bundle_folder")
        if not name:
            continue
        folder = folder_of(config, principal, str(name))
        fresh = folder.with_name(f".{folder.name}.new")
        shutil.rmtree(fresh, ignore_errors=True)
        for path, text in Bundle(state, principal).files():
            target = fresh / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        for old in folder.parent.iterdir():
            if old != fresh:
                shutil.rmtree(old, ignore_errors=True)
        fresh.rename(folder)
        done += 1
    return done


def drop_folder(config: Any, principal: str) -> None:
    shutil.rmtree(folder_of(config, principal), ignore_errors=True)


def finds(export: Export) -> bool:
    return bool(_index_of(export))


def _index_of(export: Export) -> tuple[str, dict[str, Any]] | None:
    for member in sorted(export.named(r"(^|/)index\.md$"), key=lambda m: len(m.name))[:3]:
        front = _front(export.read(member))
        if "x-pheasant-schema" in front:
            return member.name.removesuffix("index.md"), front
    return None


def _front(data: bytes) -> dict[str, Any]:
    found = CARD.match(data.decode("utf-8", "replace").replace("\r\n", "\n"))
    if not found:
        return {}
    try:
        held = yaml.load(found.group(1), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise InvalidRequest("a page in this bundle isn't readable") from exc
    return held if isinstance(held, dict) else {}


def newer(schema: str) -> bool:
    name, _, number = str(schema).partition("/")
    ours = model.SCHEMA.partition("/")
    return name != ours[0] or not number.isdigit() or int(number) > int(ours[2])


def tables(export: Export, principal: str) -> dict[str, list[Row]]:
    found = _index_of(export)
    if found is None:
        raise InvalidRequest("this isn't an AI history bundle")
    root, front = found
    if front.get("x-pheasant-owner") != owner_mark(principal):
        raise InvalidRequest("this bundle was taken out by another account, so nothing was read")
    out: dict[str, list[Row]] = {name: [] for name in KEYS}
    if newer(str(front["x-pheasant-schema"])):
        return out
    for member in export.members:
        path = member.name.removeprefix(root)
        if path.startswith("channels/ch_"):
            card = _front(export.read(member))
            channel = card["x-pheasant-channel"]
            out["ai_channels"].append(channel)
            for group in card.get("x-pheasant-groups") or []:
                out["ai_groups"].append({**group, "channel_id": channel["channel_id"]})
        elif path.startswith("topics/tp_"):
            out["ai_topics"].append(_front(export.read(member))["x-pheasant-topic"])
        elif path.startswith("conversations/") and path.endswith(".md") and "/cv_" in path:
            _conversation(out, _front(export.read(member)))
        elif path.endswith(".atif-e.jsonl"):
            talk = {"conversation_id": path.rsplit("/", 1)[-1].removesuffix(".atif-e.jsonl")}
            turns, calls = atif.read(export.read(member))
            out["ai_turns"] += [{**t, **talk} for t in turns]
            out["ai_tool_calls"] += [{**c, **talk} for c in calls]
        elif path == "changes.jsonl":
            for line in export.read(member).decode("utf-8").splitlines():
                out["ai_changes"].append(json.loads(line))
    return out


def _conversation(out: dict[str, list[Row]], card: dict[str, Any]) -> None:
    talk = card["x-pheasant-conversation"]
    of = {"conversation_id": talk["conversation_id"]}
    out["ai_conversations"].append(talk)
    out["ai_sessions"] += [{**s, **of} for s in card.get("x-pheasant-sessions") or []]
    out["ai_refs"] += [{**r, **of} for r in card.get("x-pheasant-refs") or []]
    out["ai_turn_marks"] += card.get("x-pheasant-marks") or []
    out["ai_topic_spans"] += [
        {
            **of,
            "span_id": s["id"],
            "topic_id": s["topic"],
            "first_exchange": s["from"],
            "last_exchange": s["to"],
            "set_by": s["set_by"],
        }
        for s in card.get("x-pheasant-topics") or []
    ]


def _here(state: Any, principal: str, table: str, ids: list[str]) -> dict[str, Row]:
    key = KEYS[table]
    out: dict[str, Row] = {}
    for at in range(0, len(ids), 5000):
        clause, params = state.dialect.in_clause(key, ids[at : at + 5000])
        for row in rows(
            state, f"SELECT * FROM {table} WHERE principal=? AND {clause}", (principal, *params)
        ):
            out[str(row[key])] = row
    return out


def preview(state: Any, principal: str, export: Export) -> tuple[dict[str, Any], bytes | None]:
    _root, front = _index_of(export) or ("", {})
    schema = str(front.get("x-pheasant-schema"))
    held = tables(export, principal)
    ids = {t: [str(r[KEYS[t]]) for r in held[t]] for t in ("ai_turns", *NAMES)}
    here = {t: _here(state, principal, t, found) for t, found in ids.items()}
    names = [
        {
            "kind": kind,
            "id": row[KEYS[table]],
            "here": here[table][str(row[KEYS[table]])][column],
            "in_file": row[column],
        }
        for table, (kind, column) in NAMES.items()
        for row in held[table]
        if str(row[KEYS[table]]) in here[table]
        and here[table][str(row[KEYS[table]])][column] != row[column]
    ]
    times = [float(t["at"]) for t in held["ai_turns"]]
    counts = {
        "conversations": len(ids["ai_conversations"]),
        "new": len(ids["ai_conversations"]) - len(here["ai_conversations"]),
        "already_here": len(here["ai_conversations"]),
        "turns": len(ids["ai_turns"]),
        "new_turns": len(ids["ai_turns"]) - len(here["ai_turns"]),
        "topics": len(ids["ai_topics"]),
        "names_changed": names[:200],
        "names_changed_count": len(names),
        "from": model.iso(min(times)) if times else None,
        "to": model.iso(max(times)) if times else None,
        "complete": False,
        "missing": 0,
        "unknown_fields": {} if not newer(schema) else {f"schema {schema}": 1},
        "unknown_share": 1.0 if newer(schema) else 0.0,
    }
    packed = gzip.compress(json.dumps(held, ensure_ascii=False).encode(), 5)
    return counts, None if newer(schema) else packed


def put_back(
    context: ServiceContext, principal: str, chosen: Row, payload: bytes, *, take_names: bool
) -> dict[str, int]:
    from pheasant_capture.ai_history.ingest import Mask

    held = json.loads(gzip.decompress(payload))
    if not isinstance(held, dict):
        raise ImportHeld("this bundle isn't readable")
    state, source = context.state, str(chosen["source"])
    mask = Mask(context, str(chosen["knowledge_base"]))
    with store.writing(state, principal) as conn:
        return _Return(state, conn, principal, source, mask, held).run(take_names)


class _Return:
    def __init__(
        self, state: Any, conn: Any, principal: str, source: str, mask: Any, held: dict[str, Any]
    ) -> None:
        self.state, self.conn, self.principal = state, conn, principal
        self.source, self.mask, self.held = source, mask, held
        self.columns: dict[str, set[str]] = {}

    def _gone(self) -> tuple[set[str], set[str]]:
        found = {"conversation": set(), "turn": set()}
        for row in rows(
            self.state,
            "SELECT kind, digest FROM ai_forgotten WHERE principal=?",
            (self.principal,),
        ):
            found.setdefault(str(row["kind"]), set()).add(str(row["digest"]))
        return found["conversation"], found["turn"]

    def _put(self, table: str, items: list[Row]) -> None:
        if table not in self.columns:
            self.columns[table] = {
                str(r["column_name"])
                for r in self.state.rows(
                    "SELECT column_name FROM information_schema.columns WHERE table_name=?"
                    " AND table_schema=current_schema()",
                    (table,),
                )
            }
        by_shape: dict[tuple[str, ...], list[Row]] = {}
        for item in items:
            row = {k: v for k, v in item.items() if k in self.columns[table] and v is not None}
            row.update(store.owned(self.principal, self.source))
            by_shape.setdefault(tuple(sorted(row)), []).append(
                {name: row[name] for name in sorted(row)}
            )
        for found in by_shape.values():
            store.insert(self.conn, table, found)

    def run(self, take_names: bool) -> dict[str, int]:
        talks_gone, turns_gone = self._gone()
        held = self.held
        talks = [
            t
            for t in held["ai_conversations"]
            if model.digest(t["conversation_id"]) not in talks_gone
        ]
        ids = {t["conversation_id"] for t in talks}
        turns = [
            t
            for t in held["ai_turns"]
            if t["conversation_id"] in ids and model.digest(t["turn_id"]) not in turns_gone
        ]
        for turn in turns:
            turn["text"] = self.mask(turn["text"])
            turn["match_hash"] = model.match_hash(self.principal, turn["voice"], turn["text"])
            turn["artifact_id"] = model.artifact_of(
                self.source, turn["conversation_id"], turn["turn_id"]
            )
        here = _here(self.state, self.principal, "ai_turns", [t["turn_id"] for t in turns])
        talks_here = _here(self.state, self.principal, "ai_conversations", sorted(ids))
        product = {t["conversation_id"]: t["product"] for t in talks}
        fresh = [t for t in turns if t["turn_id"] not in here]
        for turn, seq in zip(fresh, store.next_seq(self.state, len(fresh)), strict=True):
            turn.update(seq=seq, product=product[turn["conversation_id"]])
        renamed = self._names() if take_names else 0
        own_spans = {
            str(r["conversation_id"])
            for r in rows(
                self.state,
                "SELECT DISTINCT conversation_id FROM ai_topic_spans WHERE principal=?",
                (self.principal,),
            )
        }
        for table in ("ai_channels", "ai_groups", "ai_topics"):
            self._put(table, held[table])
        self._put("ai_conversations", talks)
        self._put("ai_turns", fresh)
        kept = {t["turn_id"] for t in turns}
        for table in ("ai_sessions", "ai_tool_calls", "ai_refs"):
            self._put(table, [r for r in held[table] if r["conversation_id"] in ids])
        self._put("ai_turn_marks", [m for m in held["ai_turn_marks"] if m["turn_id"] in kept])
        self._put(
            "ai_topic_spans",
            [
                s
                for s in held["ai_topic_spans"]
                if s["conversation_id"] in ids and s["conversation_id"] not in own_spans
            ],
        )
        changes = [
            c
            for c in held["ai_changes"]
            if not c.get("conversation_id") or c["conversation_id"] in ids
        ]
        for change, seq in zip(changes, store.next_seq(self.state, len(changes)), strict=True):
            change["seq"] = seq
        self._put("ai_changes", changes)
        for talk_id in sorted({t["conversation_id"] for t in fresh} & set(talks_here)):
            store.renumber(self.state, talk_id)
            store.recount(self.state, talk_id)
        for name in sorted(set(product.values())):
            self.conn.execute(
                "INSERT INTO ai_products(principal, product, source_id, private_owner, route)"
                " VALUES(?,?,?,?,'bundle') ON CONFLICT DO NOTHING",
                (self.principal, name, self.source, self.principal),
            )
        return {
            "stored": len(fresh),
            "duplicates": len(turns) - len(fresh),
            "forgotten": len(held["ai_turns"]) - len(turns),
            "renamed": renamed,
        }

    def _names(self) -> int:
        done = 0
        for table, (kind, column) in NAMES.items():
            key = KEYS[table]
            here = _here(self.state, self.principal, table, [str(r[key]) for r in self.held[table]])
            for row in self.held[table]:
                own = here.get(str(row[key]))
                if own is None or own[column] == row[column]:
                    continue
                self.conn.execute(
                    f"UPDATE {table} SET {column}=?, aliases_json=?, revision=revision+1"
                    f" WHERE {key}=?",
                    (
                        self.mask(row[column]),
                        store.aliases_with(own["aliases_json"], own[column], row[column]),
                        row[key],
                    ),
                )
                store.change(
                    self.state,
                    self.principal,
                    self.source,
                    action="renamed",
                    kind=kind,
                    object_id=str(row[key]),
                    made_by="A bundle you brought back",
                    before={"name": own[column]},
                    after={"name": row[column]},
                )
                done += 1
        return done
