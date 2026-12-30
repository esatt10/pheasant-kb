from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant import wiki_writer
from pheasant.persistence import change_events, workspace_scope
from pheasant.persistence import wiki_tables as tables
from pheasant.persistence.spend_book import Bucket, micros
from pheasant.registry.kb_names import owner_of
from pheasant.security import workers
from pheasant.services import (
    ServiceContext,
    audit,
    draft_checks,
    kb_scope,
    wiki_pages,
    wiki_plan,
    wiki_settings,
)
from pheasant.services import wiki_store as store
from pheasant.services.artifact_scope import is_artifacts_source, source_of
from pheasant.services.wiki_identity import OWNER, WRITER, writing_for
from pheasant.services.wiki_plan import sources
from pheasant.telemetry import run_scope, spend

logger = logging.getLogger(__name__)

CONSUMER = "wiki"
LOOK_AGAIN = 60.0
FIRST_WAIT, LONGEST_WAIT = timedelta(minutes=15), timedelta(days=1)
KEPT_RUNS = 50
LEASE = "__wiki__"
TRIES = 3
ASIDE = "Other topics matter more here now."
OFF = "off"
CHANGED = ("written", "held", "rewritten", "retired", "returned", "set_aside")
SAID = {
    "budget": "Its limit is reached. The rest waits.",
    "unpriced": "The model has no stated price, so the wiki does not call it.",
    "unmetered": "Usage metering is off, so the wiki calls no model.",
    OFF: "The wiki was turned off.",
}


def register(feed: Any, context: ServiceContext) -> None:
    feed.register(CONSUMER, lambda changes: consume(context, changes))


def consume(context: ServiceContext, changes: list[Any]) -> int:
    configured = context.config.knowledge_base_id
    by_kb: dict[str, set[str]] = {}
    for change in changes:
        name = str(change.source_id or "")
        if (
            change.changed_content
            and name
            and not is_artifacts_source(name)
            and not name.startswith("__")
        ):
            by_kb.setdefault(owner_of(name, configured), set()).add(name)
    noted = 0
    for kb_id, names in sorted(by_kb.items()):
        try:
            with kb_scope.bound_owner(context.state, kb_id):
                if not _has_wiki(context, kb_id) or not wiki_settings.on(context):
                    continue
                tables.note_changes(context.state, kb_id, source_of(context), names)
                noted += 1
        except Exception:
            logger.warning("could not note what changed for the wiki of %s", kb_id, exc_info=True)
    return noted


def _has_wiki(context: ServiceContext, kb_id: str) -> bool:
    row = kb_scope.lifecycle_row(context.state, kb_id)
    if kb_id == context.config.knowledge_base_id:
        return True
    return row is not None and row.get("status") == "active" and not kb_scope.is_storage(row)


def month_bucket(context: ServiceContext, limit: float) -> Bucket:
    home = workspace_scope.settings_key(context.config.knowledge_base_id)
    row = kb_scope.lifecycle_row(context.state, context.knowledge_base()) or {}
    month = datetime.now(UTC).strftime("%Y-%m")
    return Bucket(
        f"wiki:month:{row.get('workspace_id') or home}:{month}",
        "the wiki's month",
        micros(limit),
    )


def first_bucket(kb_id: str, limit: float) -> Bucket:
    return Bucket(f"wiki:first:{kb_id}", "the wiki's first build", micros(limit))


def _scope(context: ServiceContext, kb_id: str, buckets: tuple[Bucket, ...]) -> Any:
    def verify(_state: Any) -> None:
        _still_on(context, kb_id)

    return run_scope.RunScope(job_id=f"wiki:{kb_id}", buckets=buckets, verify=verify)


def _still_on(context: ServiceContext, kb_id: str) -> None:
    with kb_scope.bound_owner(context.state, kb_id):
        if not wiki_settings.on(context):
            raise run_scope.WorkStopped(OFF, SAID[OFF])
        if tables.work(context.state, kb_id)["state"] == tables.PAUSED:
            raise run_scope.WorkStopped(tables.PAUSED, "The build is paused.")


def page_cost(context: ServiceContext) -> tuple[float | None, str]:
    from pheasant.assistant import claim_check

    llm = draft_checks.writer_model(context)
    model = claim_check.model_name(llm)
    if llm is None:
        return 0.0, model
    priced = spend.GUARD.price_of(model)
    if priced is None or priced[0] is None or priced[1] is None:
        return None, model
    cost = spend.micros(
        priced, wiki_writer.PAGE_INPUT + wiki_writer.PAGE_CHECK, wiki_writer.PAGE_OUTPUT * 2, 0
    )
    return (cost or 0) / 1_000_000, model


