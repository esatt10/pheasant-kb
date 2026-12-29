from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.config.agents import AgentsSettings
from pheasant.persistence import batches, change_events, workspace_scope
from pheasant.persistence.change_events import Cause
from pheasant.telemetry.run_scope import WorkStopped

SECTION = "agents"
LOCK_KEY = 7_401_956
OFF, COUNTING, RUNNING = "off", "counting", "running"
WAITING, CLAIMED, DONE, SET_ASIDE = "waiting", "running", "done", "set_aside"
STOPPED, COUNTED = "stopped", "counted"
ACTIVE, PAUSED = "active", "paused"
EXAMPLES = 5
NOT_SURE = "not_sure"
SENDING_SECONDS = 120.0
JOB_COLUMNS = (
    *("id", "kb_id", "trigger_id", "kind", "principal", "item_id", "item_version", "state"),
    *("changes", "not_before", "payload_json", "cause_json", "created_at"),
)
DIGEST_COLUMNS = (
    *("kb_id", "principal", "day", "trigger_id", "changes", "reasons_json"),
    *("examples_json", "updated_at"),
)


@dataclass(frozen=True)
class Offer:
    trigger_id: str
    kind: str
    principal: str
    item_id: str
    version: str
    title: str = ""
    cause: Cause | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    change: str = ""
    digest_reason: str = ""
    not_before: datetime | None = None
    joins: bool = True
    counts_hourly: bool = True

    @property
    def key(self) -> str:
        return "|".join((self.trigger_id, self.principal, self.item_id, self.version))


@dataclass(frozen=True)
class Claim:
    id: str
    kb_id: str
    trigger_id: str
    kind: str
    principal: str
    item_id: str
    item_version: str
    epoch: int
    owner: str
    attempts: int
    claimed_at: str
    payload: dict[str, Any]
    cause: Cause | None


def stamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="microseconds")


@contextmanager
def _whole(state: Any) -> Iterator[None]:
    with workspace_scope.pool(), state.backend.atomic():
        yield


def _lock(state: Any) -> None:
    state.conn.execute("SELECT pg_advisory_xact_lock(?)", (LOCK_KEY,))


def switch(state: Any, kb_id: str) -> dict[str, Any]:
    rows = state.rows(
        "SELECT data_json, updated_at, updated_by FROM region_settings WHERE kb_id=? AND section=?",
        (kb_id, SECTION),
    )
    saved = json.loads(rows[0]["data_json"] or "{}") if rows else {}
    saved = saved if isinstance(saved, dict) else {}
    saved.setdefault("mode", OFF)
    return saved


def add_trigger(state: Any, kb_id: str, trigger_id: str, kind: str, principal: str) -> None:
    now = stamp()
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO run_triggers(id, kb_id, kind, principal, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
            (trigger_id, kb_id, kind, principal, now, now),
        )


def person_trigger(principal: str) -> str:
    return f"person:{principal}"


def set_trigger(state: Any, trigger_id: str, to: str, reason: str | None = None) -> bool:
    with workspace_scope.pool():
        rows = state.execute_returning(
            "UPDATE run_triggers SET state=?, pause_reason=?, "
            "failures=CASE WHEN ?='active' THEN 0 ELSE failures END, updated_at=? "
            "WHERE id=? RETURNING id",
            (to, reason, to, stamp(), trigger_id),
        )
    return bool(rows)


def offer_all(
    state: Any,
    kb_id: str,
    rules: AgentsSettings,
    offers: Sequence[Offer],
    *,
    reader: str = "",
    events: Sequence[str] = (),
    full: Mapping[str, str] | None = None,
    now: datetime | None = None,
    outcomes: dict[str, str] | None = None,
) -> dict[str, int]:
    moment = now or datetime.now(UTC)
    with _whole(state):
        _lock(state)
        if events:
            done = {
                str(row["event_id"])
                for row in state.rows(
                    "SELECT event_id FROM change_acks WHERE consumer=? AND state<>'retry' "
                    "AND event_id = ANY(?::text[])",
                    (reader, list(events)),
                )
            }
            offers = [offer for offer in offers if offer.change not in done]
        batch = _Batch(state, kb_id, rules, offers, dict(full or {}), moment)
        tally: dict[str, int] = {}
        for offer in offers:
            outcome = batch.take(offer)
            tally[outcome] = tally.get(outcome, 0) + 1
            if outcomes is not None:
                outcomes[offer.key] = outcome
        batch.write()
        change_events.acknowledge_in(state, reader, events)
    return tally


