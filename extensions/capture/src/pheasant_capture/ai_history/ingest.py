from __future__ import annotations

import json
import time
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import model, settings, store
from pheasant_capture.ai_history.model import Batch
from pheasant_capture.ai_history.readers import HOOKS

ENVELOPE = {
    "history",
    "hook",
    "at",
    "agent",
    "product",
    "repo",
    "skip",
    "log",
    "used_at",
    "repo_settings",
    "route",
}


class Mask:
    def __init__(self, context: ServiceContext, kb_id: str) -> None:
        from pheasant_capture.agent_log import _Masker

        self.scanner = _Masker(context, kb_id).scanner
        self.detectors: set[str] = set()
        self._held: dict[str, tuple[str, list[str]]] = {}

    def _of(self, text: str) -> tuple[str, list[str]]:
        held = self._held.get(text)
        if held is None:
            held = self.scanner.mask_text(text)
            if len(self._held) > 4000:
                self._held.clear()
            self._held[text] = held
            self.detectors.update(held[1])
        return held

    def __call__(self, text: Any) -> str:
        return self._of(str(text)[: model.MAX_TEXT])[0] if text else ""

    def found(self, text: str, _masked: str) -> list[str]:
        return self._of(text[: model.MAX_TEXT])[1]


def is_history(event: Any) -> bool:
    return isinstance(event, dict) and event.get("history") is True


def _parsed(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _off(event: dict[str, Any]) -> bool:
    return bool(event.get("skip")) or str(event.get("log") or "").lower() in ("off", "false")


def record(context: ServiceContext, events: list[dict[str, Any]]) -> dict[str, Any]:
    require_permission("knowledge.use")
    from pheasant_capture.trail import MAX_BATCH, _principal, _when

    if len(events) > MAX_BATCH:
        raise InvalidRequest(f"at most {MAX_BATCH} events per batch")
    principal = _principal()
    chosen = settings.load(context.state, principal)
    now = time.time()
    batches: dict[str, Batch] = {}
    dropped: dict[str, int] = {}
    used: dict[str, float] = {}

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    for index, event in enumerate(events):
        product = str(event.get("product") or event.get("agent") or "")
        reader = HOOKS.get(product)
        if reader is None:
            raise InvalidRequest(f"event {index}: product is one of {', '.join(HOOKS)}")
        if not chosen["products"].get(product) or not chosen.get("source"):
            drop("product_off")
            continue
        if chosen["paused"]:
            drop("paused")
            continue
        if _off(event):
            drop("repository_off")
            continue
        at = _when(event.get("at"), now)
        if event.get("used_at"):
            used[product] = max(used.get(product, 0.0), _when(event["used_at"], now))
        hook = _parsed(event.get("hook"))
        if not hook:
            if not event.get("used_at"):
                drop("empty")
            continue
        route = str(event.get("route") or "hooks")[:40]
        batch = batches.setdefault(product, Batch(product, route, reader.READER))
        reader.read(batch, event, hook, at)
    results = [put(context, principal, chosen, batch, drop) for batch in batches.values()]
    for product, at in used.items():
        context.state.execute(
            "INSERT INTO ai_products(principal, product, source_id, private_owner, used_at)"
            " VALUES(?,?,?,?,?) ON CONFLICT(principal, product) DO UPDATE SET"
            " used_at=GREATEST(ai_products.used_at, excluded.used_at)",
            (principal, product, chosen["source"], principal, at),
        )
    return {
        "received": len(events),
        "stored": sum(r["stored"] for r in results),
        "duplicates": sum(r["duplicates"] for r in results),
        "forgotten": sum(r["forgotten"] for r in results),
        "tools": sum(r["tools"] for r in results),
        "dropped": dropped,
        "masked": sorted({d for r in results for d in r["masked"]}),
        "conversations": sorted({c for r in results for c in r["conversations"]}),
    }


def leave_out(principal: str, chosen: dict[str, Any], batch: Batch, drop: Any = None) -> None:
    left = {v.lower() for v in chosen["left_out"]}
    taken_in = {v.lower() for v in chosen["other_people"]}
    for native, talk in list(batch.conversations.items()):
        group = talk.group
        names = {
            group.name.lower(),
            group.native_id.lower(),
            group.native_id.lower().split(":", 1)[-1],
            model.group_id(principal, batch.product, group.kind, group.native_id or "none"),
        }
        if left & names or (group.shared and not taken_in & names):
            del batch.conversations[native]
            if drop is not None:
                drop("left_out")


def put(
    context: ServiceContext,
    principal: str,
    chosen: dict[str, Any],
    batch: Batch,
    drop: Any = None,
    *,
    sync: bool = True,
) -> dict[str, Any]:
    from pheasant_capture.ai_history import removal
    from pheasant_capture.service import _start_sync

    leave_out(principal, chosen, batch, drop)
    source = str(chosen["source"])
    mask = Mask(context, str(chosen["knowledge_base"]))
    writer = store.Writer(
        context.state,
        principal,
        source,
        batch,
        mask,
        gap=float(chosen["session_gap_minutes"]) * 60.0,
        output=bool(chosen["tool_output"]),
    )
    with store.writing(context.state, principal):
        writer.put()
        writer.product_row()
    gone = [t for t in batch.conversations.values() if t.gone]
    for talk in gone:
        conversation = model.conversation_id(principal, batch.product, talk.native_id)
        if talk.gone == "aged_out":
            continue
        removal.hold(context, principal, chosen, conversation, "deleted in the product")
    for conversation in writer.restored:
        removal.release(context, principal, chosen, conversation)
    if writer.turns and sync:
        _start_sync(context, str(chosen["knowledge_base"]), source)
    return {
        "stored": len(writer.turns),
        "duplicates": writer.duplicates,
        "forgotten": writer.forgotten,
        "tools": len(writer.calls),
        "masked": sorted(mask.detectors),
        "conversations": sorted(writer.touched),
    }
