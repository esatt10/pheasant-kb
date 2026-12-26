from __future__ import annotations

import gzip
import hashlib
import json
import tempfile
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from pheasant.security.authorization import background_target, require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import bundle, ingest, model, removal, settings, store
from pheasant_capture.ai_history.errors import HistoryNotFound, HistoryOff, ImportHeld
from pheasant_capture.ai_history.matching import Matcher
from pheasant_capture.ai_history.model import Batch, Conversation, Group, ToolCall, Turn
from pheasant_capture.ai_history.readers.exports import EXPORTS
from pheasant_capture.ai_history.readers.exports.files import Export
from pheasant_capture.service import _principal

MAX_BYTES = 2 * 1024**3
HELD_OVER = 0.01
ROUTE = "export"
AT_ONCE = 200
COMPLETE = 0.9
STUCK_SECONDS = 900.0


def packed(batch: Batch) -> bytes:
    held = {
        "product": batch.product,
        "reader": batch.reader,
        "conversations": [asdict(c) for c in batch.conversations.values()],
    }
    return gzip.compress(json.dumps(held, ensure_ascii=False).encode("utf-8"), 5)


def unpacked(data: bytes) -> Batch:
    held = json.loads(gzip.decompress(data))
    batch = Batch(held["product"], ROUTE, held["reader"])
    for given in held["conversations"]:
        batch.conversations[given["native_id"]] = Conversation(
            **{
                **given,
                "group": Group(**given["group"]),
                "turns": [Turn(**t) for t in given["turns"]],
                "calls": [ToolCall(**c) for c in given["calls"]],
            }
        )
    return batch


def masked(batch: Batch, mask: Any, output: bool) -> None:
    def call(made: ToolCall) -> ToolCall:
        kept = mask(made.output) if output and made.output else None
        return replace(made, target=mask(made.target), output=kept)

    for talk in batch.conversations.values():
        talk.title = mask(talk.title)
        talk.group = replace(
            talk.group,
            name=mask(talk.group.name),
            instructions=mask(talk.group.instructions) or None,
        )
        talk.turns = [replace(t, text=mask(t.text)) for t in talk.turns]
        talk.calls = [call(c) for c in talk.calls]


def reader_of(export: Export, product: str | None) -> Any:
    if product and product not in EXPORTS:
        raise InvalidRequest(f"product is one of {', '.join(EXPORTS)}")
    found = [r for name, r in EXPORTS.items() if product in (None, name) and r.finds(export)]
    if not found:
        raise InvalidRequest(
            "I don't recognise this file. Send the ZIP that ChatGPT, Claude or Google Takeout "
            "gave you, or the conversations.json or MyActivity.json inside it."
        )
    return found[0]