class _Batch:
    def __init__(
        self,
        state: Any,
        kb_id: str,
        rules: AgentsSettings,
        offers: Sequence[Offer],
        full: dict[str, str],
        moment: datetime,
    ) -> None:
        self.state, self.kb_id, self.rules = state, kb_id, rules
        self.full, self.moment, self.at = full, moment, stamp(moment)
        self.mode = switch(state, kb_id)["mode"]
        self.jobs: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.made: dict[str, int] = {}
        self.keys: dict[str, str] = {}
        self.lines: dict[tuple[str, str], dict[str, Any]] = {}
        self.states: dict[str, str] = {}
        self.known: set[str] = set()
        self.hourly: dict[tuple[str, str], int] = {}
        if self.mode != OFF and offers:
            self._read(offers)

    def _read(self, offers: Sequence[Offer]) -> None:
        people = sorted({offer.principal for offer in offers})
        ids = sorted(
            {offer.trigger_id for offer in offers} | {person_trigger(who) for who in people}
        )
        self.states = {
            str(row["id"]): str(row["state"])
            for row in self.state.rows(
                "SELECT id, state FROM run_triggers WHERE id = ANY(?::text[])", (ids,)
            )
        }
        self.known = {
            str(row["job_key"])
            for row in self.state.rows(
                "SELECT job_key FROM run_keys WHERE job_key = ANY(?::text[])",
                (sorted({offer.key for offer in offers}),),
            )
        }
        for row in self.state.rows(
            "SELECT principal, kind, COUNT(*) AS n FROM run_jobs "
            "WHERE principal = ANY(?::text[]) AND created_at>? GROUP BY principal, kind",
            (people, stamp(self.moment - timedelta(hours=1))),
        ):
            self.hourly[(str(row["principal"]), str(row["kind"]))] = int(row["n"])
        for row in self.state.rows(
            "SELECT id, trigger_id, principal, item_id, changes FROM run_jobs "
            "WHERE state='waiting' AND attempts=0 AND item_id = ANY(?::text[]) FOR UPDATE",
            (sorted({offer.item_id for offer in offers}),),
        ):
            key = (str(row["trigger_id"]), str(row["principal"]), str(row["item_id"]))
            self.jobs[key] = {"id": str(row["id"]), "changes": int(row["changes"]), "new": False}

    def take(self, offer: Offer) -> str:
        cause, rules = offer.cause, self.rules
        if cause is not None and (cause.agent or cause.depth >= rules.max_cause_depth):
            return "own_change"
        if self.mode == OFF:
            return "off"
        if offer.key in self.known:
            return "duplicate"
        if offer.trigger_id not in self.states:
            return "unknown_trigger"
        person = self.states.get(person_trigger(offer.principal))
        reason = offer.digest_reason or self.full.get(offer.principal, "")
        if not reason and PAUSED in (self.states[offer.trigger_id], person):
            reason = "paused"
        slot = (offer.trigger_id, offer.principal, offer.item_id)
        held = self.jobs.get(slot) if offer.joins and not reason else None
        if held is not None:
            held.update(offer=offer, changes=held["changes"] + 1, touched=True)
            self._remember(offer, held["id"])
            return "joined"
        count = (offer.principal, offer.kind)
        if not reason and offer.change:
            if self.made.get(offer.change, 0) >= rules.max_jobs_per_change:
                reason = "change_limit"
        if not reason and offer.counts_hourly:
            if self.hourly.get(count, 0) >= rules.jobs_per_person_per_hour:
                reason = "hourly_limit"
        if reason:
            self._line(offer, reason)
            return "digest"
        job = {"id": f"job-{uuid.uuid4().hex}", "changes": 1, "new": True, "offer": offer}
        self.jobs[slot if offer.joins else (*slot[:2], offer.key)] = job
        self.hourly[count] = self.hourly.get(count, 0) + 1
        self.made[offer.change] = self.made.get(offer.change, 0) + 1
        self._remember(offer, job["id"])
        return "counted" if self.mode == COUNTING else "queued"

    def _remember(self, offer: Offer, job_id: str) -> None:
        self.known.add(offer.key)
        self.keys[offer.key] = job_id

    def _line(self, offer: Offer, reason: str) -> None:
        line = self.lines.setdefault(
            (offer.principal, offer.trigger_id), {"changes": 0, "reasons": {}, "examples": []}
        )
        line["changes"] += 1
        line["reasons"][reason] = line["reasons"].get(reason, 0) + 1
        example = {"item": offer.item_id, "title": offer.title}
        if len(line["examples"]) < EXAMPLES and example not in line["examples"]:
            line["examples"].append(example)

    def _job_row(self, job: dict[str, Any]) -> tuple[Any, ...]:
        offer: Offer = job["offer"]
        cause = offer.cause
        wait = self.rules.join_seconds if offer.joins else 0
        after = Cause(
            offer.change or offer.key if cause is None else cause.root,
            1 if cause is None else cause.depth + 1,
            person=offer.principal,
            job=job["id"],
            chain=(cause or Cause("")).after(offer.trigger_id),
        )
        return (
            job["id"],
            self.kb_id,
            offer.trigger_id,
            offer.kind,
            offer.principal,
            offer.item_id,
            offer.version,
            COUNTED if self.mode == COUNTING else WAITING,
            job["changes"],
            stamp(offer.not_before or self.moment + timedelta(seconds=wait)),
            _payload(offer),
            json.dumps(asdict(after)),
            self.at,
        )

    def write(self) -> None:
        conn = self.state.conn
        batches.bulk(
            conn,
            "run_jobs",
            JOB_COLUMNS,
            [self._job_row(job) for job in self.jobs.values() if job["new"]],
            types={"changes": "int"},
        )
        for job in self.jobs.values():
            if job["new"] or not job.get("touched"):
                continue
            conn.execute(
                "UPDATE run_jobs SET item_version=?, changes=?, payload_json=? WHERE id=?",
                (job["offer"].version, job["changes"], _payload(job["offer"]), job["id"]),
            )
        batches.bulk(
            conn,
            "run_keys",
            ("job_key", "job_id", "created_at"),
            [(key, job_id, self.at) for key, job_id in self.keys.items()],
        )
        self._write_lines()

    def _write_lines(self) -> None:
        day = self.moment.date().isoformat()
        kept = {
            (str(row["principal"]), str(row["trigger_id"])): row
            for row in self.state.rows(
                "SELECT principal, trigger_id, changes, reasons_json, examples_json "
                "FROM run_digest WHERE kb_id=? AND day=? AND principal = ANY(?::text[])",
                (self.kb_id, day, sorted({who for who, _trigger in self.lines})),
            )
        }
        rows = []
        for (who, trigger), line in self.lines.items():
            before = kept.get((who, trigger))
            changes, reasons, examples = line["changes"], line["reasons"], line["examples"]
            if before is not None:
                changes += int(before["changes"])
                for reason, count in json.loads(before["reasons_json"]).items():
                    reasons[reason] = reasons.get(reason, 0) + int(count)
                examples = (json.loads(before["examples_json"]) + examples)[:EXAMPLES]
            rows.append(
                (
                    self.kb_id,
                    who,
                    day,
                    trigger,
                    changes,
                    json.dumps(reasons, sort_keys=True),
                    json.dumps(examples),
                    self.at,
                )
            )
        batches.bulk(
            self.state.conn,
            "run_digest",
            DIGEST_COLUMNS,
            rows,
            types={"changes": "int"},
            conflict=(
                "ON CONFLICT(kb_id, principal, day, trigger_id) DO UPDATE SET "
                "changes=excluded.changes, reasons_json=excluded.reasons_json, "
                "examples_json=excluded.examples_json, updated_at=excluded.updated_at"
            ),
        )