def run(context: ServiceContext, kb_id: str, jobs: Any = None) -> dict[str, Any]:
    with writing_for(context, kb_id):
        return _run(context, kb_id, jobs)


def _reconcile_switch(context: ServiceContext, kb_id: str, held: dict[str, Any]) -> bool:
    if not wiki_settings.on(context):
        if not held["hidden_at"] or held["state"] != tables.HIDDEN:
            hide(context, kb_id)
            store.take_down(context, [page["slug"] for page in _standing(context, kb_id)])
            tables.change(context.state, kb_id, source_of(context), state=tables.HIDDEN)
        return False
    if held["hidden_at"]:
        changed = {name: 1 for name in sources(context)}
        standing = _standing(context, kb_id)
        for page in standing:
            wiki_pages.compare(context, page, set(changed))
        tables.change(
            context.state,
            kb_id,
            source_of(context),
            hidden_at=None,
            changed=changed,
            state=tables.IDLE,
        )
        store.put_back(context, [page["slug"] for page in standing])
    return True


def _standing(context: ServiceContext, kb_id: str) -> list[dict[str, Any]]:
    return tables.pages(context.state, kb_id, tables.PUBLISHED, tables.HELD)


def hide(context: ServiceContext, kb_id: str) -> None:
    tables.change(context.state, kb_id, source_of(context), hidden_at=tables.now())


def hide_where_off(context: ServiceContext) -> int:
    hidden = 0
    with workspace_scope.pool(), workspace_scope.system():
        for row in _switched(context):
            if not row["hidden_at"]:
                with kb_scope.bound_owner(context.state, str(row["kb_id"])):
                    hide(context, str(row["kb_id"]))
                hidden += 1
    return hidden


def _run(context: ServiceContext, kb_id: str, jobs: Any) -> dict[str, Any]:
    state = context.state
    held = tables.work(state, kb_id)
    if not _reconcile_switch(context, kb_id, held):
        return {"state": OFF}
    held = tables.work(state, kb_id)
    if held["state"] == tables.PAUSED or not (held["changed"] or held["build"]):
        return {"state": held["state"]}
    settings = wiki_settings.current(context)
    source = source_of(context)
    told: dict[str, Any] = {"written": 0, "held": 0, "rewritten": 0, "skipped": 0, "retired": 0}
    told.update(failed=0, returned=0, set_aside=0)
    told["started_at"] = tables.now()
    tables.change(state, kb_id, source, state=tables.RUNNING, progress=told)
    job = None
    if jobs is not None:
        job = jobs.create("wiki", "Wiki: checking what changed", ["wiki"])
    stopped = ""

    def step(done: int, total: int, detail: str) -> None:
        told.update(done=done, total=total, now=detail)
        tables.change(state, kb_id, source, progress=told)
        if job is not None:
            jobs.progress(job.id, phase="writing", current=done, total=total, detail=detail)

    llm, put_off = draft_checks.writer_model(context), None
    month = month_bucket(context, settings.monthly_limit)
    try:
        with run_scope.bind(_scope(context, kb_id, (month,))) as bound:
            _recheck_all(context, kb_id, held, llm, told, step)
            bound.check()
    except run_scope.WorkStopped as exc:
        stopped = exc.reason
        put_off = _next_month() if stopped == "budget" else _later(held["tries"])
    if told["failed"]:
        put_off = put_off or _later(held["tries"])
    build = held["build"]
    if stopped not in (OFF, tables.PAUSED):
        limit: tuple[Bucket, ...]
        most = settings.new_pages_per_sync
        if build == tables.FIRST:
            limit = (first_bucket(kb_id, settings.first_build_limit),)
            most = settings.max_pages * TRIES
        elif build == tables.ASKED:
            asked = held["build_with"]
            key = f"wiki:asked:{kb_id}:{asked.get('id') or 'x'}"
            limit = (Bucket(key, "this build", micros(float(asked.get("limit") or 0))),)
            most = settings.max_pages * TRIES
        else:
            limit = (month,)
        try:
            with run_scope.bind(_scope(context, kb_id, limit)) as bound:
                _fill(context, kb_id, held, llm, told, step, most)
                bound.check()
        except run_scope.WorkStopped as exc:
            stopped = exc.reason
    told.pop("now", None)
    told["finished_at"] = tables.now()
    line = wiki_plan.ranked(context, settings.min_documents, held["plan"])
    if stopped not in (OFF, tables.PAUSED):
        extra = wiki_plan.outranked(line, settings.max_pages)
        told["set_aside"] = _set_aside(context, kb_id, extra)
    left = len(wiki_plan.missing(line, settings.max_pages))
    told.update(left=left, stopped=stopped, why=SAID.get(stopped, ""))
    recent = list(held["progress"].get("recent") or [])
    if held["changed"] and not stopped:
        asked_at = datetime.fromisoformat(str(held["updated_at"]))
        recent.append(max(0, round((datetime.now(UTC) - asked_at).total_seconds())))
    told["recent"] = recent[-KEPT_RUNS:]
    if stopped in (OFF, tables.PAUSED):
        tables.change(state, kb_id, source, progress=told)
    else:
        tables.done(
            state,
            kb_id,
            changed=held["changed"],
            build=build,
            progress=told,
            wait_until=put_off,
        )
    if any(told[name] for name in CHANGED):
        audit.record(
            state,
            "wiki.updated",
            "wiki",
            kb_id,
            knowledge_base=kb_id,
            details={"woken_by": sorted(held["changed"]) or build, **told},
        )
    if job is not None:
        jobs.finish(job.id, result={"knowledge_base": kb_id, **told})
    return told


