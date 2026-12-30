from __future__ import annotations

from collections.abc import Iterable, Mapping

from pheasant.assistant import manage_words as words

SECRET = "It holds a key or password, so the person types it themself."
DECIDES = "It is how a person answers the agent, so an agent never does it."
FILE = "It takes a file from the person's own device."
ASKS = "It is how a question is asked. The agent asks and looks things up the same way."
WIRE = "A program calls it, not a person."
OPERATOR = "Only the operator of the installation runs it, outside any one knowledge base."
OWN_LIMIT = "It is a limit on the agent itself, so an agent never changes it."
DRAWING = "It edits a drawing or a draft on screen, stroke by stroke. The agent acts on the whole."
MEASURE = "It is evidence for measurements, which only counts when a person or program gives it."

COVERED: dict[str, tuple[str, ...]] = {
    words.CREATE: ("POST /knowledge-bases", "create_knowledge_base"),
    words.RENAME: ("PATCH /knowledge-bases/{kb_id}",),
    words.SHOW_TO: ("PUT /knowledge-bases/{kb_id}/access",),
    words.JOIN: ("POST /knowledge-bases/{kb_id}/members",),
    words.LEAVE: ("DELETE /knowledge-bases/{kb_id}/members/{member}",),
    words.ARCHIVE: ("POST /knowledge-bases/{kb_id}/archive", "manage_knowledge_base"),
    words.RESTORE: (
        "POST /knowledge-bases/{kb_id}/restore",
        "POST /knowledge-bases/{kb_id}/cancel-removal",
    ),
    words.REMOVE: ("DELETE /knowledge-bases/{kb_id}",),
    words.ADD_SOURCE: (
        "POST /sources",
        "POST /sources/quick-add",
        "add_source",
        "register_source",
    ),
    words.REMOVE_SOURCE: ("DELETE /sources/{source_id}", "remove_source"),
    words.SYNC: (
        "POST /sync",
        "POST /sync/{source_id}",
        "POST /activity/sync-run",
        "sync_source",
        "sync_all",
        "start_sync_source",
        "run_previewed_sync",
    ),
    words.STOP: ("POST /sources/{source_name}/cancel", "cancel_sync"),
    words.SCHEDULE: (
        "PATCH /sync/pipelines/{source_name}",
        "configure_sync_pipeline",
        "configure_sync_defaults",
    ),
    words.REMOVE_DOCUMENT: ("POST /documents/archive", "archive_documents"),
    words.RESTORE_DOCUMENT: ("POST /documents/reinstate", "reinstate_documents"),
    words.DELETE_MANY: (
        "POST /artifacts/delete",
        "DELETE /artifacts/{artifact_id}",
        "delete_artifact",
        "delete_artifacts",
    ),
    "wiki.build": ("POST /kb/{kb}/wiki/compile", "manage_wiki"),
    "wiki.pause": ("POST /kb/{kb}/wiki/pause",),
    "wiki.edit": ("PATCH /kb/{kb}/wiki/{slug}",),
    "wiki.remove": ("POST /kb/{kb}/wiki/remove",),
    "wiki.restore": ("POST /kb/{kb}/wiki/restore",),
}