def _payload(offer: Offer) -> str:
    return json.dumps({**offer.payload, "title": offer.title}, default=str)


Told = Callable[[str, str, str], None]


def claim(
    state: Any,
    kb_id: str,
    rules: AgentsSettings,
    owner: str,
    *,
    kinds: tuple[str, ...] = (),
    tell: Told | None = None,
    now: datetime | None = None,
) -> Claim | None:
    moment = now or datetime.now(UTC)
    with _whole(state):
        _lock(state)
        _take_back(state, rules, moment, tell)
        held = switch(state, kb_id)
        if held["mode"] != RUNNING or held.get("paused"):
            return None
        running = state.rows("SELECT COUNT(*) AS n FROM run_jobs WHERE state='running'")
        if int(running[0]["n"]) >= rules.max_running:
            return None
        clause = "AND j.kind = ANY(?::text[]) " if kinds else ""
        rows = state.rows(
            "SELECT j.* FROM run_jobs j JOIN run_triggers t ON t.id=j.trigger_id "
            "WHERE j.state='waiting' AND j.not_before<=? AND t.state='active' "
            "AND NOT EXISTS (SELECT 1 FROM run_triggers p WHERE p.id='person:'||j.principal "
            f"AND p.state='paused') {clause}ORDER BY j.not_before, j.id LIMIT 1 FOR UPDATE OF j",
            (stamp(moment), *([list(kinds)] if kinds else [])),
        )
        if not rows:
            return None
        row = rows[0]
        at = stamp(moment)
        state.conn.execute(
            "UPDATE run_jobs SET state='running', owner=?, epoch=epoch+1, attempts=attempts+1, "
            "claimed_at=?, heartbeat_at=? WHERE id=?",
            (owner, at, at, row["id"]),
        )
    cause = json.loads(row["cause_json"] or "{}")
    return Claim(
        id=str(row["id"]),
        kb_id=str(row["kb_id"]),
        trigger_id=str(row["trigger_id"]),
        kind=str(row["kind"]),
        principal=str(row["principal"]),
        item_id=str(row["item_id"]),
        item_version=str(row["item_version"]),
        epoch=int(row["epoch"]) + 1,
        owner=owner,
        attempts=int(row["attempts"]) + 1,
        claimed_at=at,
        payload=json.loads(row["payload_json"] or "{}"),
        cause=Cause(**cause) if cause else None,
    )


