"""Traces behind the usage totals: per person, organization and model, by session.

``services/usage.py`` answers "how much" from ``usage_daily``, which holds
totals and never a question. An operator who sees a person, an organization
or a model there next asks "show me what happened", and the answer is the
interaction ledger (``interaction_events``), one row per call, keyed by the
same W3C trace id the call's OpenTelemetry spans carry
(``telemetry.interactions.observe`` adopts the SDK's ids). So the drill-down
reads the ledger and points at Log Analytics for the spans:

* :func:`sessions` -- the sessions a person, organization or model took part
  in over the selected window. A session is a conversation (the web UI's
  ``conversation_id``, MCP's ``session``); a call made outside one is its own
  session, keyed by its trace.
* :func:`session` -- one session's calls in order, each with the steps the
  answer took, its models and tokens, and a KQL query for its spans.
* :func:`export_lines` -- the same rows as JSON lines, for an export.

Each takes ``match``, a simple wildcard search over what a call said: its
question, its answer, its operation and its session. ``*`` is any run of
characters, ``?`` is one, everything else is literal, case is ignored, and
the pattern may match anywhere (``deploy*worker`` finds "how do I deploy a
worker"). A session list then holds the sessions with a matching call, counting
those calls, and a session holds only its matching calls.

**Nothing is materialized ahead of a question.** Each is one bounded query
over the ledger, run when the operator selects something; the window is the
depth of the drill-down. The ledger keeps ``hot_retention_days``, so a window
longer than that shows what remains, and the payload says so.

Admin only (``security.manage``), like the totals: these rows carry what
people asked.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest, ServiceError
from pheasant.services.usage_annotations import (  # noqa: F401 - re-exported
    MAX_STEP_DETAIL,
    MAX_STEPS,
    VisualTrace,
    annotate_answer,
    annotate_visual,
    visual_trace,
)

MAX_DAYS = 366
MAX_SESSIONS = 200
MAX_SESSION_CALLS = 500
MAX_EXPORT_ROWS = 50_000
#: Trace ids a KQL query names inline; past this it filters by time and model.
MAX_KQL_TRACES = 200
#: The App Insights tables a region's spans and logs land in (workspace-based).
SPAN_TABLES = ("AppRequests", "AppDependencies", "AppTraces", "AppExceptions")


class TracesNotKept(ServiceError):
    status = 404
    code = "TRACES_NOT_KEPT"

    def __init__(self) -> None:
        super().__init__(
            "This region keeps no interaction ledger, so there are no traces to drill into. "
            "Its operator turns it on with observability.interactions.enabled."
        )


class SessionNotFound(ServiceError):
    status = 404
    code = "SESSION_NOT_FOUND"

    def __init__(self, key: str, match: str | None = None) -> None:
        searched = f" matching {match!r}" if match else ""
        super().__init__(f"No calls{searched} for session {key} in the selected window")


# --------------------------------------------------------------------- reading


def _settings(context: ServiceContext) -> Any:
    require_permission("security.manage")
    settings = context.config.observability.interactions
    if not settings.enabled:
        raise TracesNotKept()
    return settings


def _window(days: Any) -> tuple[int, str]:
    try:
        days = int(days)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"days must be a whole number; got {days!r}") from exc
    if not 1 <= days <= MAX_DAYS:
        raise InvalidRequest(f"days must be between 1 and {MAX_DAYS}")
    since = datetime.now(UTC) - timedelta(days=days)
    return days, since.isoformat()


#: Which calls a drill-down reads. The ledger observes every request, and on a
#: live region about 98% of them were the UI's polling (``/jobs``, ``/queue``,
#: ``/overview``) and the tiers' own ``/internal`` traffic: measured on
#: production, 179 questions among 11,645 rows in a week.
#:
#: * ``questions`` -- what the usage totals count: a row the meter counted a
#:   question or a search on (``counted_as``), or, for a row written before
#:   that existed, one carrying a question -- never a poll or an admin read;
#: * ``actions`` -- writes: a source registered, a sync started, a setting
#:   changed, a job a tool handed its work to;
#: * ``jobs`` -- every row a job touched: the call that started it, its own
#:   row, the polls that waited on it;
#: * ``all`` -- every row, for chasing a fault.
CALLS = ("questions", "actions", "jobs", "all")

#: The longest search pattern a drill-down takes, and the longest exact value.
MAX_MATCH = 200
#: What a search reads: what the call said, and where it was made.
MATCHED_COLUMNS = ("query_text", "answer_text", "operation", "session_id")


def _attribute(state: Any, key: str) -> str:
    """One top-level key of ``attributes_json``."""

    return f"(NULLIF(attributes_json, '')::jsonb ->> '{key}')"


def _kind_column(state: Any) -> str:
    """What a row was: measured (``counted_as``), else declared (``kind``)."""

    return f"COALESCE({_attribute(state, 'counted_as')}, {_attribute(state, 'kind')}, '')"


def _questions(state: Any) -> str:
    kind = _kind_column(state)
    return (
        f"({kind} IN ('question', 'search') OR (COALESCE(query_text, '') <> '' "
        f"AND {kind} NOT IN ('poll', 'admin_read', 'action')))"
    )


def _calls(value: Any) -> str:
    value = str(value or "questions").strip().lower()
    if value not in CALLS:
        raise InvalidRequest("calls must be one of " + ", ".join(CALLS))
    return value


def _match(value: Any) -> str | None:
    """A search pattern, trimmed; ``None`` for no search."""

    value = str(value or "").strip()
    if not value.strip("*"):
        return None  # "" and "*" match everything: no search at all
    if len(value) > MAX_MATCH:
        raise InvalidRequest(f"match must be at most {MAX_MATCH} characters")
    return value


def _exact(name: str, value: Any) -> str | None:
    value = str(value or "").strip()
    if not value:
        return None
    if len(value) > MAX_MATCH:
        raise InvalidRequest(f"{name} must be at most {MAX_MATCH} characters")
    return value


def _like_pattern(match: str) -> str:
    """A wildcard pattern as a LIKE pattern that matches anywhere.

    ``*`` and ``?`` become ``%`` and ``_``; LIKE's own ``%`` and ``_`` and the
    escape character (a backslash) are literal, so "50%" finds "50%".
    """

    out = []
    for char in match.lower():
        if char == "*":
            out.append("%")
        elif char == "?":
            out.append("_")
        elif char in "%_\\":
            out.append("\\" + char)
        else:
            out.append(char)
    return "%" + "".join(out) + "%"


def _like(column: str) -> str:
    # LOWER on both sides: a search reads the same whatever the column's case.
    return f"LOWER(COALESCE({column}, '')) LIKE ? ESCAPE '\\'"


def _match_clause(match: str) -> tuple[str, list[Any]]:
    pattern = _like_pattern(match)
    branches = [_like(column) for column in MATCHED_COLUMNS]
    return "(" + " OR ".join(branches) + ")", [pattern] * len(MATCHED_COLUMNS)


@dataclass(frozen=True)
class Selection:
    """What a drill-down reads: the window's rows that pass every filter."""

    principal: str | None = None
    organization: str | None = None
    model: str | None = None
    calls: str = "questions"
    match: str | None = None
    #: The surface (``telemetry/surface.py``), exactly.
    modality: str | None = None
    #: A wildcard over the operation (an HTTP route template or a tool name).
    operation: str | None = None
    client: str | None = None
    token: str | None = None
    #: ``question | search | action | read | poll | admin_read | internal``.
    kind: str | None = None
    #: Every row of one job: the call that started it, its own, its polls.
    job: str | None = None

    def described(self) -> dict[str, Any]:
        """The filters in force: the original five always, the rest when set."""

        always = ("principal", "organization", "model", "calls", "match")
        return {
            key: value for key, value in asdict(self).items() if key in always or value is not None
        }