STAYS: dict[str, tuple[str, ...]] = {
    SECRET: (
        "POST /connections",
        "POST /connections/oauth/start",
        "POST /assistant/key",
        "DELETE /assistant/key",
        "POST /knowledge-bases/packs/keys/recovery",
        "POST /knowledge-bases/{kb_id}/grants",
        "POST /knowledge-bases/{kb_id}/grants/{grant_id}/confirm",
        "POST /knowledge-bases/grants/inspect",
        "POST /knowledge-bases/grants/accept",
        "connect_service",
        "start_service_sign_in",
    ),
    DECIDES: (
        "POST /agent/actions",
        "POST /approvals/{approval_id}",
        "POST /agent/lists/{list_id}",
        "POST /agent/sets/{set_id}/run",
        "POST /prepared/{item_id}",
        "POST /agents/questions/{question_id}",
        "POST /knowledge-bases/{kb_id}/remove-now",
        "POST /schedules",
        "create_schedule",
        "update_schedule",
        "POST /held/{hold_id}/restore",
        "POST /agent/steps/{step_id}/undo",
        "POST /feedback/undo",
    ),
    FILE: (
        "POST /sources/upload",
        "POST /knowledge-bases/packs/inspect",
        "POST /assistant/attachments",
        "POST /assistant/attachments/confirm",
        "POST /ingest/submit",
        "POST /ingest/acknowledge",
        "submit_documents",
        "acknowledge_ingest",
        "open_pack",
    ),
    ASKS: (
        "POST /agent/talk",
        "POST /agent/talk/stream",
        "POST /agent/runs",
        "POST /agent/runs/{run_id}/stop",
        "POST /agent/runs/{run_id}/resume",
        "POST /agent/sessions/{session_id}/open",
        "DELETE /agent/sessions/{session_id}/words",
        "PUT /agent/sessions/{session_id}/settings",
        "POST /assistant/assess",
        "POST /assistant/chat",
        "POST /assistant/chat/stream",
        "POST /assistant/visual",
        "POST /assistant/voice/session",
        "POST /corrections",
        "POST /corrections/draft",
        "POST /relevant-files",
        "POST /search",
        "POST /search/batch",
        "POST /schedules/try",
        "POST /media/links/check",
        "POST /media/play-links",
        "POST /media/search",
        "POST /speech",
        "POST /speech/script",
        "POST /speech/links",
        "POST /interactions/{interaction_id}/feedback",
        "POST /tables/describe",
        "POST /tables/query",
        "POST /tables/ask",
        "POST /compositions/search",
        "POST /compositions/ask",
        "POST /evidence/compare",
        "POST /composition-history/compare",
        "POST /pilot/tasks/{task_id}/history-compare",
        "POST /activity/sync-preview",
        "POST /sources/exa-websets/preview",
        "POST /sources/{source_id}/scan",
        "ask_composition",
        "ask_knowledge_base",
        "ask_pilot_task",
        "ask_table",
        "assess_evidence",
        "agent_session",
        "talk_to_agent",
        "ask_my_agent",
        "stop_my_agent",
        "read_aloud",
        "compose_artifact",
        "correct_answer",
        "create_visual",
        "explain_composition",
        "mark_unanswered",
        "preview_sync_run",
        "replay_composition_history",
        "research_knowledge_base",
        "summarize_builder_file",
    ),
    WIRE: (
        "POST /a2a/{agent}",
        "POST /a2a/{agent}/v1/message:send",
        "POST /a2a/{agent}/v1/message:stream",
        "POST /a2a/{agent}/v1/tasks/{task_id}:cancel",
        "POST /a2a/{agent}/v1/tasks/{task_id}:subscribe",
        "POST /a2a/{agent}/v1/tasks/{task_id}/pushNotificationConfigs",
        "DELETE /a2a/{agent}/v1/tasks/{task_id}/pushNotificationConfigs/{config_id}",
        "POST /webhooks/sources/{source_name}",
        "POST /telemetry/ui",
        "POST /briefs/hook",
        "POST /briefs",
        "POST /agent-jobs",
        "POST /agent-jobs/{job_id}/claim",
        "POST /agent-jobs/{job_id}/close",
        "open_job",
        "claim_work",
    ),
    OWN_LIMIT: (
        "POST /agent/pause",
        "PUT /agent/me",
        "PUT /agent/address",
        "PUT /agent/workspace",
        "pause_agent",
    ),
    OPERATOR: (
        "POST /workspaces",
        "POST /workspaces/placement",
        "PATCH /workspaces/{workspace_id}",
        "POST /fleet/knowledge-bases",
        "PATCH /fleet/requests/{request_id}",
        "workspaces",
        "resolve_capacity_request",
    ),
    DRAWING: (
        "POST /builder/canvas",
        "POST /builder/summary",
        "POST /builder/concepts",
        "POST /pilot/entity-plans",
        "POST /pilot/entity-plans/{operation_id}/apply",
        "POST /pilot/entity-operations/{operation_id}/undo",
        "POST /entities/plans",
        "POST /entities/plans/{operation_id}/apply",
        "POST /entities/operations/{operation_id}/undo",
        "POST /pilot/tasks",
        "POST /pilot/tasks/{task_id}/extend",
        "POST /pilot/tasks/{task_id}/end",
        "POST /pilot/tasks/{task_id}/search",
        "POST /pilot/tasks/{task_id}/ask",
        "POST /pilot/tasks/{task_id}/promotion-preview",
        "POST /pilot/tasks/{task_id}/promotion-apply",
        "POST /pilot/boards",
        "POST /pilot/boards/{board_id}/operations",
        "POST /pilot/boards/{board_id}/proposals",
        "POST /pilot/boards/{board_id}/proposals/{proposal_id}/accept",
        "POST /pilot/boards/{board_id}/proposals/{proposal_id}/dismiss",
        "POST /scope-operations/{operation_id}/undo",
        "POST /drafts/{draft_id}/sentences/{sentence_id}/fix",
        "POST /drafts/{draft_id}/versions",
        "POST /drafts/{draft_id}/undo",
        "apply_pilot_entity_change",
        "apply_pilot_task_promotion",
        "create_pilot_board",
        "create_pilot_task",
        "end_pilot_task",
        "extend_pilot_task",
        "fix_sentence",
        "knowledge_builder_canvas",
        "operate_pilot_board",
        "plan_composition",
        "plan_pilot_entity_change",
        "preview_pilot_task_promotion",
        "propose_canvas_changes",
        "undo_composition",
        "undo_pilot_entity_change",
    ),
    MEASURE: (
        "POST /evaluation/evidence",
        "POST /tuning/routing-policy/evaluate",
        "POST /readiness/check",
        "record_evidence",
        "run_readiness_check",
    ),
}


