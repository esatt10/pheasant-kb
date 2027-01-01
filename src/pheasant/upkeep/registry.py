from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

PERSON = "person"
PROTECTED = "protected"
WORKING = "working"
DERIVED = "derived"
HELD = "held"
KINDS = (PERSON, PROTECTED, WORKING, DERIVED, HELD)


@dataclass(frozen=True)
class Kept:
    owner: str
    kind: str
    rule: str


@dataclass(frozen=True)
class Task:
    id: str
    label: str
    run: Callable[[], Any]
    every_seconds: float = 900.0
    needs_sync_lock: bool = False


@dataclass(frozen=True)
class AgedRows:
    id: str
    label: str
    reason: str
    table: str
    where: str
    params: Callable[[Any], tuple[Any, ...]]


@dataclass(frozen=True)
class ExtensionUpkeep:
    tables: Mapping[str, Kept] = field(default_factory=dict)
    folders: Mapping[str, Kept] = field(default_factory=dict)
    aged: tuple[AgedRows, ...] = ()
    rules: Callable[[], Iterable[Any]] | None = None
    tasks: Callable[[Any], Iterable[Task]] | None = None
    media_in_use: Callable[[Any], set[str]] | None = None


def _rows(kind: str, owner: str, rule: str, *names: str) -> dict[str, Kept]:
    return {name: Kept(owner, kind, rule) for name in names}


