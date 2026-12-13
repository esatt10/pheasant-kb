"""Watch and gap notices sent as chat messages.

The region already records the facts: a watched question's answer changed
(``watch_changes``), a watched artifact left or came back (``watch_notices``),
a knowledge gap was assigned to someone (``knowledge_gap_events``). This
service reads those tables from a cursor per feed, turns each fact into one
row per destination in ``workplace_deliveries`` (its primary key is what makes
a notice go once, however many replicas read the feed), and sends the pending
rows. Nothing here decides who is told: watchers and owners are the region's
own, and each person chooses where their notices go.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from datetime import time as clock
from typing import Any
from zoneinfo import ZoneInfo

from pheasant_workplace import store

logger = logging.getLogger(__name__)

#: Seconds between passes.
INTERVAL_SECONDS = 30.0
#: Facts read from each feed per pass, and notices sent per pass.
BATCH = 100
SNIPPET_CHARS = 400
FEEDS = ("watch_changes", "watch_notices", "gap_events")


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


class _Cursor:
    """Where one feed stands: the last position read and the ids already read there.

    A timestamp ties (two rows written in one second share it), and a row can
    arrive later with a time already passed, so the feed is re-read from the
    position itself (``>=``) and the ids seen at that position are skipped.
    Delivery keys dedupe anything read twice. On first sight it starts at the
    end, so nothing written before delivery existed is sent.
    """

    def __init__(self, services: Any, feed: str, column: str, table: str) -> None:
        self.services, self.feed = services, feed
        self.fresh = False
        stored = store.cursor(services, feed)
        if stored is None:
            rows = services.state.rows(
                f"SELECT {column} AS at, id FROM {table} WHERE kb_id=? "  # noqa: S608
                f"AND {column}=(SELECT MAX({column}) FROM {table} WHERE kb_id=?)",
                (services.config.knowledge_base_id, services.config.knowledge_base_id),
            )
            self.position = str(rows[0]["at"]) if rows else ""
            self.seen = {str(row["id"]) for row in rows}
            self.fresh = True
            self._save()
            return
        try:
            position, seen = json.loads(stored)
        except (TypeError, ValueError):
            position, seen = stored, []
        self.position = str(position)
        self.seen = {str(item) for item in (seen if isinstance(seen, list) else [seen])}

    def unseen(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [row for row in rows if str(row["id"]) not in self.seen]

    def advance(self, position: Any, row_id: Any) -> None:
        position = str(position)
        if position != self.position:
            self.position, self.seen = position, set()
        self.seen.add(str(row_id))
        self._save()

    def _save(self) -> None:
        store.set_cursor(self.services, self.feed, json.dumps([self.position, sorted(self.seen)]))


def collect(services: Any, base_url: str = "") -> int:
    """Turn new facts into pending deliveries; the number of deliveries recorded."""

    recorded = 0
    kb = services.config.knowledge_base_id

    cursor = _Cursor(services, "watch_changes", "id", "watch_changes")
    if not cursor.fresh:
        rows = services.state.rows(
            "SELECT id, artifact_id, version, payload_json FROM watch_changes "
            "WHERE kb_id=? AND id>=? ORDER BY id LIMIT ?",
            (kb, cursor.position, BATCH + len(cursor.seen)),
        )
        for row in cursor.unseen(rows):
            watchers = [
                w["principal"]
                for w in services.state.rows(
                    "SELECT principal FROM artifact_watchers WHERE kb_id=? AND artifact_id=? "
                    "AND state='active'",
                    (kb, row["artifact_id"]),
                )
            ]
            payload = json.loads(row["payload_json"] or "{}")
            after = payload.get("after")
            after = after.get("answer") if isinstance(after, dict) else after
            text = (
                f"The answer to “{_title(services, row['artifact_id'])}” changed "
                f"(version {row['version']}).\n{_snippet(after)}"
                + _link(base_url, f"/watches?watch={row['artifact_id']}")
            )
            recorded += _record(services, f"wc:{row['id']}", watchers, "watch_change", text)
            cursor.advance(row["id"], row["id"])

    cursor = _Cursor(services, "watch_notices", "created_at", "watch_notices")
    if not cursor.fresh:
        rows = services.state.rows(
            "SELECT id, principal, artifact_id, question, title, reason, created_at "
            "FROM watch_notices WHERE kb_id=? AND created_at>=? ORDER BY created_at, id LIMIT ?",
            (kb, cursor.position, BATCH + len(cursor.seen)),
        )
        for row in cursor.unseen(rows):
            name = row["title"] or row["question"] or "a watched artifact"
            text = f"Watch notice for “{name}”: {str(row['reason']).replace('_', ' ')}." + _link(
                base_url, "/watches"
            )
            recorded += _record(
                services, f"wn:{row['id']}", [row["principal"]], "watch_notice", text
            )
            cursor.advance(row["created_at"], row["id"])

    cursor = _Cursor(services, "gap_events", "at", "knowledge_gap_events")
    if not cursor.fresh:
        rows = services.state.rows(
            "SELECT e.id, e.at, e.detail_json, g.question FROM knowledge_gap_events e "
            "LEFT JOIN knowledge_gaps g ON g.id=e.gap_id "
            "WHERE e.kb_id=? AND e.action='assign' AND e.at>=? ORDER BY e.at, e.id LIMIT ?",
            (kb, cursor.position, BATCH + len(cursor.seen)),
        )
        for row in cursor.unseen(rows):
            owner = (json.loads(row["detail_json"] or "{}") or {}).get("owner")
            if owner:
                text = (
                    "A knowledge gap was assigned to you: "
                    f"“{_snippet(row['question'])}”." + _link(base_url, "/gaps")
                )
                recorded += _record(services, f"ga:{row['id']}", [owner], "gap_assigned", text)
            cursor.advance(row["at"], row["id"])
    return recorded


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
    """Whether ``now`` falls in the destination's quiet hours (they may span midnight)."""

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


def deliver(services: Any, now: datetime | None = None) -> dict[str, int]:
    """Send pending notices once each; a failure is recorded on its row, not retried."""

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
            store.finish_sending(services, row["notice_key"], row["platform"], error=str(exc))
            failed += 1
        else:
            store.finish_sending(services, row["notice_key"], row["platform"])
            sent += 1
    return {"sent": sent, "failed": failed, "held": held}


def run_once(services: Any, base_url: str = "") -> dict[str, int]:
    recorded = collect(services, base_url)
    return {"recorded": recorded, **deliver(services)}


class DeliveryService:
    """The background loop, one per serving process (``Extension.background``)."""

    def __init__(self, services: Any, interval: float = INTERVAL_SECONDS) -> None:
        self.services = services
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> DeliveryService:
        self._thread = threading.Thread(target=self._loop, name="workplace-delivery", daemon=True)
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