def selection(
    *,
    principal: str | None = None,
    organization: str | None = None,
    model: str | None = None,
    calls: str = "questions",
    match: str | None = None,
    modality: str | None = None,
    operation: str | None = None,
    client: str | None = None,
    token: str | None = None,
    kind: str | None = None,
    job: str | None = None,
) -> Selection:
    """A validated :class:`Selection`; a refusal names the filter it cannot read."""

    from pheasant.telemetry.row_settle import KINDS
    from pheasant.telemetry.surface import SURFACES

    modality = _exact("modality", modality)
    if modality is not None:
        modality = modality.lower()
        if modality not in SURFACES:
            raise InvalidRequest("modality must be one of " + ", ".join(SURFACES))
    kind = _exact("kind", kind)
    if kind is not None:
        kind = kind.lower()
        if kind not in KINDS:
            raise InvalidRequest("kind must be one of " + ", ".join(KINDS))
    return Selection(
        principal=principal or None,
        organization=organization,
        model=model or None,
        calls=_calls(calls),
        match=_match(match),
        modality=modality,
        operation=_match(operation),
        client=_exact("client", client),
        token=_exact("token", token),
        kind=kind,
        job=_exact("job", job),
    )


def _clauses(state: Any, chosen: Selection, kb_id: str) -> tuple[list[str], list[Any]]:
    """Every filter but the window and the session, as SQL."""

    clauses: list[str] = []
    params: list[Any] = []
    job_id = _attribute(state, "job_id")
    if chosen.calls == "questions":
        clauses.append(_questions(state))
    elif chosen.calls == "actions":
        clauses.append(f"{_kind_column(state)} = 'action'")
    elif chosen.calls == "jobs":
        clauses.append(f"{job_id} IS NOT NULL")
    if chosen.match:
        clause, values = _match_clause(chosen.match)
        clauses.append(clause)
        params += values
    if chosen.principal:
        clauses.append("principal = ?")
        params.append(chosen.principal)
    if chosen.organization is not None:
        # "" is the region's own indexing and shared credentials, as in usage.
        clauses.append(f"COALESCE({_attribute(state, 'tenant_id')}, '') = ?")
        params.append(chosen.organization)
    if chosen.model:
        clauses.append(
            f"({_attribute(state, 'chat_model')} = ? OR {_attribute(state, 'decision_model')} = ?)"
        )
        params += [chosen.model, chosen.model]
    if chosen.modality:
        clauses.append("modality = ?")
        params.append(chosen.modality)
    if chosen.operation:
        clauses.append(_like("operation"))
        params.append(_like_pattern(chosen.operation))
    if chosen.client:
        clauses.append("client_id = ?")
        params.append(chosen.client)
    if chosen.token:
        clauses.append(f"{_attribute(state, 'token_id')} = ?")
        params.append(chosen.token)
    if chosen.kind:
        clauses.append(f"{_kind_column(state)} = ?")
        params.append(chosen.kind)
    if chosen.job:
        # The job's own rows, and every row of a trace one of them is in: the
        # call that started it carries the id, and so does its save.
        clauses.append(
            f"({job_id} = ? OR trace_id IN (SELECT trace_id FROM interaction_events "
            f"WHERE kb_id = ? AND {job_id} = ?))"
        )
        params += [chosen.job, kb_id, chosen.job]
    return clauses, params


