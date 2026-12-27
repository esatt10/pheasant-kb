from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

SECONDS = 2.0
BATCH = 500


def finding_uri(finding_id: str) -> str:
    return f"pheasant://findings/{finding_id}"


def brief_uri(brief_id: str) -> str:
    return f"pheasant://briefs/{brief_id}"


def updated(state: Any, after: tuple[int, int] | None) -> tuple[list[str], tuple[int, int] | None]:
    from pheasant.persistence import change_events, reliance, workspace_scope

    with workspace_scope.pool():
        events = change_events.settled(state, after, BATCH)
        documents = [str(e["item_id"]) for e in events if e["kind"].startswith("document.")]
        briefs = {
            str(row["user_id"])
            for row in reliance.of_documents(state, documents)
            if row["kind"] == reliance.BRIEF
        }
    uris = [finding_uri(str(e["item_id"])) for e in events if e["kind"].startswith("finding.")]
    last = (int(events[-1]["txid"]), int(events[-1]["seq"])) if events else after
    return list(dict.fromkeys([*uris, *(brief_uri(brief) for brief in sorted(briefs))])), last


def newest(state: Any) -> tuple[int, int]:
    from pheasant.persistence import workspace_scope

    with workspace_scope.pool():
        rows = state.rows(
            "SELECT txid, seq FROM change_events "
            "WHERE txid < txid_snapshot_xmin(txid_current_snapshot()) "
            "ORDER BY txid DESC, seq DESC LIMIT 1"
        )
    return (int(rows[0]["txid"]), int(rows[0]["seq"])) if rows else (0, 0)


class FeedBus:
    def __init__(self, state: Any, *, seconds: float = SECONDS) -> None:
        from mcp.server.subscriptions import InMemorySubscriptionBus

        self.state, self.seconds = state, seconds
        self._bus = InMemorySubscriptionBus()
        self._listening = 0
        self._reader: asyncio.Task[None] | None = None

    async def publish(self, event: Any) -> None:
        await self._bus.publish(event)

    def subscribe(self, listener: Callable[[Any], None]) -> Callable[[], None]:
        stop = self._bus.subscribe(listener)
        self._listening += 1
        if self._reader is None or self._reader.done():
            self._reader = asyncio.get_running_loop().create_task(self._read())
        open_ = [True]

        def unsubscribe() -> None:
            stop()
            if open_:
                open_.clear()
                self._listening -= 1

        return unsubscribe

    async def _read(self) -> None:
        from mcp.server.subscriptions import ResourceUpdated

        last: tuple[int, int] | None = None
        while self._listening > 0:
            try:
                if last is None:
                    last = await asyncio.to_thread(newest, self.state)
                else:
                    uris, last = await asyncio.to_thread(updated, self.state, last)
                    for uri in uris:
                        await self.publish(ResourceUpdated(uri=uri))
            except Exception:  # noqa: BLE001 - read again on the next pass
                logger.warning("changes could not be read for subscribers", exc_info=True)
            await asyncio.sleep(self.seconds)


def options(server_class: Any, state: Any) -> dict[str, Any]:
    import inspect

    if "subscriptions" not in inspect.signature(server_class).parameters:
        return {}
    return {"subscriptions": FeedBus(state)}


def register_resources(mcp: Any, tools: Any, anticipated: Any) -> None:
    import json

    from pheasant.mcp_server.work_descriptions import WORK_RESOURCES
    from pheasant.services import briefs, findings

    @mcp.resource("pheasant://findings/{finding_id}", description=WORK_RESOURCES["finding"])
    @anticipated
    def finding_resource(finding_id: str) -> str:
        return json.dumps(findings.get(tools.services, finding_id), default=str)

    @mcp.resource("pheasant://briefs/{brief_id}", description=WORK_RESOURCES["brief"])
    @anticipated
    def brief_resource(brief_id: str) -> str:
        return json.dumps(briefs.again(tools.services, brief_id), default=str)
