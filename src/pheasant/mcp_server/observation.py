"""What an MCP tool call was, for the interaction ledger.

The tool wrapper (``server._observed``) recorded a question only when the
argument was literally named ``query``. ``compose_artifact(request=...)``,
``ask_knowledge_base(question=...)`` and ``search_context_batch(queries=[...])``
therefore had rows with no question, which hid them from the drill-down's
default view and from a search over what was asked, while the usage totals
counted every one of them.

This module names, per tool, what it asks and what kind of call it is, in the
vocabulary the HTTP route table uses (``api/observation_map.py``):
``question``, ``search``, ``action``, ``read``, ``poll`` and ``admin_read``.
As over HTTP, ``question`` and ``search`` are then *measured*: a row counts
as one only when the meter counted an answer or a search inside its call
(``telemetry/row_settle.py``).
"""

from __future__ import annotations

from typing import Any

from pheasant.telemetry.call_summary import joined_queries, summary

#: Where a tool's question is, in order, when its own entry names none.
QUESTION_KEYS = ("query", "question", "request", "queries", "prompt")

#: The argument each question-bearing tool asks with.
QUESTION_ARGUMENT: dict[str, str] = {
    "ask_knowledge_base": "question",
    "research_knowledge_base": "question",
    "compose_artifact": "request",
    "create_visual": "request",
    "assess_evidence": "question",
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
#: What an agent calls repeatedly while it waits for something.
POLL_TOOLS = frozenset(
    {
        "get_job",
        "wait_for_job",
        "wait_for_sync",
        "wait_for_visible",
        "get_index_queue",
        "get_indexing_timings",
        "list_activity",
        "get_region_status",
        "get_ingest_status",
        "get_ingest_monitor",
        "get_sync_status",
        "get_evaluation_status",
        "get_retrieval_tuning_status",
        "harness_run_status",
        "harness_run_events",
    }
)
#: Reading the ledger, the totals and who may use the region: an audit trail.
ADMIN_READ_TOOLS = frozenset(
    {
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
    "harness_list_",
    "harness_get_",
    "harness_read",
    "harness_grep",
    "harness_enumerate",
    "harness_discover",
    "harness_contract",
    "harness_telemetry",
    "harness_browse_",
    "harness_usable_",
    "harness_connection_calls",
    "harness_connection_policy_history",
    "harness_attachment_documents",
)
#: Arguments that are about who is calling or where, not what was done.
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
    """``(question text, how many queries)`` for a tool call; ``(None, None)`` if none."""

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
    """Put a tool call's kind, question or action summary on its row."""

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
