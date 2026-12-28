from __future__ import annotations

import json
import logging
import threading
import urllib.error
from collections.abc import Iterator
from datetime import datetime
from datetime import time as clock
from typing import Any
from zoneinfo import ZoneInfo

from pheasant.persistence import change_events, workspace_scope
from pheasant.security import workers
from pheasant_workplace import store

logger = logging.getLogger(__name__)
DELIVERER = workers.declare(
    "workplace-delivery", "Delivers notices to Slack and Teams", ("knowledge.use",)
).name

INTERVAL_SECONDS = 30.0
BATCH = 100
SNIPPET_CHARS = 400
READER = "workplace"
OLD_FEEDS = ("watch_changes", "watch_notices", "gap_events")


def _snippet(text: str | None) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= SNIPPET_CHARS else text[: SNIPPET_CHARS - 1] + "…"


def _link(base: str, path: str) -> str:
    return f"\n{base}{path}" if base else ""


def _title(services: Any, artifact_id: str) -> str:
    rows = services.state.rows(
        "SELECT title FROM saved_artifacts WHERE kb_id=? AND id=?",
        (services.config.knowledge_base_id, artifact_id),
    )
    return str(rows[0]["title"]) if rows else "a watched question"


def _starting(services: Any) -> bool:
    if store.cursor(services, READER) is not None:
        return False
    store.set_cursor(services, READER, "following")
    return not any(store.cursor(services, feed) for feed in OLD_FEEDS)


def collect(services: Any, base_url: str = "") -> int:
    state, recorded = services.state, 0
    fresh = _starting(services)
    while True:
        with workspace_scope.pool():
            events = change_events.waiting(state, READER, kinds=tuple(MESSAGES), limit=BATCH)
        if not events:
            return recorded
        for event in events:
            try:
                with state.conn:
                    if not fresh and event["kb_id"] in (None, services.config.knowledge_base_id):
                        for key, people, kind, text in MESSAGES[event["kind"]](
                            services, event, base_url
                        ):
                            recorded += _record(services, key, people, kind, text)
                    change_events.acknowledge_in(state, READER, [event["id"]])
            except Exception as exc:  # noqa: BLE001 - tried again later, then set aside
                logger.warning("a change could not be turned into a notice: %s", exc)
                change_events.postpone(state, READER, [event["id"]], str(exc))


def _watch_changed(services: Any, event: dict[str, Any], base_url: str) -> Messages:
    rows = services.state.rows(
        "SELECT id, artifact_id, version, payload_json FROM watch_changes WHERE id=?",
        (event["payload"].get("change"),),
    )
    for row in rows:
        watchers = [
            w["principal"]
            for w in services.state.rows(
                "SELECT principal FROM artifact_watchers WHERE kb_id=? AND artifact_id=? "
                "AND state='active'",
                (services.config.knowledge_base_id, row["artifact_id"]),
            )
        ]
        after = json.loads(row["payload_json"] or "{}").get("after")
        after = after.get("answer") if isinstance(after, dict) else after
        text = (
            f"The answer to “{_title(services, row['artifact_id'])}” changed "
            f"(version {row['version']}).\n{_snippet(after)}"
            + _link(base_url, f"/watches?watch={row['artifact_id']}")
        )
        yield f"wc:{row['id']}", watchers, "watch_change", text


def _watch_notice(services: Any, event: dict[str, Any], base_url: str) -> Messages:
    for row in services.state.rows(
        "SELECT id, principal, question, title, reason FROM watch_notices WHERE id=?",
        (event["item_id"],),
    ):
        name = row["title"] or row["question"] or "a watched artifact"
        text = f"Watch notice for “{name}”: {str(row['reason']).replace('_', ' ')}." + _link(
            base_url, "/watches"
        )
        yield f"wn:{row['id']}", [row["principal"]], "watch_notice", text


def _gap_assigned(services: Any, event: dict[str, Any], base_url: str) -> Messages:
    owner = event["payload"].get("owner")
    if event["payload"].get("action") != "assign" or not owner:
        return
    rows = services.state.rows(
        "SELECT question FROM knowledge_gaps WHERE id=?", (event["item_id"],)
    )
    text = (
        "A knowledge gap was assigned to you: "
        f"“{_snippet(rows[0]['question'] if rows else '')}”." + _link(base_url, "/gaps")
    )
    yield f"ga:{event['version']}", [owner], "gap_assigned", text