def add(
    context: ServiceContext,
    path: Path,
    *,
    name: str = "",
    product: str | None = None,
    keep: bool = False,
    wait: bool = False,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    chosen = settings.load(context.state, principal)
    if not chosen.get("source"):
        raise HistoryOff()
    digest = hashlib.sha256()
    with path.open("rb") as held:
        while block := held.read(1 << 20):
            digest.update(block)
    import_id = model.make_id("im", principal, digest.hexdigest(), product or "")
    done = _row(context, principal, import_id)
    if done is not None and done["state"] in ("stored", "storing") and not _stuck(done):
        return view(done)
    try:
        export = Export(path, name)
    except OSError as exc:
        raise InvalidRequest("I can't read this file") from exc
    try:
        if bundle.finds(export):
            return _bundle(context, principal, chosen, export, import_id, keep=keep)
        reader = reader_of(export, product)
        batch = Batch(reader.PRODUCT, ROUTE, reader.READER)
        reader.read(batch, export)
    finally:
        export.close()
    if not chosen["products"].get(reader.PRODUCT):
        raise InvalidRequest(
            f"{model.PRODUCTS[reader.PRODUCT]} is off. Switch it on first, then import."
        )
    counts = _preview(context, principal, chosen, batch)
    held_back = counts["unknown_share"] > HELD_OVER or not batch.conversations
    row = {
        "import_id": import_id,
        **store.owned(principal, str(chosen["source"])),
        "product": reader.PRODUCT,
        "reader": reader.READER,
        "state": "held" if held_back else "preview",
        "digest": digest.hexdigest(),
        "name": ingest.Mask(context, str(chosen["knowledge_base"]))(name)[:200],
        "complete": int(counts["complete"]),
        "counts_json": json.dumps(counts, sort_keys=True),
        "payload": None if held_back else packed(batch),
        "created_at": time.time(),
    }
    with context.state.conn as conn:
        conn.execute("DELETE FROM ai_imports WHERE import_id=?", (import_id,))
        store.insert(conn, "ai_imports", [row])
    if keep and not held_back:
        return keep_import(context, import_id, wait=wait)
    return view(_row(context, principal, import_id))


def _bundle(
    context: ServiceContext,
    principal: str,
    chosen: dict[str, Any],
    export: Export,
    import_id: str,
    *,
    keep: bool,
) -> dict[str, Any]:
    counts, payload = bundle.preview(context.state, principal, export)
    row = {
        "import_id": import_id,
        **store.owned(principal, str(chosen["source"])),
        "product": bundle.PRODUCT,
        "reader": f"bundle/{model.SCHEMA}",
        "state": "preview" if payload else "held",
        "digest": import_id,
        "name": "AI history bundle",
        "complete": 0,
        "counts_json": json.dumps(counts, sort_keys=True),
        "payload": payload,
        "created_at": time.time(),
    }
    with context.state.conn as conn:
        conn.execute("DELETE FROM ai_imports WHERE import_id=?", (import_id,))
        store.insert(conn, "ai_imports", [row])
    if keep and payload:
        return keep_import(context, import_id)
    return view(_row(context, principal, import_id))


def _preview(
    context: ServiceContext, principal: str, chosen: dict[str, Any], batch: Batch
) -> dict[str, Any]:
    ingest.leave_out(principal, chosen, batch)
    mask = ingest.Mask(context, str(chosen["knowledge_base"]))
    masked(batch, mask, bool(chosen["tool_output"]))
    matcher = Matcher(context.state, principal, batch, lambda text: text)
    matcher.run()
    talks = list(batch.conversations.values())
    ids = [model.conversation_id(principal, batch.product, t.native_id) for t in talks]
    clause, params = context.state.dialect.in_clause("conversation_id", ids)
    known = {
        str(r["conversation_id"])
        for r in context.state.rows(
            f"SELECT conversation_id FROM ai_conversations WHERE {clause}", params
        )
    }
    missing = _missing(context, principal, batch, set(ids) | {str(t.same_as) for t in talks})
    times = [t.at for talk in talks for t in talk.turns]
    unknown = sum(batch.unknown.values())
    groups = {(t.group.kind, t.group.native_id) for t in talks if t.group.kind != "none"}
    return {
        "conversations": len(talks),
        "new": sum(i not in known and not t.same_as for i, t in zip(ids, talks, strict=True)),
        "already_here": len(known),
        "same_as_live": matcher.joined,
        "forgotten": len(matcher.forgotten),
        "turns": sum(len(t.turns) for t in talks),
        "exchanges": sum(len({x.exchange for x in t.turns}) for t in talks),
        "groups": len(groups),
        "guessed": sum(t.guessed for t in talks),
        "from": model.iso(min(times)) if times else None,
        "to": model.iso(max(times)) if times else None,
        "masked": sorted(mask.detectors),
        "unknown_fields": dict(sorted(batch.unknown.items(), key=lambda e: -e[1])[:20]),
        "unknown_share": round(unknown / batch.fields, 5) if batch.fields else 0.0,
        **missing,
    }


def _missing(
    context: ServiceContext, principal: str, batch: Batch, here: set[str]
) -> dict[str, Any]:
    if batch.product == "gemini":
        return {"complete": False, "missing": 0}
    before = {
        str(r["conversation_id"])
        for r in store.rows(
            context.state,
            "SELECT conversation_id FROM ai_conversations WHERE principal=? AND product=?"
            " AND held_until IS NULL AND routes_json=?",
            (principal, batch.product, json.dumps([ROUTE])),
        )
    }
    gone = before - here
    complete = bool(before) and len(before & here) >= COMPLETE * len(before)
    return {"complete": complete, "missing": len(gone) if complete else 0}


def _row(context: ServiceContext, principal: str, import_id: str) -> dict[str, Any] | None:
    return store.one(
        context.state,
        "SELECT * FROM ai_imports WHERE import_id=? AND principal=?",
        (import_id, principal),
    )


def _stuck(row: dict[str, Any]) -> bool:
    counts = json.loads(row["counts_json"])
    since = float(counts.get("beat") or row["created_at"])
    return row["state"] == "storing" and time.time() - since > STUCK_SECONDS


def view(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        raise HistoryNotFound("import", "")
    counts = json.loads(row["counts_json"])
    counts.pop("beat", None)
    name = {**model.PRODUCTS, bundle.PRODUCT: "saved"}[str(row["product"])]
    odd = ", ".join(list(counts.get("unknown_fields") or {})[:5])
    says = {
        "preview": f"{counts['conversations']} {name} conversations, {counts['new']} of them new. "
        "Nothing is stored yet.",
        "held": f"Held: over 1% of this file has a shape I don't know ({odd}). Nothing changed."
        if counts["conversations"]
        else "Held: I found no conversations in this file. Nothing changed.",
        "storing": f"Storing {counts.get('done', 0)} of {counts['conversations']} conversations.",
        "stored": f"{counts.get('stored', 0)} new lines stored from "
        f"{counts['conversations']} conversations.",
        "failed": f"Stopped after {counts.get('done', 0)} conversations. Store it again to finish.",
    }[str(row["state"])]
    return {
        "id": row["import_id"],
        "product": row["product"],
        "product_name": name,
        "name": row["name"],
        "state": row["state"],
        "reader": row["reader"],
        "counts": counts,
        "says": says,
        "created_at": model.iso(row["created_at"]),
        "finished_at": model.iso(row["finished_at"]),
    }


def listing(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    found = store.rows(
        context.state,
        "SELECT import_id, product, name, state, reader, counts_json, created_at, finished_at"
        " FROM ai_imports WHERE principal=? ORDER BY created_at DESC LIMIT 50",
        (_principal(),),
    )
    return {"imports": [view(r) for r in found], "count": len(found)}


def discard(context: ServiceContext, import_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    with context.state.conn as conn:
        done = conn.execute(
            "DELETE FROM ai_imports WHERE import_id=? AND principal=? AND state NOT IN"
            " ('stored', 'storing')",
            (import_id, _principal()),
        )
    return {"discarded": bool(done.rowcount)}


def keep_import(
    context: ServiceContext, import_id: str, *, wait: bool = False, take_names: bool = False
) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    held = _row(context, principal, import_id)
    if held is None:
        raise HistoryNotFound("import", import_id)
    if held["state"] == "held":
        raise ImportHeld(view(held)["says"])
    if held["state"] == "stored" or (held["state"] == "storing" and not _stuck(held)):
        return view(held)
    if held["payload"] is None:
        raise InvalidRequest("send the file again; its preview has expired")
    _progress(context, held, "storing")
    if held["product"] == bundle.PRODUCT:
        return _keep_bundle(context, principal, held, take_names)
    if wait:
        _store(context, principal, held)
    else:
        threading.Thread(
            target=background_target(lambda: _store(context, principal, held)),
            name="ai-history-import",
            daemon=True,
        ).start()
    return view(_row(context, principal, import_id))


def _keep_bundle(
    context: ServiceContext, principal: str, held: dict[str, Any], take_names: bool
) -> dict[str, Any]:
    from pheasant_capture.service import _start_sync

    chosen = settings.load(context.state, principal)
    try:
        told = bundle.put_back(
            context, principal, chosen, bytes(held["payload"]), take_names=take_names
        )
    except Exception:
        _progress(context, held, "failed")
        raise
    _progress(context, held, "stored", **told)
    if told["stored"]:
        _start_sync(context, str(chosen["knowledge_base"]), str(chosen["source"]))
    return view(_row(context, principal, held["import_id"]))


def _progress(context: ServiceContext, held: dict[str, Any], state: str, **more: Any) -> None:
    counts = {**json.loads(held["counts_json"]), **more, "beat": time.time()}
    held["counts_json"] = json.dumps(counts, sort_keys=True)
    held["state"] = state
    done = state in ("stored", "failed")
    context.state.execute(
        "UPDATE ai_imports SET state=?, counts_json=?, finished_at=?,"
        " payload=CASE WHEN ?='stored' THEN NULL ELSE payload END WHERE import_id=?",
        (state, held["counts_json"], time.time() if done else None, state, held["import_id"]),
    )


def _store(context: ServiceContext, principal: str, held: dict[str, Any]) -> None:
    from pheasant_capture.service import _start_sync

    chosen = settings.load(context.state, principal)
    batch = unpacked(bytes(held["payload"]))
    talks = sorted(
        batch.conversations.values(), key=lambda t: max((x.at for x in t.turns), default=0.0)
    )
    stored = twice = done = 0
    try:
        seen = {
            t.same_as or model.conversation_id(principal, batch.product, t.native_id) for t in talks
        }
        for at in range(0, len(talks), AT_ONCE):
            part = Batch(batch.product, ROUTE, batch.reader)
            part.conversations = {t.native_id: t for t in talks[at : at + AT_ONCE]}
            told = ingest.put(context, principal, chosen, part, sync=False)
            stored += told["stored"]
            twice += told["duplicates"]
            done += len(part.conversations)
            _progress(context, held, "storing", done=done, stored=stored, duplicates=twice)
        counts = json.loads(held["counts_json"])
        removed = 0
        if counts["complete"]:
            removed = _hold_missing(context, principal, chosen, batch.product, seen)
        _progress(context, held, "stored", held_missing=removed)
    except Exception:
        _progress(context, held, "failed", done=done, stored=stored)
        raise
    if stored:
        _start_sync(context, str(chosen["knowledge_base"]), str(chosen["source"]))


def _hold_missing(
    context: ServiceContext, principal: str, chosen: dict[str, Any], product: str, here: set[str]
) -> int:
    gone = [
        str(r["conversation_id"])
        for r in store.rows(
            context.state,
            "SELECT conversation_id FROM ai_conversations WHERE principal=? AND product=?"
            " AND held_until IS NULL AND routes_json=?",
            (principal, product, json.dumps([ROUTE])),
        )
        if str(r["conversation_id"]) not in here
    ]
    for conversation in gone:
        removal.hold(context, principal, chosen, conversation, "missing from a newer export")
    return len(gone)


class Upload:
    def __init__(self) -> None:
        self.folder = tempfile.TemporaryDirectory(prefix="pheasant-ai-export-")
        self.path = Path(self.folder.name) / "export"
        self.file = self.path.open("wb")
        self.size = 0

    def write(self, block: bytes) -> None:
        self.size += len(block)
        if self.size > MAX_BYTES:
            raise InvalidRequest("an export is at most 2 GB")
        self.file.write(block)

    def __enter__(self) -> Upload:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.file.close()
        self.folder.cleanup()

    def ready(self) -> Path:
        self.file.flush()
        self.file.close()
        return self.path
