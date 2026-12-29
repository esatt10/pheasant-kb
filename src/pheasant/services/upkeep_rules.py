from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from typing import Any

from pheasant.services import ServiceContext
from pheasant.upkeep.registry import Task

logger = logging.getLogger(__name__)

HOUR = 3600.0


def _source_removal(context: ServiceContext, remove_source: Any) -> Any:
    from pheasant.services import knowledge_bases

    return lambda: knowledge_bases.beat(context, remove_source)


def tasks(
    context: ServiceContext,
    *,
    engine: Any,
    jobs: Any = None,
    remove_source: Any = None,
    log_upkeep: bool = True,
) -> list[Task]:
    from pheasant.artifacts.maintenance import run_memory_maintenance
    from pheasant.persistence import auth_tokens, reliance
    from pheasant.security.idp import run_idp_maintenance
    from pheasant.security.offboarding import run_account_check
    from pheasant.services import (
        a2a_sources,
        a2a_tasks,
        artifact_lifecycle,
        export_jobs,
        holding,
        job_history,
        pack_open,
        pack_publish,
        pack_updates,
        served_limits,
        watch_notices,
    )
    from pheasant.sync.request_ledger import prune as prune_requests

    config, state = context.config, context.state
    found = [
        Task(
            "retention",
            "Saved work's own time limits",
            lambda: artifact_lifecycle.run_retention(context),
        ),
        Task("job_history", "Finished jobs", lambda: job_history.retain(context)),
        Task("knowledge_bases", "Expired knowledge bases", _source_removal(context, remove_source)),
        Task("held_removals", "What people deleted", lambda: holding.finish(context)),
        Task("wiki_removed", "Deleted wiki pages", lambda: _wiki_pages(context), HOUR),
        Task("packs_opened", "Opened packs", lambda: pack_open.beat(context)),
        Task("packs_published", "Published packs", lambda: pack_publish.beat(context)),
        Task("packs_updates", "Pack updates", lambda: pack_updates.beat(context, jobs)),
        Task("agent_cards", "Other agents' cards", lambda: a2a_sources.beat(context)),
        Task("agent_tasks", "Agent tasks", lambda: a2a_tasks.beat(context)),
        Task("exports", "Expired exports", lambda: export_jobs.sweep(config)),
        Task("sign_in_tokens", "Ended sign-ins", lambda: auth_tokens.purge_expired(state), HOUR),
        Task("shared_answers", "Shared answer counts", lambda: served_limits.prune(state), HOUR),
        Task("notices", "Read notices", lambda: watch_notices.prune_notices(context), HOUR),
        Task("sync_requests", "Closed sync requests", lambda: prune_requests(state)),
        Task("timings", "Indexing times", lambda: _timings(state), HOUR),
        Task("spending", "Model calls a crash left open", lambda: _open_calls(state), HOUR),
        Task("sends", "Sends a crash left unclear", lambda: _unclear_sends(state), 60.0),
        Task("findings", "Findings whose pages changed", lambda: _findings(context), 60.0),
        Task("prepared", "Prepared work that is done or too late", lambda: _sweep(context), HOUR),
        Task("reliance", "What relies on each page", lambda: reliance.fill(state), HOUR),
        Task("agent_jobs", "Idle job spaces", lambda: _job_spaces(context), HOUR),
        Task("live_calls", "Live source calls", lambda: _live_calls(state), HOUR),
        Task("web_calls", "Web search calls", lambda: _web_calls(context), HOUR),
        Task("past_versions", "Past versions beyond their year", lambda: _versions(context), HOUR),
        Task("kept_answers", "Kept answers", lambda: _kept_answers(context)),
        Task(
            "memory",
            "Agent memory",
            lambda: run_memory_maintenance(engine),
            needs_sync_lock=True,
        ),
        Task("groups", "Groups", lambda: run_idp_maintenance(config, state)),
        Task("accounts", "Accounts", lambda: run_account_check(config, state)),
    ]
    if log_upkeep:
        found.append(Task("activity_log", "Activity log", lambda: _activity_log(config, state)))
    fluid = _fluid(state)
    if fluid is not None:
        found.append(Task("builder_evidence", "Knowledge Builder evidence", fluid))
    return found