def _prepared(services: Any, event: dict[str, Any], base_url: str) -> Messages:
    for row in services.state.rows(
        "SELECT id, person, title, why FROM prepared_items WHERE id=? AND state='open'",
        (event["item_id"],),
    ):
        text = f"Ready for you: {row['title']}.\n{_snippet(row['why'])}" + _link(
            base_url, f"/watches?item={row['id']}"
        )
        yield f"pi:{row['id']}", [row["person"]], "prepared", text


Messages = Iterator[tuple[str, list[str], str, str]]
MESSAGES = {
    change_events.WATCH: _watch_changed,
    change_events.NOTICE: _watch_notice,
    change_events.GAP: _gap_assigned,
    change_events.PREPARED: _prepared,
}


def _record(services: Any, key: str, principals: list[str], kind: str, text: str) -> int:
    recorded = 0
    for destination in store.subscribers(services, sorted(set(principals)), kind):
        if store.claim_notice(
            services,
            f"{key}:{destination['principal']}",
            destination["principal"],
            destination["platform"],
            kind,
            text,
        ):
            recorded += 1
    return recorded


def quiet(destination: dict[str, Any], now: datetime | None = None) -> bool:
    start, end = destination.get("quiet_start"), destination.get("quiet_end")
    if not start or not end:
        return False
    try:
        zone = ZoneInfo(destination.get("tz") or "UTC")
        begin, finish = clock.fromisoformat(start), clock.fromisoformat(end)
    except (ValueError, KeyError):
        return False
    local = (now or datetime.now(tz=zone)).astimezone(zone).time()
    if begin <= finish:
        return begin <= local < finish
    return local >= begin or local < finish


def send(services: Any, row: dict[str, Any], destination: dict[str, Any]) -> None:
    if row["platform"] == "slack":
        from pheasant_workplace import slack

        slack.direct_message(destination["user_id"], row["text"])
        return
    from pheasant_workplace import teams

    chat = store.conversation(services, "teams", destination["team_id"], destination["user_id"])
    if chat is None:
        raise teams.TeamsError("no personal chat with the bot yet; message it once in Teams")
    teams.direct_message(chat["service_url"], chat["conversation_id"], row["text"])


def unclear(error: BaseException) -> bool:
    cause = error.__cause__ or error
    if isinstance(cause, urllib.error.HTTPError):
        return cause.code >= 500
    if isinstance(cause, urllib.error.URLError):
        return False
    return isinstance(cause, OSError)


def deliver(services: Any, now: datetime | None = None) -> dict[str, int]:
    unsent = store.set_unclear(services)
    sent = failed = held = 0
    for row in store.pending(services, BATCH):
        destination = next(
            (
                d
                for d in store.delivery(services, row["principal"])
                if d["platform"] == row["platform"]
            ),
            None,
        )
        if destination is None:
            store.start_sending(services, row["notice_key"], row["platform"])
            store.finish_sending(
                services, row["notice_key"], row["platform"], error="delivery was turned off"
            )
            failed += 1
            continue
        if quiet(destination, now):
            held += 1
            continue
        if not store.start_sending(services, row["notice_key"], row["platform"]):
            continue
        try:
            send(services, row, destination)
        except Exception as exc:  # noqa: BLE001 - recorded where the person can see it
            logger.warning("workplace notice to %s failed: %s", row["platform"], exc)
            unsure = unclear(exc)
            store.finish_sending(
                services, row["notice_key"], row["platform"], error=str(exc), unclear=unsure
            )
            unsent, failed = unsent + unsure, failed + (not unsure)
        else:
            store.finish_sending(services, row["notice_key"], row["platform"])
            sent += 1
    return {"sent": sent, "failed": failed, "held": held, "not_sure": unsent}


def run_once(services: Any, base_url: str = "") -> dict[str, int]:
    recorded = collect(services, base_url)
    return {"recorded": recorded, **deliver(services)}


class DeliveryService:
    def __init__(self, services: Any, interval: float = INTERVAL_SECONDS) -> None:
        self.services = services
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> DeliveryService:
        self._thread = threading.Thread(
            target=workers.running_as(DELIVERER, self._loop),
            name="workplace-delivery",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        from pheasant_workplace.conversation import public_url

        while not self._stop.wait(self.interval):
            try:
                if not store.subscribers_exist(self.services):
                    continue
                run_once(self.services, public_url(self.services))
            except Exception:  # noqa: BLE001 - the next pass tries again
                logger.warning("workplace notice pass failed", exc_info=True)