def _where(context: ServiceContext, since: str, chosen: Selection) -> tuple[str, list[Any]]:
    kb_id = context.config.pheasant.name
    clauses, params = _clauses(context.state, chosen, kb_id)
    return " AND ".join(["kb_id = ?", "started_at >= ?", *clauses]), [kb_id, since, *params]


def _retention(settings: Any, days: int) -> dict[str, Any]:
    kept = int(getattr(settings, "hot_retention_days", 0) or 0)
    return {
        "ledger_days": kept or None,
        "complete": not kept or days <= kept,
        "note": None
        if not kept or days <= kept
        else f"The ledger keeps {kept} days; older calls in this window have expired.",
    }


def _cursor(value: Any, name: str) -> str | None:
    value = str(value or "").strip()
    if not value:
        return None
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InvalidRequest(f"{name} must be a timestamp a previous page returned") from exc
    return value


def _session_key(row: dict[str, Any]) -> str:
    return str(row.get("session_id") or f"trace:{row['trace_id']}")


def sessions(
    context: ServiceContext,
    *,
    days: int = 7,
    before: str | None = None,
    **filters: Any,
) -> dict[str, Any]:
    """The sessions a person, organization or model took part in, newest first.

    ``calls`` is ``questions`` (the default: what the usage totals count),
    ``actions``, ``jobs`` or ``all``; ``match`` keeps the sessions with a call
    it finds, counting those calls; ``modality``, ``operation``, ``client``,
    ``token``, ``kind`` and ``job`` narrow further (:class:`Selection`).
    ``before`` is the previous page's ``next_cursor``.
    """

    settings = _settings(context)
    days, since = _window(days)
    chosen = selection(**filters)
    before = _cursor(before, "before")
    where, params = _where(context, since, chosen)
    key = "COALESCE(session_id, 'trace:' || trace_id)"
    having, having_params = ("HAVING MAX(started_at) < ? ", [before]) if before else ("", [])
    rows = context.state.rows(
        f"SELECT {key} AS session_key, MIN(started_at) AS first_at, MAX(started_at) AS last_at, "
        # A streamed answer is two rows of one trace (the request and its
        # answer): a call is a trace.
        "COUNT(DISTINCT trace_id) AS calls, "
        "SUM(CASE WHEN status <> 'ok' THEN 1 ELSE 0 END) AS errors, "
        "SUM(COALESCE(duration_ms, 0)) AS duration_ms, MIN(principal) AS principal, "
        # The surface of the calls that began the session's traces, not the
        # alphabetically first of every row (`internal` beat `ui`).
        "COALESCE(MIN(CASE WHEN parent_span_id IS NULL THEN modality END), MIN(modality)) "
        "AS modality, MIN(client_id) AS client "
        f"FROM interaction_events WHERE {where} GROUP BY {key} {having}"
        "ORDER BY MAX(started_at) DESC LIMIT ?",
        (*params, *having_params, MAX_SESSIONS + 1),
    )
    listed = [
        {
            "session": row["session_key"],
            "first_at": row["first_at"],
            "last_at": row["last_at"],
            "calls": int(row["calls"] or 0),
            "errors": int(row["errors"] or 0),
            "duration_ms": round(float(row["duration_ms"] or 0), 1),
            "principal": row["principal"],
            "modality": row["modality"],
            "client": row["client"],
        }
        for row in rows[:MAX_SESSIONS]
    ]
    truncated = len(rows) > MAX_SESSIONS
    # The spans behind this selection. Spans carry no principal (by design,
    # `interactions._annotate_span`), so a person's or an organization's are
    # named by their trace ids; past MAX_KQL_TRACES the query filters by time
    # (and model) and says so.
    traces = [
        row["trace_id"]
        for row in context.state.rows(
            f"SELECT trace_id FROM interaction_events WHERE {where} "
            "ORDER BY started_at DESC LIMIT ?",
            (*params, MAX_KQL_TRACES + 1),
        )
    ]
    named = traces if len(traces) <= MAX_KQL_TRACES else None
    model = chosen.model
    return {
        "window": {"days": days, "from": since},
        "filter": {**chosen.described(), **({"before": before} if before else {})},
        "sessions": listed,
        "truncated": truncated,
        # The next page: sessions whose last call is older than this one's.
        "next_cursor": listed[-1]["last_at"] if truncated and listed else None,
        "retention": _retention(settings, days),
        "kql": kql(days=days, trace_ids=named, model=None if named else model) if traces else None,
        "kql_note": None
        if named is not None or not traces
        else f"More than {MAX_KQL_TRACES} calls: the query filters by time"
        + (" and model" if model else "")
        + " rather than naming each trace.",
    }