TABLES: dict[str, Kept] = {
    **_rows(
        PROTECTED,
        "security",
        "never removed by Upkeep, not even on a full disk",
        "audit_events",
        "source_audit_events",
        "usage_daily",
        "answer_feedback",
        "pilot_entity_audit",
    ),
    **_rows(
        PERSON,
        "documents",
        "leaves only when a person removes the document or its source",
        "sources",
        "artifacts",
        "chunks",
        "chunks_fts",
        "symbols",
        "memory_records",
        "live_kept_items",
        "rescued_pages",
        "archived_documents",
        "removed_sources",
        "source_owners",
        "document_stewardship",
        "document_contributions",
        "steward_suggestions",
        "private_scopes",
    ),
    **_rows(
        PERSON,
        "documents",
        "past versions stay for their configured year (storage.history)",
        "document_versions",
        "chunk_versions",
    ),
    **_rows(
        PERSON,
        "knowledge bases",
        "removed only by their owner, through the 48-hour removal",
        "knowledge_bases",
        "knowledge_base_lifecycle",
        "workspaces",
        "person_defaults",
        "composed_storage",
    ),
    **_rows(
        PERSON,
        "saved work",
        "drafts, saved answers and reports stay until a person removes them",
        "saved_artifacts",
        "wiki_pages",
        "wiki_work",
        "artifact_versions",
        "artifact_publications",
        "artifact_source_migrations",
        "artifact_watchers",
        "answer_verifications",
        "watch_changes",
        "knowledge_gaps",
        "knowledge_gap_asks",
        "knowledge_gap_events",
        "memory_candidates",
        "memory_compactions",
        "conflict_resolutions",
        "corrections",
        "feedback_withdrawals",
        "answer_web_pages",
        "snapshot_seals",
        "builder_canvases",
        "fluid_boards",
        "fluid_board_history_cursor",
        "fluid_board_operations",
        "fluid_board_proposals",
        "fluid_board_revisions",
        "fluid_cut_masks",
        "fluid_heads",
        "fluid_operations",
        "fluid_task_promotions",
        "fluid_tasks",
        "pilot_entity_assignments",
        "pilot_entity_operations",
        "pilot_entity_revisions",
    ),
    **_rows(
        PERSON,
        "access and settings",
        "changed only by an administrator",
        "access_grants",
        "connections",
        "oauth_clients",
        "region_settings",
        "idp_groups",
        "idp_sync_meta",
        "guard_decisions",
        "guard_findings",
        "guard_salt",
    ),
    **_rows(
        PERSON,
        "packs and sharing",
        "kept with the pack or grant they describe",
        "opened_packs",
        "pack_approvals",
        "pack_flags",
        "pack_handovers",
        "pack_held",
        "pack_keys",
        "pack_redactions",
        "pack_releases",
        "pack_series",
        "pack_signers",
        "pack_versions",
        "served_grants",
        "served_links",
        "served_warnings",
        "served_crossings",
        "served_tickets",
        "a2a_cards",
        "a2a_published",
    ),
    **_rows(
        DERIVED,
        "search and links",
        "rebuilt with the document they come from; compared every day",
        "artifact_terms",
        "graph_nodes",
        "graph_edges",
        "graph_nodes_fts",
        "graph_generations",
        "manifests",
        "source_checkpoints",
        "source_guides",
        "source_watermark",
        "sync_fingerprints",
        "evidence_dictionary",
        "evidence_postings",
        "evidence_stances",
    ),
    **_rows(WORKING, "sync", "14 days, after they are added to daily counts", "sync_events"),
    **_rows(WORKING, "sync", "one row per source per day", "sync_event_days"),
    **_rows(
        WORKING,
        "sync",
        "14 days, and how far each reader got",
        "change_events",
        "change_acks",
    ),
    **_rows(WORKING, "sync", "finished link repairs, 7 days", "reconcile_outbox"),
    **_rows(WORKING, "sync", "closed after 2 days, gone after 7", "sync_requests"),
    **_rows(WORKING, "sync", "one live row per source", "sync_runs", "source_leases"),
    **_rows(WORKING, "sync", "14 days", "document_timings"),
    **_rows(
        DERIVED,
        "sync",
        "as long as the page, picture or recording it was read from",
        "media_jobs",
        "media_parts",
        "page_videos",
        "page_videos_looked",
        "chunk_places",
    ),
    **_rows(
        PERSON,
        "sync",
        "as long as the recording or source",
        "media_marks",
        "media_sources",
        "media_links",
        "media_link_notes",
    ),
    **_rows(
        WORKING,
        "sync",
        "a fixed set of rows",
        "partition_epoch",
        "indexer_members",
        "change_cursors",
        "pheasant_schema_meta",
    ),
    **_rows(WORKING, "sync", "gone once done", "index_tasks", "log_tasks", "artifact_outbox"),
    **_rows(WORKING, "answers", "one hour", "answer_streams", "answer_checks"),
    **_rows(WORKING, "answers", "30 days", "stage_latency_daily"),
    **_rows(WORKING, "answers", "a minute after the answer that held it ends", "answer_slots"),
    **_rows(WORKING, "answers", "their configured age (assistant.reuse)", "answer_reuse"),
    **_rows(
        WORKING,
        "answers",
        "their stated expiry",
        "evidence_receipts_v2",
        "fluid_evidence_receipts",
        "fluid_evidence_versions",
        "table_pilot_receipts",
    ),
    **_rows(WORKING, "activity", "the job history's days", "durable_jobs", "watch_notices"),
    **_rows(WORKING, "activity", "observability.interactions", "interaction_events"),
    **_rows(WORKING, "activity", "their configured days", "live_calls", "exa_calls"),
    **_rows(WORKING, "activity", "one year; the daily totals stay", "document_uses"),
    **_rows(PERSON, "activity", "one row per document per day used", "document_use_daily"),
    **_rows(WORKING, "access", "30 days after they end", "auth_tokens"),
    **_rows(PERSON, "agents", "one row for each trigger, until it is removed", "run_triggers"),
    **_rows(PERSON, "agents", "until its owner deletes it", "schedules"),
    **_rows(
        PERSON,
        "agents",
        "one row for each set and version, 100 sets a person at most; a set put away can come back",
        "action_sets",
        "action_set_versions",
    ),
    **_rows(
        PERSON,
        "agents",
        "as long as the audit log; it says what an agent did, for whom and why",
        "agent_sessions",
        "agent_steps",
        "agent_session_opens",
        "agent_approvals",
        "agent_approval_items",
        "agent_lists",
        "agent_list_steps",
        "held_removals",
        "agent_addresses",
    ),
    **_rows(WORKING, "agents", "90 days, or until the person deletes it", "agent_words"),
    **_rows(WORKING, "agents", "90 days after it ends", "agent_runs"),
    **_rows(
        WORKING,
        "agents",
        "30 days after the work ends; an approved send stays 90 days",
        "run_jobs",
        "reliance",
        "agent_people",
        "prepared_items",
        "prepared_outcomes",
        "schedule_runs",
        "schedule_cursor",
        "speech_clips",
        "agent_jobs",
        "agent_job_parts",
        "run_keys",
        "run_digest",
        "run_sends",
    ),
    **_rows(
        WORKING,
        "spending",
        "a limit's total and its settled calls, 90 days; a crashed call is written off as spent",
        "spend_buckets",
        "spend_reservations",
    ),
    **_rows(
        WORKING,
        "receipts",
        "small rows that answer whether a write arrived",
        "ingest_receipts",
        "artifact_receipts",
    ),
    **_rows(
        WORKING,
        "agents",
        "the agent task days",
        "a2a_tasks",
        "a2a_events",
        "a2a_push",
        "a2a_messages",
        "a2a_replies",
    ),
    **_rows(WORKING, "packs and sharing", "minutes and days", "served_minutes", "served_releases"),
    **_rows(
        WORKING,
        "evaluation",
        "the job history's days for finished runs",
        "evaluation_cohorts",
        "evaluation_metrics",
        "evaluation_proofs",
        "evaluation_replays",
        "evaluation_requests",
        "evaluation_runs",
        "evaluation_snapshots",
        "tuning_bundles",
        "tuning_decisions",
        "tuning_experiments",
        "tuning_trials",
    ),
    **_rows(
        WORKING,
        "search",
        "one row per embedding index; the one replaced goes after keep_previous_hours",
        "embedding_spaces",
        "embedding_pointer",
    ),
    **_rows(
        HELD,
        "upkeep",
        "90 days after an item is restored or removed",
        "upkeep_items",
    ),
    **_rows(
        WORKING, "upkeep", "the latest of each", "upkeep_state", "upkeep_repairs", "upkeep_requests"
    ),
}