def _take_back(state: Any, rules: AgentsSettings, moment: datetime, tell: Told | None) -> None:
    before = stamp(moment - timedelta(seconds=rules.claim_seconds))
    for row in state.rows(
        "SELECT id, trigger_id, principal, attempts FROM run_jobs WHERE state='running' "
        "AND heartbeat_at<? FOR UPDATE",
        (before,),
    ):
        _failed(state, rules, dict(row), "its worker stopped", moment, tell)


def _failed(
    state: Any,
    rules: AgentsSettings,
    job: dict[str, Any],
    error: str,
    moment: datetime,
    tell: Told | None,
) -> str:
    attempts = int(job["attempts"])
    if attempts < rules.tries:
        due = moment + timedelta(seconds=float(rules.retry_seconds[attempts - 1]))
        state.conn.execute(
            "UPDATE run_jobs SET state='waiting', epoch=epoch+1, owner=NULL, not_before=?, "
            "error=? WHERE id=?",
            (stamp(due), error[:500], job["id"]),
        )
        return WAITING
    state.conn.execute(
        "UPDATE run_jobs SET state='set_aside', epoch=epoch+1, owner=NULL, error=?, "
        "finished_at=? WHERE id=?",
        (error[:500], stamp(moment), job["id"]),
    )
    rows = state.rows(
        "UPDATE run_triggers SET failures=failures+1, updated_at=? WHERE id=? RETURNING failures",
        (stamp(moment), job["trigger_id"]),
    )
    if rows and int(rows[0]["failures"]) >= rules.pause_after_failures:
        paused = state.rows(
            "UPDATE run_triggers SET state='paused', pause_reason='failures' "
            "WHERE id=? AND state='active' RETURNING id",
            (job["trigger_id"],),
        )
        if paused and tell is not None:
            tell(str(job["principal"]), str(job["trigger_id"]), "trigger_paused")
    return SET_ASIDE


def verify(state: Any, kb_id: str, held: Claim, rules: AgentsSettings) -> None:
    rows = state.rows(
        "SELECT j.state, j.epoch, t.state AS trigger_state, "
        "EXISTS (SELECT 1 FROM run_triggers p WHERE p.id='person:'||j.principal "
        "AND p.state='paused') AS person_paused "
        "FROM run_jobs j LEFT JOIN run_triggers t ON t.id=j.trigger_id "
        "WHERE j.id=? FOR SHARE OF j",
        (held.id,),
    )
    if not rows or rows[0]["state"] != CLAIMED or int(rows[0]["epoch"]) != held.epoch:
        raise WorkStopped("stale", "another worker holds this job now")
    row = rows[0]
    mode = switch(state, kb_id)
    if (
        mode["mode"] != RUNNING
        or mode.get("paused")
        or row["trigger_state"] != ACTIVE
        or row["person_paused"]
    ):
        raise WorkStopped("paused", "paused; nothing more is called, saved or sent")
    if datetime.now(UTC) - datetime.fromisoformat(held.claimed_at) > timedelta(
        seconds=rules.job_seconds
    ):
        raise WorkStopped("too_long", f"stopped after {rules.job_seconds:g} seconds")