#: What a call shows of its row's attributes, beside the columns.
_SHOWN_ATTRIBUTES = (
    "route",
    "method",
    "channel",
    "counted_as",
    "job_id",
    "action",
    "models",
    "usage",
    "cost",
    "error",
    "stream",
    "client_disconnected",
    "declared_modality",
    "internal_hops",
    "query_count",
    "auth_method",
    "user_agent_class",
    "resumed_answer_id",
)


def _call(row: Any, depth: int = 0) -> dict[str, Any]:
    row = dict(row)  # a driver's row may have no .get()
    try:
        attributes = json.loads(row.get("attributes_json") or "{}")
    except ValueError:
        attributes = {}
    call = {
        "trace_id": row["trace_id"],
        "span_id": row["span_id"],
        "parent_span_id": row.get("parent_span_id"),
        "depth": depth,
        "operation": row["operation"],
        "modality": row["modality"],
        "kind": attributes.get("counted_as") or attributes.get("kind"),
        "principal": row["principal"],
        "client": row.get("client_id"),
        "token_id": attributes.get("token_id"),
        "organization": attributes.get("tenant_id"),
        "started_at": row["started_at"],
        "duration_ms": row["duration_ms"],
        "status": row["status"],
        "question": row["query_text"],
        "answer": row["answer_text"],
        "result_count": row["result_count"],
        "answer_trace": attributes.get("answer"),
        "http_status": attributes.get("http_status"),
    }
    for key in _SHOWN_ATTRIBUTES:
        if attributes.get(key) not in (None, "", {}, []):
            call[key] = attributes[key]
    return call


