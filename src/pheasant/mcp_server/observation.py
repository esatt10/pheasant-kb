from __future__ import annotations

from typing import Any

from pheasant.telemetry.call_summary import joined_queries, summary

QUESTION_KEYS = ("query", "question", "request", "queries", "prompt")

QUESTION_ARGUMENT: dict[str, str] = {
    "ask_knowledge_base": "question",
    "research_knowledge_base": "question",
    "compose_artifact": "request",
    "create_visual": "request",
    "assess_evidence": "question",
    "get_brief": "task",
    "search_context": "query",
    "search_context_batch": "queries",
    "get_relevant_files": "query",
    "preview_retrieval": "query",
}

QUESTION_TOOLS = frozenset(
    {
        "ask_knowledge_base",
        "research_knowledge_base",
        "compose_artifact",
        "create_visual",
        "assess_evidence",
    }
)
SEARCH_TOOLS = frozenset(
    {"search_context", "search_context_batch", "get_relevant_files", "preview_retrieval"}
)
POLL_TOOLS = frozenset(
    {
        "get_job",
        "wait_for_job",
        "wait_for_sync",
        "wait_for_visible",
        "get_index_queue",
        "get_indexing_timings",
        "list_activity",
        "list_changes",
        "get_region_status",
        "get_ingest_status",
        "get_ingest_monitor",
        "get_sync_status",
        "get_evaluation_status",
        "get_retrieval_tuning_status",
    }
)
ADMIN_READ_TOOLS = frozenset(
    {
        "get_speed",
        "get_usage",
        "list_usage_sessions",
        "get_usage_session",
        "export_usage",
        "export_usage_traces",
        "list_access",
        "get_telemetry_status",
    }
)
_READ_PREFIXES = (
    "get_",
    "list_",
    "describe_",
    "read_",
    "browse_",
    "explain_",
    "view_",
    "export_",
)
_CONTEXT_ARGUMENTS = frozenset(
    {"knowledge_base", "principal", "principal_groups", "session", "client_id", "options"}
)


def kind_of(tool: str) -> str:
    if tool in QUESTION_TOOLS:
        return "question"
    if tool in SEARCH_TOOLS:
        return "search"
    if tool in POLL_TOOLS:
        return "poll"
    if tool in ADMIN_READ_TOOLS:
        return "admin_read"
    if tool.startswith(_READ_PREFIXES):
        return "read"
    return "action"


def question_of(tool: str, arguments: dict[str, Any]) -> tuple[str | None, int | None]:
    named = QUESTION_ARGUMENT.get(tool)
    for key in (named,) if named else QUESTION_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value:
            return value, None
        if isinstance(value, list) and value:
            text = joined_queries(value)
            return (text or None), len(value)
    return None, None


def describe(event: Any, tool: str, arguments: dict[str, Any]) -> None:
    kind = kind_of(tool)
    event.attributes["kind"] = kind
    question, count = question_of(tool, arguments)
    if question is not None:
        event.query_text = question
    if count is not None:
        event.attributes["query_count"] = count
    if kind == "action":
        detail = {key: value for key, value in arguments.items() if key not in _CONTEXT_ARGUMENTS}
        event.attributes["action"] = summary({}, detail)
        for key in ("job_id", "previous_job", "artifact_id"):
            value = arguments.get(key)
            if isinstance(value, str) and value:
                event.attributes["action"][key] = value[:120]
    elif kind == "poll":
        job = arguments.get("job_id")
        if isinstance(job, str) and job:
            event.attributes["job_id"] = job[:120]