def beat(writer: Any, held: Claim) -> bool:
    rows = writer.execute(
        "UPDATE run_jobs SET heartbeat_at=? WHERE id=? AND epoch=? AND state='running' "
        "RETURNING id",
        (stamp(), held.id, held.epoch),
    )
    return bool(rows)


def complete(
    state: Any,
    kb_id: str,
    held: Claim,
    rules: AgentsSettings,
    save: Callable[[], dict[str, Any] | None],
) -> dict[str, Any]:
    with _whole(state):
        state.rows("SELECT id FROM run_jobs WHERE id=? FOR UPDATE", (held.id,))
        verify(state, kb_id, held, rules)
        result = save() or {}
        state.conn.execute(
            "UPDATE run_jobs SET state='done', result_json=?, error=NULL, finished_at=? WHERE id=?",
            (json.dumps(result, default=str), stamp(), held.id),
        )
        state.conn.execute(
            "UPDATE run_triggers SET failures=0, updated_at=? WHERE id=? AND failures>0",
            (stamp(), held.trigger_id),
        )
    return result


def fail(
    state: Any,
    held: Claim,
    rules: AgentsSettings,
    error: str,
    *,
    tell: Told | None = None,
    now: datetime | None = None,
) -> str:
    with _whole(state):
        rows = state.rows(
            "SELECT id, trigger_id, principal, attempts, epoch, state FROM run_jobs "
            "WHERE id=? FOR UPDATE",
            (held.id,),
        )
        if not rows or rows[0]["state"] != CLAIMED or int(rows[0]["epoch"]) != held.epoch:
            return "stale"
        return _failed(state, rules, dict(rows[0]), error, now or datetime.now(UTC), tell)


def stop(state: Any, held: Claim, reason: str, *, again: bool = False) -> bool:
    to = WAITING if again else STOPPED
    with _whole(state):
        rows = state.rows(
            "UPDATE run_jobs SET state=?, error=?, epoch=epoch+1, owner=NULL, "
            "attempts=CASE WHEN ? THEN attempts-1 ELSE attempts END, finished_at=? "
            "WHERE id=? AND epoch=? AND state='running' RETURNING id",
            (to, reason[:500], again, None if again else stamp(), held.id, held.epoch),
        )
    return bool(rows)


def digest_of(request: dict[str, Any]) -> str:
    text = json.dumps(request, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def approve(
    state: Any,
    kb_id: str,
    item_id: str,
    seen_version: str,
    request: dict[str, Any],
    approved_by: str,
    current_version: Callable[[], str | None],
) -> tuple[dict[str, Any], bool]:
    now = stamp()
    with _whole(state):
        current = current_version()
        if current is None or current != seen_version:
            raise ItemChanged(item_id)
        made = state.rows(
            "INSERT INTO run_sends(id, kb_id, item_id, item_version, request_json, "
            "request_digest, approved_by, approved_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(item_id, item_version) DO NOTHING RETURNING *",
            (
                f"send-{uuid.uuid4().hex}",
                kb_id,
                item_id,
                seen_version,
                json.dumps(request, sort_keys=True, default=str),
                digest_of(request),
                approved_by,
                now,
                now,
            ),
        )
        if made:
            return dict(made[0]), True
        rows = state.rows(
            "SELECT * FROM run_sends WHERE item_id=? AND item_version=?", (item_id, seen_version)
        )
    return dict(rows[0]), False


class ItemChanged(RuntimeError):
    def __init__(self, item_id: str) -> None:
        self.item_id = item_id
        super().__init__("this changed after you opened it; read it again before you approve it")


def finish_send(state: Any, send_id: str, outcome: str, error: str = "") -> bool:
    with workspace_scope.pool():
        rows = state.execute_returning(
            "UPDATE run_sends SET state=?, error=?, updated_at=? WHERE id=? AND state='sending' "
            "RETURNING id",
            (outcome, error[:500] or None, stamp(), send_id),
        )
    return bool(rows)


def unclear_sends(state: Any, older_than_seconds: float = SENDING_SECONDS) -> int:
    before = stamp(datetime.now(UTC) - timedelta(seconds=older_than_seconds))
    with workspace_scope.pool():
        rows = state.execute_returning(
            "UPDATE run_sends SET state=?, error='pheasant stopped while sending this, so it may "
            "have arrived; it is not sent again', updated_at=? "
            "WHERE state='sending' AND updated_at<? RETURNING id",
            (NOT_SURE, stamp(), before),
        )
    return len(rows)