_COLUMNS = (
    "id, trace_id, span_id, parent_span_id, modality, operation, principal, session_id, "
    "client_id, started_at, duration_ms, status, query_text, answer_text, result_count, "
    "top_score, attributes_json"
)


def _session_rows(
    context: ServiceContext,
    key: str | None,
    since: str,
    chosen: Selection,
    *,
    after: str | None = None,
    limit: int = MAX_SESSION_CALLS,
) -> list[dict[str, Any]]:
    where, params = _where(context, since, chosen)
    if key and key.startswith("trace:"):
        where += " AND trace_id = ? AND session_id IS NULL"
        params.append(key[len("trace:") :])
    elif key:
        where += " AND session_id = ?"
        params.append(key)
    if after:
        where += " AND started_at > ?"
        params.append(after)
    return [
        dict(row)
        for row in context.state.rows(
            f"SELECT {_COLUMNS} FROM interaction_events WHERE {where} "
            "ORDER BY started_at, parent_span_id IS NOT NULL LIMIT ?",
            (*params, limit),
        )
    ]


def _family(operation: Any) -> str:
    """``/assistant`` for ``/assistant/chat/stream`` and ``compose_artifact`` for
    ``compose_artifact:job``: rows written before routes were templates name
    the first path segment only."""

    name = str(operation or "").split(":", 1)[0]
    if name.startswith("/"):
        return "/" + name[1:].split("/", 1)[0]
    return name