def _later(tries: int) -> str:
    wait = min(FIRST_WAIT * (2 ** min(int(tries), 8)), LONGEST_WAIT)
    return (datetime.now(UTC) + wait).isoformat(timespec="seconds")


def _next_month() -> str:
    first = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (first + timedelta(days=32)).replace(day=1).isoformat(timespec="seconds")


def _recheck_all(
    context: ServiceContext,
    kb_id: str,
    held: dict[str, Any],
    llm: Any,
    told: dict[str, Any],
    step: Any,
) -> None:
    changed = set(held["changed"])
    pages = [
        page
        for page in tables.pages(
            context.state, kb_id, tables.PUBLISHED, tables.HELD, tables.RETIRED
        )
        if changed & {pair[0] for pair in page["sources"]}
    ]
    stopped: Any = None
    for place, page in enumerate(pages, 1):
        _still_on(context, kb_id)
        step(place - 1, len(pages), page["title"])
        if stopped is not None:
            wiki_pages.compare(context, page, changed)
            continue
        try:
            did = wiki_pages.recheck(context, page, changed, llm)
        except run_scope.WorkStopped as exc:
            if exc.reason == OFF:
                raise
            stopped = exc
            continue
        except Exception:
            logger.warning("the page %s of %s was not checked", page["slug"], kb_id, exc_info=True)
            did = "failed"
        if did in told:
            told[did] += 1
    if stopped is not None:
        raise stopped


def _fill(
    context: ServiceContext,
    kb_id: str,
    held: dict[str, Any],
    llm: Any,
    told: dict[str, Any],
    step: Any,
    most: int,
) -> None:
    if not (held["build"] or held["first_built_at"]):
        return
    settings, plan = wiki_settings.current(context), held["plan"]
    asked = set((held["build_with"] or {}).get("subjects") or [])
    line = wiki_plan.ranked(context, settings.min_documents, plan)
    room = wiki_plan.room(line, settings.max_pages)
    waiting = len(wiki_plan.missing(line, settings.max_pages))
    placed = tried = 0
    for place in line:
        if placed >= room or tried >= most:
            break
        subject = place.subject
        if place.standing or (asked and subject.slug not in asked):
            placed += 1
            continue
        _still_on(context, kb_id)
        if place.page is not None and place.set_aside:
            told[_return(context, place.page, llm)] += 1
            placed += 1
            continue
        step(tried, max(waiting, tried + 1), subject.title)
        tried += 1
        note = str((plan.get("notes") or {}).get(subject.slug) or "")
        try:
            did = wiki_pages.write(context, subject, llm, note)
        except run_scope.WorkStopped:
            raise
        except Exception:
            logger.warning("the page %s of %s was not written", subject.slug, kb_id, exc_info=True)
            did = "failed"
        told["written" if did == tables.PUBLISHED else did] += 1
        placed += did != tables.SKIPPED