def _fluid(state: Any) -> Any:
    from pheasant.services import fluid_evidence
    from pheasant.services.fluid_cut import pilot_enabled

    return (lambda: fluid_evidence.purge_expired(state)) if pilot_enabled() else None


def _timings(state: Any) -> None:
    from pheasant.persistence import document_timings

    document_timings.prune(state)


def _open_calls(state: Any) -> None:
    from pheasant.persistence import spend_book

    spend_book.write_off(state, older_than_seconds=HOUR)


def _findings(context: Any) -> None:
    from pheasant.services import findings

    findings.recheck(context, unused_days=context.config.agents.finding_unused_days)


def _wiki_pages(context: ServiceContext) -> int:
    from pheasant.services import wiki

    return wiki.purge(context, datetime.now(UTC).isoformat(timespec="seconds"))


def _job_spaces(context: Any) -> None:
    from pheasant.persistence import job_space

    job_space.close_idle(context.state, float(context.config.agents.space_idle_hours))


def _sweep(context: ServiceContext) -> None:
    from pheasant.services import prepared

    prepared.sweep(context)


def _unclear_sends(state: Any) -> None:
    from pheasant.persistence import run_store

    run_store.unclear_sends(state)


def _live_calls(state: Any) -> None:
    from pheasant.federation import audit

    audit.prune(state)
    from pheasant.persistence import document_uses

    document_uses.prune(state)


def _web_calls(context: ServiceContext) -> None:
    from pheasant.web import exa_ledger

    exa_ledger.prune(context.state, context.config.assistant.web.exa_log_days)


def _versions(context: ServiceContext) -> None:
    from pheasant.sync import history_pass

    history_pass.prune(context.state, context.config.storage.history)


def _kept_answers(context: ServiceContext) -> None:
    from pheasant.services import answer_resume, answer_reuse

    answer_resume.sweep(context.state)
    answer_reuse.sweep(context)


def _activity_log(config: Any, state: Any) -> None:
    from pheasant.sync.log_queue import (
        handle_batch,
        log_queue_from_config,
        publish_depth,
        run_log_maintenance,
    )
    from pheasant.sync.queue import drain

    queue = log_queue_from_config(config, state)
    if queue is not None:
        drain(queue, lambda task: handle_batch(state, task), max_tasks=200)
        publish_depth(queue)
    run_log_maintenance(state, config)


def resync_with(engine: Any, services: ServiceContext) -> Any:
    def resync(source: str, mode: str) -> None:
        from pheasant.sync.lanes import publish_sources
        from pheasant.sync.queue import queue_from_config

        queue = queue_from_config(services.config, services.state)
        if queue is not None:
            queue.close()
            publish_sources(engine, mode, names=[source])
        elif services.indexing is not None:
            services.indexing.start_sync(source, mode)

    return resync


def caretaker(
    app_state: Any, config: Any, *, sync_lock: Any = None, log_upkeep: bool = True
) -> Any:
    from pheasant.sync.locks import SourceLease
    from pheasant.upkeep.caretaker import LEASE, Caretaker

    services, engine = app_state.services, app_state.engine
    store = getattr(getattr(engine, "vectors", None), "store", None)
    return Caretaker(
        config,
        services.state,
        tasks=tasks(
            services,
            engine=engine,
            jobs=getattr(app_state, "jobs", None),
            remove_source=getattr(app_state, "remove_source", None),
            log_upkeep=log_upkeep,
        ),
        sync_lock=sync_lock or threading.Lock(),
        resync=resync_with(engine, services),
        vectors=store.source_chunk_ids if store is not None else None,
        lease=SourceLease(services.state, LEASE),
    )
