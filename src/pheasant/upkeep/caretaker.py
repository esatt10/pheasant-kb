from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.persistence import upkeep_tables, workspace_scope
from pheasant.persistence.upkeep_tables import stamp
from pheasant.security import workers
from pheasant.upkeep import items, measure, pressure, preview, registry, repairs, rules

logger = logging.getLogger(__name__)

LEASE = "__upkeep__"
TICK_SECONDS = 5.0
WRITE_TEST_SECONDS = 30.0
COMPARE_HOURS = 24.0
ROUND = "round"
FIRST_LOOK = "preview"
TURNS = "turns"
PROBLEMS = "problems"
ACTIVE = "active"
REST = 4.0


class Caretaker:
    def __init__(
        self,
        config: Any,
        state: Any,
        *,
        tasks: Iterable[registry.Task] = (),
        sync_lock: Any = None,
        resync: Callable[[str, str], Any] | None = None,
        vectors: Callable[[str], set[str]] | None = None,
        lease: Any = None,
    ) -> None:
        self.config = config
        self.state = state
        self.tasks = list(tasks)
        self.sync_lock = sync_lock or threading.Lock()
        self.resync = resync or (lambda source, mode: None)
        self.vectors = vectors
        self.lease = lease
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._measured = self._rounded = self._write_tested = -1e9
        self._ran: dict[str, float] = {}
        self._level = pressure.OK
        self.longest_batch = 0.0

    @property
    def settings(self) -> Any:
        return self.config.upkeep

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=workers.running_as(workers.UPKEEP, self._run),
            name="pheasant-upkeep",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=10)
        if self.lease is not None and self.lease.held:
            try:
                self.lease.release()
            except Exception:  # noqa: BLE001 - an unreleased lease expires by itself
                logger.debug("Upkeep lease was not released", exc_info=True)

    def _run(self) -> None:
        from pheasant.telemetry.usage import channel

        with channel("indexing"), workspace_scope.pool(), workspace_scope.system():
            while not self._stop.wait(TICK_SECONDS):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the next tick tries again
                    logger.warning("Upkeep could not finish a pass", exc_info=True)

    def tick(self) -> None:
        if not self.watch_database():
            return
        if self.lease is not None and not self.lease.held and not self.lease.try_acquire():
            return
        now = time.monotonic()
        self.requests()
        if self.settings.enabled and now - self._measured >= float(self.settings.measure_seconds):
            self._measured = now
            self.look()
        if now - self._rounded >= float(self.settings.round_seconds):
            self._rounded = now
            self.round()

    def watch_database(self) -> bool:
        now = time.monotonic()
        try:
            self.state.rows("SELECT 1 AS ok", ())
            if now - self._write_tested >= WRITE_TEST_SECONDS:
                upkeep_tables.save(self.state, "write_test", {"at": stamp()})
                self._write_tested = now
        except Exception as exc:  # noqa: BLE001 - any failure is "not answering"
            if pressure.database_answered(False):
                logger.warning("The database is not answering; new syncs wait: %s", exc)
            return False
        if pressure.database_answered(True):
            items.receipt(
                self.state,
                "repaired",
                rule=repairs.DATABASE,
                count=1,
                size=0,
                reason="reads and writes have worked for 5 minutes",
                label=repairs.LABELS[repairs.DATABASE],
            )
        return True

    def env(self) -> rules.Env:
        return rules.Env(self.config, self.state, datetime.now(UTC))

    def look(self) -> dict[str, Any]:
        found = measure.measure(self.env())
        levels = [disk["level"] for disk in found["disks"]] or [pressure.OK]
        worst = max(levels, key=pressure.LEVELS.index)
        if pressure.LEVELS.index(worst) > pressure.LEVELS.index(self._level):
            self._rounded = -1e9
        self._level = worst
        return found

    def first_look_until(self, env: rules.Env) -> str | None:
        held = upkeep_tables.load(self.state, FIRST_LOOK)
        if not held:
            busy = bool(self.state.rows("SELECT 1 FROM artifacts LIMIT 1"))
            days = int(self.settings.preview_days) if busy else 0
            held = {"until": stamp(env.now + timedelta(days=days))}
            upkeep_tables.save(self.state, FIRST_LOOK, held)
        return str(held["until"]) if str(held["until"]) > stamp(env.now) else None

    def round(self) -> dict[str, Any]:
        began = time.monotonic()
        env = self.env()
        problems: list[dict[str, str]] = []
        report: dict[str, Any] = {"at": stamp(env.now), "cleared": [], "held": 0, "removed": 0}
        self._run_tasks(problems)
        if not self.settings.enabled:
            return report
        self._guard(problems, "recover", "Unfinished moves", lambda: items.recover(self.state))
        self._guard(
            problems,
            repairs.STUCK,
            repairs.LABELS[repairs.STUCK],
            lambda: self._mend(env),
        )
        until = self.first_look_until(env)
        for rule in rules.HOLDS:
            self._guard(problems, rule.id, rule.label, lambda rule=rule: rules.look(env, rule))
        if until is None:
            budget = began + float(self.settings.round_budget_seconds)
            for tidy in rules.tidies(self.extra_rules(problems)):
                self._guard(
                    problems,
                    tidy.id,
                    tidy.label,
                    lambda tidy=tidy: report["cleared"].append(self.clear(env, tidy, budget)),
                )
            self._guard(
                problems, "holds", "Held items", lambda: self.move_items(env, budget, report)
            )
        problems += [{"id": key, "label": key, "error": why} for key, why in env.skipped.items()]
        report["cleared"] = [entry for entry in report["cleared"] if entry["count"]]
        report["preview_until"] = until
        report["seconds"] = round(time.monotonic() - began, 3)
        report["longest_batch_ms"] = round(self.longest_batch * 1000, 1)
        upkeep_tables.save(self.state, ROUND, report)
        upkeep_tables.save(self.state, PROBLEMS, {"items": problems})
        upkeep_tables.save(self.state, ACTIVE, {"at": stamp(), "doing": None})
        return report

    def _guard(
        self, problems: list[dict[str, str]], key: str, label: str, work: Callable[[], Any]
    ) -> None:
        if self._stop.is_set():
            return
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - one failure never stops the others
            logger.warning("Upkeep: %s failed", label, exc_info=True)
            problems.append({"id": key, "label": label, "error": str(exc)[:300]})

    def _run_tasks(self, problems: list[dict[str, str]]) -> None:
        for task in self.all_tasks(problems):
            now = time.monotonic()
            if now - self._ran.get(task.id, -1e9) < task.every_seconds:
                continue
            if task.needs_sync_lock:
                if not self.sync_lock.acquire(blocking=False):
                    continue
                try:
                    self._guard(problems, task.id, task.label, task.run)
                finally:
                    self.sync_lock.release()
            else:
                self._guard(problems, task.id, task.label, task.run)
            self._ran[task.id] = now

    def all_tasks(self, problems: list[dict[str, str]]) -> list[registry.Task]:
        found = list(self.tasks)
        for name, declared in registry.extension_upkeep().items():
            if declared.tasks is None:
                continue
            try:
                found += list(declared.tasks(self))
            except Exception as exc:  # noqa: BLE001 - reported, and the others still run
                problems.append({"id": name, "label": name, "error": str(exc)[:300]})
        return found

    def extra_rules(self, problems: list[dict[str, str]] | None = None) -> list[rules.Tidy]:
        return preview.extension_rules(problems)

    def _mend(self, env: rules.Env) -> None:
        repairs.prove_requests(env)
        repairs.stuck_requests(env, self.resync)
        key = "compared"
        last = upkeep_tables.load(self.state, key).get("at")
        due = last is None or str(last) <= stamp(env.now - timedelta(hours=COMPARE_HOURS))
        if due and pressure.step(self.config) == 0:
            differing = repairs.compare_counts(env, self.resync, self.vectors)
            missing = repairs.missing_images(env, self.resync)
            upkeep_tables.save(
                self.state,
                key,
                {"at": stamp(env.now), "differing": sorted(differing), "missing_images": missing},
            )

    def clear(self, env: rules.Env, tidy: rules.Tidy, until: float) -> dict[str, Any]:
        batches = rules.Batches(float(self.settings.batch_ms))
        count = size = 0
        due, amount = tidy.count(env)
        if due:
            upkeep_tables.save(self.state, ACTIVE, {"at": stamp(), "doing": tidy.label})
        while due and not self._stop.is_set() and time.monotonic() < until:
            done, freed, spent = batches.run(lambda limit: tidy.step(env, limit))
            count, size = count + done, size + freed
            if not done:
                break
            self._stop.wait(min(2.0, spent * REST))
        self.longest_batch = max(self.longest_batch, batches.longest)
        if count:
            size = size or (amount if count >= due else amount * count // max(1, due))
            items.receipt(
                self.state,
                "cleared",
                rule=tidy.id,
                count=count,
                size=size,
                reason=tidy.reason,
                label=tidy.label,
            )
        return {"id": tidy.id, "label": tidy.label, "count": count, "bytes": size}

    def move_items(self, env: rules.Env, until: float, report: dict[str, Any]) -> None:
        waiting: dict[str, list[tuple[str, Any, dict[str, Any]]]] = {}
        for item in items.listed(self.state, (items.HELD,)):
            rule = next((r for r in rules.HOLDS if r.id == item["rule"]), None)
            if rule is not None:
                waiting.setdefault(str(item["kb_id"] or ""), []).append(("leave", rule, item))
            elif item["rule"] == items.DELETED and str(item["remove_after"]) <= stamp(env.now):
                report["removed"] += int(items.remove(self.state, item))
        for rule in rules.HOLDS:
            for item in rules.ripe(env, rule):
                waiting.setdefault(str(item["kb_id"] or ""), []).append(("hold", rule, item))
        order = sorted(waiting)
        last = str(upkeep_tables.load(self.state, TURNS).get("last") or "")
        order = [kb for kb in order if kb > last] + [kb for kb in order if kb <= last]
        for kb in order:
            if time.monotonic() >= until or self._stop.is_set():
                break
            turn = time.monotonic() + float(self.settings.turn_seconds)
            for action, rule, item in waiting[kb]:
                if time.monotonic() >= min(turn, until) or self._stop.is_set():
                    break
                self._move(env, action, rule, item, report)
            upkeep_tables.save(self.state, TURNS, {"last": kb})

    def _move(
        self, env: rules.Env, action: str, rule: rules.Hold, item: dict[str, Any], report: dict
    ) -> None:
        unused = rules.still_unused(env, rule, item)
        if action == "hold":
            if unused and items.hold(self.state, item, int(self.settings.hold_days), env.now):
                report["held"] += 1
            return
        if not unused:
            try:
                items.restore(self.state, item["id"], items.ACTOR)
            except items.NewerCopyInPlaceError:
                logger.debug("a newer copy is already in place of %s", item["label"])
            else:
                return
        if str(item["remove_after"]) <= stamp(env.now) and items.remove(self.state, item):
            report["removed"] += 1

    def requests(self) -> int:
        rows = self.state.rows(
            "SELECT * FROM upkeep_requests WHERE state='asked' ORDER BY requested_at LIMIT 20"
        )
        for row in rows:
            data = json.loads(row["data_json"])
            try:
                result = self.answer(str(row["action"]), data, str(row["actor"]))
                outcome = "done"
            except (items.NewerCopyInPlaceError, items.AlreadyRemovedError, KeyError) as exc:
                result, outcome = {"error": type(exc).__name__, "detail": str(exc)}, "refused"
            except Exception as exc:  # noqa: BLE001 - the asker reads what went wrong
                logger.warning("Upkeep could not do what was asked", exc_info=True)
                result, outcome = {"error": "failed", "detail": str(exc)[:300]}, "refused"
            self.state.execute(
                "UPDATE upkeep_requests SET state=?, result_json=?, finished_at=? WHERE id=?",
                (outcome, json.dumps(result, default=str), stamp(), row["id"]),
            )
        return len(rows)

    def answer(self, action: str, data: dict[str, Any], actor: str) -> dict[str, Any]:
        if action == "restore":
            item = items.restore(self.state, str(data["id"]), actor)
            self._after_restore(item)
            return {"id": item["id"], "state": item["state"]}
        if action == "remove":
            item = items.get(self.state, str(data["id"]))
            if item is None:
                raise KeyError(str(data["id"]))
            if item["state"] == items.HELD:
                items.remove(self.state, {**item, "actor": actor})
            return {"id": item["id"], "state": (items.get(self.state, item["id"]) or item)["state"]}
        if action == "apply":
            return self.apply(str(data["preview"]))
        if action == "resync":
            self.resync(str(data["source"]), str(data.get("mode") or "incremental"))
            return {"source": data["source"]}
        raise KeyError(action)

    def _after_restore(self, item: dict[str, Any]) -> None:
        if item["rule"] == "archived_notes" and str(item["path"]).endswith(".md.archived"):
            archived = Path(item["path"])
            note = archived.with_name(archived.name.removesuffix(".archived"))
            if archived.exists() and not note.exists():
                archived.rename(note)
                self.resync(self._records_source(), "incremental")

    def _records_source(self) -> str:
        from pheasant.artifacts.store import memory_source

        source = memory_source(self.config, self.state)
        return str(source.name) if source is not None else "artifact-records"

    def apply(self, preview_id: str) -> dict[str, Any]:
        env = rules.Env(self.config, self.state, preview.moment_of(preview_id))
        now_is = preview.build(env)
        if now_is["id"] != preview_id:
            return {"changed": True, "preview": now_is}
        until = time.monotonic() + 600.0
        report: dict[str, Any] = {"cleared": [], "held": 0, "removed": 0, "held_bytes": 0}
        for tidy in rules.tidies(self.extra_rules()):
            report["cleared"].append(self.clear(env, tidy, until))
        for rule in rules.HOLDS:
            for item in rules.ripe(env, rule):
                if rules.still_unused(env, rule, item) and items.hold(
                    self.state, item, int(self.settings.hold_days), datetime.now(UTC)
                ):
                    report["held"] += 1
                    report["held_bytes"] += int(item["bytes"])
        report["cleared"] = [entry for entry in report["cleared"] if entry["count"]]
        upkeep_tables.save(self.state, ACTIVE, {"at": stamp(), "doing": None})
        report["freed_bytes"] = sum(int(entry["bytes"]) for entry in report["cleared"])
        self._measured = -1e9
        return report