def _return(context: ServiceContext, page: dict[str, Any], llm: Any) -> str:
    try:
        bring_back(context, page)
        now = tables.page(context.state, page["kb_id"], page["slug"]) or page
        wiki_pages.recheck(context, now, set(sources(context)), llm)
    except run_scope.WorkStopped:
        raise
    except Exception:
        logger.warning("the page %s did not come back", page["slug"], exc_info=True)
        return "failed"
    return "returned"


def bring_back(context: ServiceContext, page: dict[str, Any]) -> None:
    record = store.record_of(context, page["artifact_id"])
    kb_id, slug = context.knowledge_base(), page["slug"]
    if record is None:
        tables.set_state(context.state, kb_id, slug, tables.RETIRED)
        return
    tables.set_state(context.state, kb_id, slug, record["payload"]["wiki"]["state"])
    wiki_pages.compare(context, page, set(sources(context)))
    store.put_back(context, [slug])


def _set_aside(context: ServiceContext, kb_id: str, pages: list[dict[str, Any]]) -> int:
    for page in pages:
        tables.set_state(context.state, kb_id, page["slug"], tables.SET_ASIDE, ASIDE)
        audit.record(
            context.state, "wiki.set_aside", "wiki_page", page["slug"], knowledge_base=kb_id
        )
    store.take_down(context, [page["slug"] for page in pages])
    return len(pages)


class Worker:
    def __init__(self, context: ServiceContext, jobs: Any = None) -> None:
        self.context = context
        self.jobs = jobs
        self._lease: Any = None
        self._looked = 0.0

    def notice(self) -> int:
        context = self.context
        noted = 0
        for kb_id in tables.unseen(context.state, context.config.knowledge_base_id):
            with kb_scope.bound_owner(context.state, kb_id):
                if not _has_wiki(context, kb_id) or not wiki_settings.on(context):
                    continue
                if held := sources(context):
                    tables.note_changes(context.state, kb_id, source_of(context), set(held))
                    noted += 1
        return noted

    def tick(self) -> int:
        from pheasant.sync.locks import SourceLease

        state = self.context.state
        if not self._looked or time.monotonic() - self._looked >= LOOK_AGAIN:
            self._looked = time.monotonic()
            self.notice()
        waiting = [row["kb_id"] for row in tables.due(state)]
        waiting += [row["kb_id"] for row in _switched(self.context) if row["kb_id"] not in waiting]
        if not waiting:
            return 0
        self._lease = self._lease or SourceLease(state, LEASE)
        if not self._lease.try_acquire():
            return 0
        ran = 0
        try:
            for kb_id in waiting:
                if not _has_wiki(self.context, kb_id):
                    continue
                try:
                    with change_events.caused_by(
                        change_events.Cause(root=f"wiki:{kb_id}", agent=OWNER)
                    ):
                        run(self.context, kb_id, self.jobs)
                    ran += 1
                except Exception:
                    logger.warning("the wiki of %s was not finished", kb_id, exc_info=True)
                    tables.put_off(state, kb_id, _later(tables.work(state, kb_id)["tries"]))
        finally:
            self._lease.release()
            self._lease = None
        return ran

    def run(self, stop: threading.Event) -> None:
        with workspace_scope.pool(), workspace_scope.system(), workers.act_as(WRITER):
            while not stop.wait(self.context.config.wiki.interval_seconds):
                try:
                    self.tick()
                except Exception:
                    logger.warning("the wiki could not be looked at", exc_info=True)


def start(context: ServiceContext, jobs: Any, stop: threading.Event) -> threading.Thread:
    thread = threading.Thread(
        target=Worker(context, jobs).run, args=(stop,), name="pheasant-wiki", daemon=True
    )
    thread.start()
    return thread


def _switched(context: ServiceContext) -> list[dict[str, Any]]:
    found = []
    for row in context.state.rows("SELECT kb_id, hidden_at, state FROM wiki_work ORDER BY kb_id"):
        with kb_scope.bound_owner(context.state, str(row["kb_id"])):
            on = wiki_settings.on(context)
        settled = not row["hidden_at"] if on else row["state"] == tables.HIDDEN
        if not settled:
            found.append(dict(row))
    return found


def visible(context: ServiceContext, kb_id: str) -> bool:
    return wiki_settings.on(context) and not tables.work(context.state, kb_id)["hidden_at"]