FINER = "The route lets everyone in and its operation asks for more, so the action asks first."
AT_SIGN_IN = {
    "POST /auth/logout": "Signing in and out happens in the browser, before any agent can act.",
    "POST /auth/keys": "A key is shown once, to the person it belongs to.",
    "DELETE /auth/keys/{key_id}": "A person ends their own keys, signed in.",
}

STRICTER = {
    "conflicts.decide": FINER,
    "health.tidy": FINER,
    "settings.clear_kept_answers": FINER,
    "packs.version": FINER,
    "delete_many": "It deletes documents and saved work in one go, so it needs the right to both.",
    "settings.change": "One right covers the list; each setting then asks for its own.",
    "sources.to_configuration": FINER,
    "wiki.build": FINER,
    "wiki.pause": FINER,
    "wiki.remove": FINER,
    "wiki.restore": FINER,
}


def stays() -> dict[str, str]:
    return {name: why for why, names in STAYS.items() for name in names}


def covered(actions: Mapping[str, Iterable[str]]) -> dict[str, list[str]]:
    held: dict[str, list[str]] = {}
    for name, covers in actions.items():
        for one in covers:
            held.setdefault(one, []).append(name)
    return held


def unaccounted(
    offered: Iterable[str], actions: Mapping[str, Iterable[str]], kept: Mapping[str, str]
) -> list[str]:
    done = covered(actions)
    return sorted(set(offered) - set(done) - set(kept))


def stale(
    offered: Iterable[str], actions: Mapping[str, Iterable[str]], kept: Mapping[str, str]
) -> list[str]:
    known = set(offered)
    return sorted((set(covered(actions)) | set(kept)) - known)