FOLDERS: dict[str, Kept] = {
    "state/graphs": Kept("links history", WORKING, "the newest and a few daily and weekly copies"),
    "state/vectors": Kept("search", DERIVED, "vectors leave with their passage"),
    "state/media": Kept("documents", HELD, "unused images and pages, held 14 days"),
    "state/sources": Kept("documents", HELD, "copies of removed repositories, held 14 days"),
    "state/external": Kept("documents", PERSON, "leaves with its source"),
    "state/uploads": Kept("documents", PERSON, "leaves with its document"),
    "state/records": Kept("agent memory", HELD, "archived notes, held 14 days"),
    "state/manifests": Kept("sync", DERIVED, "rebuilt by a sync"),
    "state/snapshots": Kept("links history", DERIVED, "rebuilt by a sync"),
    "state/locks": Kept("sync", WORKING, "gone with the sync that wrote them"),
    "state/logs": Kept("activity", WORKING, "observability.interactions"),
    "state/cache": Kept("search", DERIVED, "rebuilt when needed"),
    "state/jobs": Kept("activity", WORKING, "the job history's days"),
    "exports/interactions": Kept("activity", WORKING, "observability.interactions"),
    "exports/eval": Kept("evaluation", PERSON, "written over by the next export"),
    "exports/packs": Kept("packs and sharing", HELD, "files no pack record names, held 14 days"),
    "exports/source-exports": Kept("exports", WORKING, "24 hours"),
    "exports/parquet": Kept("exports", PERSON, "written over by the next export"),
    "exports/tuning": Kept("evaluation", WORKING, "leaves with its experiment"),
    "workspace/sources": Kept("documents", HELD, "copies of removed repositories, held 14 days"),
    "backups": Kept("backups", PROTECTED, "never removed by Upkeep"),
}

QUEUES: dict[str, Kept] = {
    "index": Kept("sync", WORKING, "gone once acknowledged"),
    "log": Kept("activity", WORKING, "gone once acknowledged"),
}


def extension_upkeep() -> dict[str, ExtensionUpkeep]:
    from pheasant.extensions import installed_extensions

    return {
        extension.id: extension.upkeep
        for extension in installed_extensions()
        if extension.upkeep is not None
    }


def tables() -> dict[str, Kept]:
    out = dict(TABLES)
    for declared in extension_upkeep().values():
        out.update(declared.tables)
    return out


def folders() -> dict[str, Kept]:
    out = dict(FOLDERS)
    for declared in extension_upkeep().values():
        out.update(declared.folders)
    return out


def may_delete(table: str) -> bool:
    kept = tables().get(table)
    return kept is not None and kept.kind in (WORKING, HELD)