def _shown(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The calls a session shows, parent first, each with its depth.

    A request whose only work is a child row of the same operation (a job's
    start call, a stream's request) and that asked nothing itself says
    nothing the child does not, so it is folded into the child. Never an MCP
    or CLI call (an agent's own call is what an operator looks for), never a
    call that started a job (the start is the thing to see), and never a
    failed child's parent.
    """

    by_span = {row["span_id"]: row for row in rows}
    children: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        parent = row.get("parent_span_id")
        if parent in by_span:
            children.setdefault(parent, []).append(row)

    def attrs(row: dict[str, Any]) -> dict[str, Any]:
        try:
            return json.loads(row.get("attributes_json") or "{}")
        except ValueError:
            return {}

    hidden: set[str] = set()
    for span, kids in children.items():
        row = by_span[span]
        if row.get("query_text") or row.get("modality") in ("mcp", "cli"):
            continue
        if attrs(row).get("job_id") or any(kid.get("status") != "ok" for kid in kids):
            continue
        if any(_family(kid["operation"]) == _family(row["operation"]) for kid in kids):
            hidden.add(span)

    def depth(row: dict[str, Any], seen: int = 0) -> int:
        parent = row.get("parent_span_id")
        if parent not in by_span or seen > 16:
            return 0
        above = by_span[parent]
        return depth(above, seen + 1) + (0 if parent in hidden else 1)

    ordered: list[dict[str, Any]] = []
    placed: set[str] = set()

    def place(row: dict[str, Any]) -> None:
        if row["span_id"] in placed:
            return
        placed.add(row["span_id"])
        if row["span_id"] not in hidden:
            ordered.append(_call(row, depth(row)))
        for kid in children.get(row["span_id"], []):
            place(kid)

    for row in rows:
        if row.get("parent_span_id") not in by_span:
            place(row)
    for row in rows:  # a cycle nothing roots: shown, not lost
        place(row)
    return ordered


def session(
    context: ServiceContext,
    key: str | None = None,
    *,
    days: int = 7,
    after: str | None = None,
    **filters: Any,
) -> dict[str, Any]:
    """One session's calls in order, each with its depth, steps and a KQL query.

    Filters as :func:`sessions`. With ``job`` and no session, every row of the
    job wherever it was made: the call that started it, the job's own row,
    the polls that waited on it and what it saved. ``after`` is the previous
    page's ``next_cursor``. Nothing found is ``SESSION_NOT_FOUND``.
    """

    settings = _settings(context)
    days, since = _window(days)
    chosen = selection(**filters)
    after = _cursor(after, "after")
    key = str(key or "").strip() or None
    if key is None and not chosen.job:
        raise InvalidRequest("session is required")
    if key is None and chosen.calls == "questions":
        # A job's rows are what was asked for, whatever they counted as.
        chosen = replace(chosen, calls="all")
    rows = _session_rows(context, key, since, chosen, after=after)
    if not rows:
        raise SessionNotFound(key or f"job:{chosen.job}", chosen.match)
    found = _shown(rows)
    trace_ids = list(dict.fromkeys(call["trace_id"] for call in found))
    truncated = len(rows) >= MAX_SESSION_CALLS
    return {
        "session": key or f"job:{chosen.job}",
        "window": {"days": days, "from": since},
        "filter": {**chosen.described(), **({"after": after} if after else {})},
        "first_at": found[0]["started_at"] if found else rows[0]["started_at"],
        "last_at": found[-1]["started_at"] if found else rows[-1]["started_at"],
        "calls": found,
        "truncated": truncated,
        "next_cursor": rows[-1]["started_at"] if truncated else None,
        "retention": _retention(settings, days),
        "kql": kql(
            trace_ids=trace_ids,
            start=rows[0]["started_at"],
            end=rows[-1]["started_at"],
        ),
    }


def export_lines(
    context: ServiceContext,
    *,
    days: int = 7,
    session_key: str | None = None,
    **filters: Any,
) -> Iterator[str]:
    """The selected ledger rows as JSON lines, oldest first, for a download."""

    _settings(context)
    days, since = _window(days)
    chosen = selection(**filters)
    rows = _session_rows(context, session_key or None, since, chosen, limit=MAX_EXPORT_ROWS)
    for row in rows:
        record = dict(row)
        try:
            record["attributes"] = json.loads(record.pop("attributes_json") or "{}")
        except ValueError:
            record["attributes"] = {}
        yield json.dumps(record, default=str, ensure_ascii=False) + "\n"


# ------------------------------------------------------------------------ KQL


def _kql_string(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _kql_time(value: str, delta: timedelta) -> str:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00")) + delta
    except ValueError:
        return f"datetime({value})"
    return f"datetime({moment.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')})"


def kql(
    *,
    days: int | None = None,
    trace_ids: list[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    model: str | None = None,
) -> str:
    """A Log Analytics query for the spans and logs behind a selection.

    Spans land in the workspace's App Insights tables with ``OperationId``
    equal to the trace id. The time filter comes first because it is what
    makes the query cheap; a session's is its own span plus a few minutes.
    """

    if start and end:
        when = (
            f"| where TimeGenerated between ({_kql_time(start, timedelta(minutes=-5))} .. "
            f"{_kql_time(end, timedelta(minutes=15))})"
        )
    else:
        when = f"| where TimeGenerated > ago({int(days or 7)}d)"
    lines = []
    ids = list(trace_ids or [])[:MAX_KQL_TRACES]
    if ids:
        lines.append(f"let traces = dynamic([{', '.join(_kql_string(i) for i in ids)}]);")
    lines.append(f"union isfuzzy=true {', '.join(SPAN_TABLES)}")
    lines.append(when)
    if ids:
        lines.append("| where OperationId in (traces)")
    if model:
        lines.append(
            f"| where tostring(Properties['pheasant.chat_model']) == {_kql_string(model)} "
            f"or tostring(Properties['pheasant.decision_model']) == {_kql_string(model)}"
        )
    lines.append(
        "| project TimeGenerated, OperationId, Type, Name, DurationMs, Success, ResultCode, "
        "Message, SeverityLevel, AppRoleName, Properties"
    )
    lines.append("| order by TimeGenerated asc")
    return "\n".join(lines)
