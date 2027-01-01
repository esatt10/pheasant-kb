from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.assistant import after_answer
from pheasant.assistant import conflicts as judge
from pheasant.security.authorization import require_permission, scoped_principal
from pheasant.services import ServiceContext
from pheasant.services.answer_errors import UnknownConflict
from pheasant.services.errors import InvalidRequest

logger = logging.getLogger(__name__)

ACTIONS = ("prefer", "archive", "dismiss")
STATUSES = ("open", "resolved", "all")
_STOP = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the this to "
    "was were will with which who what when where how than then not no but".split()
)


def enabled(config: Any, request: Any) -> bool:
    options = getattr(request, "options", None) or {}
    asked = options.get("conflicts") if isinstance(options, dict) else None
    if isinstance(asked, bool):
        return asked
    if isinstance(asked, str) and asked in {"on", "off"}:
        return asked == "on"
    return config.assistant.conflicts.mode == "on"


def _model(config: Any, credential: Any, env: dict[str, str] | None) -> Any:
    from pheasant.assistant.answering import resolve_llm

    try:
        return resolve_llm(config, credential, env)
    except Exception:
        logger.debug("no model for the conflict check", exc_info=True)
        return None


def check(
    context: ServiceContext,
    request: Any,
    payload: dict[str, Any],
    config: Any,
    env: dict[str, str] | None,
    credential: Any,
    routed: bool,
    on_step: Any = None,
) -> None:
    if not enabled(config, request) or not payload.get("citations"):
        return
    if (payload.get("route") or {}).get("intent") == "inventory":
        return
    after = after_answer.waiting() if config.assistant.conflicts.when == "after" else None
    given = (context, request, payload, config, env, credential, routed)
    block = _judge(*given, on_step, defer=after is not None)
    if after is not None and block is not None and block.get("pending"):
        shown = {
            "question": payload.get("question"),
            "search_question": payload.get("search_question"),
            "answer": "",
            "citations": [dict(c) for c in payload.get("citations") or [] if isinstance(c, dict)],
        }
        after.add(
            "conflicts",
            lambda: _late(context, request, shown, config, env, credential, routed),
        )


def _late(
    context: ServiceContext,
    request: Any,
    shown: dict[str, Any],
    config: Any,
    env: dict[str, str] | None,
    credential: Any,
    routed: bool,
) -> dict[str, Any]:
    shown["answer"] = "."
    block = _judge(context, request, shown, config, env, credential, routed, None)
    if block is None:
        raise RuntimeError("the conflict check failed")
    note = str(shown["answer"])[1:].strip()
    return {
        "conflicts": block,
        "steps": shown.get("steps") or [],
        **({"note": note} if note else {}),
    }


def recheck(context: ServiceContext, request: Any, payload: dict[str, Any], config: Any) -> None:
    if not (payload.get("conflicts") or {}).get("pending"):
        return
    payload["conflicts"] = judge.check(
        payload,
        state=context.state,
        kb_id=_owner_kb(context, request),
        settings=config.assistant.conflicts,
        llm=None,
    )


def _owner_kb(context: ServiceContext, request: Any) -> str:
    from pheasant.services import fluid_cut

    return fluid_cut.owner_of_settings(context, getattr(request, "knowledge_base", None))


def _judge(
    context: ServiceContext,
    request: Any,
    payload: dict[str, Any],
    config: Any,
    env: dict[str, str] | None,
    credential: Any,
    routed: bool,
    on_step: Any,
    defer: bool = False,
) -> dict[str, Any] | None:
    from pheasant.assistant.providers import collect_token_usage

    started = time.monotonic()
    llm = None if defer else _model(config, None if routed else credential, env)
    with collect_token_usage() as usage:
        try:
            block = judge.check(
                payload,
                state=context.state,
                kb_id=_owner_kb(context, request),
                settings=config.assistant.conflicts,
                llm=llm,
                defer=defer,
            )
        except Exception:
            logger.warning("conflict check failed", exc_info=True)
            return None
    payload["conflicts"] = block
    shown = len(block["pairs"])
    detail = (
        f"{block['checked']} pairs checked, {block['reused']} already judged; "
        + (f"{shown} disagree" if shown else "no disagreement found")
        + (f"; {block['pending']} checked after the answer" if block.get("pending") else "")
        + (f" ({block['skipped']})" if block.get("skipped") else "")
    )
    _step(payload, on_step, detail, started, usage, llm)
    return block


def _step(payload: dict, on_step: Any, detail: str, started: float, usage: Any, llm: Any) -> None:
    from pheasant.assistant.workflows import WorkflowStep, step_payload

    step = WorkflowStep(
        name="conflicts",
        detail=detail,
        duration_seconds=time.monotonic() - started,
        model=usage.model or (getattr(llm, "model_id", None) if usage.calls else None),
        input_tokens=usage.reported_input,
        output_tokens=usage.reported_output,
        cached_input_tokens=usage.cached_input_tokens if usage.calls else 0,
        provider_calls=usage.calls,
        provider_retries=usage.retries,
    )
    payload.setdefault("steps", []).append(step_payload(step))
    payload["provider_call_count"] = int(payload.get("provider_call_count") or 0) + usage.calls
    if on_step is not None:
        try:
            on_step(step)
        except Exception:  # pragma: no cover - progress is never load-bearing
            logger.debug("progress callback failed", exc_info=True)


def _row(row: Any) -> dict[str, Any]:
    stance = str(row["stance"])
    resolved = row["action"] is not None
    sides = {
        side: {
            "document": row[f"{side}_document"],
            "source": row[f"{side}_source"],
            "path": row[f"{side}_path"],
            "quote": row[f"{side}_quote"],
        }
        for side in ("a", "b")
    }
    return {
        "id": row["pair_key"],
        "type": stance,
        "label": judge.LABELS.get(stance, stance),
        "probability": round(float(row["probability"] or 0.0), 3),
        "claim": row["claim"],
        **sides,
        "model": row["model"],
        "judged_at": row["judged_at"],
        "status": "resolved" if resolved else "open",
        "resolution": {
            "action": row["action"],
            "side": row["side"],
            "note": row["note"],
            "by": row["resolved_by"],
            "at": row["resolved_at"],
        }
        if resolved
        else None,
    }


_SELECT = (
    "SELECT s.*, r.action, r.side, r.note, r.resolved_by, r.resolved_at "
    "FROM evidence_stances s LEFT JOIN conflict_resolutions r "
    "ON r.kb_id = s.kb_id AND r.pair_key = s.pair_key "
)


def _readable(
    context: ServiceContext, rows: list[Any], principal: str | None, groups: Any
) -> list[Any]:
    from pheasant.services.inventory import reader

    admit = reader(context, principal, groups)
    if admit is None or not rows:
        return rows
    ids = sorted({str(r[k]) for r in rows for k in ("a_document", "b_document") if r[k]})
    marks = ",".join("?" for _ in ids)
    allowed = {
        str(a["id"])
        for a in admit(
            context.state.rows(f"SELECT id, acl FROM artifacts WHERE id IN ({marks})", tuple(ids))
        )
    }
    return [r for r in rows if r["a_document"] in allowed and r["b_document"] in allowed]


def list_conflicts(
    context: ServiceContext,
    *,
    knowledge_base: str | None = None,
    source_name: str | None = None,
    path_prefix: str | None = None,
    status: str = "open",
    limit: int = 50,
    offset: int = 0,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal, principal_groups = scoped_principal(principal, principal_groups)
    if status not in STATUSES:
        raise InvalidRequest(f"status must be one of {', '.join(STATUSES)}")
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    kb_id = context.knowledge_base(knowledge_base)
    settings = context.config.assistant.conflicts
    shown = ",".join("?" for _ in judge.SHOWN)
    where = ["s.kb_id = ?", f"s.stance IN ({shown})", "s.probability >= ?"]
    params: list[Any] = [kb_id, *judge.SHOWN, float(settings.threshold)]
    if status == "open":
        where.append("r.action IS NULL")
    elif status == "resolved":
        where.append("r.action IS NOT NULL")
    if source_name:
        where.append("(s.a_source = ? OR s.b_source = ?)")
        params += [source_name, source_name]
    if path_prefix:
        where.append("(substr(s.a_path, 1, ?) = ? OR substr(s.b_path, 1, ?) = ?)")
        params += [len(path_prefix), path_prefix, len(path_prefix), path_prefix]
    rows = context.state.rows(
        _SELECT + "WHERE " + " AND ".join(where) + " ORDER BY s.judged_at DESC, s.pair_key",
        tuple(params),
    )
    rows = _readable(context, rows, principal, principal_groups)
    page = rows[offset : offset + limit]
    return {
        "knowledge_base": kb_id,
        "status": status,
        "total": len(rows),
        "offset": offset,
        "limit": limit,
        "conflicts": [_row(r) for r in page],
        "next_offset": offset + limit if offset + limit < len(rows) else None,
    }


def _one(context: ServiceContext, kb_id: str, conflict_id: str) -> Any:
    rows = context.state.rows(
        _SELECT + "WHERE s.kb_id = ? AND s.pair_key = ?", (kb_id, conflict_id)
    )
    if not rows:
        raise UnknownConflict(conflict_id)
    return rows[0]


def _terms(claim: str | None) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9_-]+", (claim or "").lower()) if w not in _STOP]
    seen: list[str] = []
    for word in words:
        if word not in seen:
            seen.append(word)
    return seen[:4]


def resolve(
    context: ServiceContext,
    conflict_id: str,
    *,
    action: str,
    side: str | None = None,
    note: str | None = None,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    require_permission("artifacts.manage")
    principal, principal_groups = scoped_principal(principal, principal_groups)
    if action not in ACTIONS:
        raise InvalidRequest(f"action must be one of {', '.join(ACTIONS)}")
    if action in {"prefer", "archive"} and side not in {"a", "b"}:
        raise InvalidRequest(f"{action} needs side 'a' or 'b'")
    kb_id = context.knowledge_base(knowledge_base)
    row = _one(context, kb_id, conflict_id)
    if not _readable(context, [row], principal, principal_groups):
        raise UnknownConflict(conflict_id)
    effect: dict[str, Any] = {}
    if action == "prefer":
        terms = _terms(row["claim"]) or _terms(row[f"{side}_quote"])
        if not terms:
            raise InvalidRequest("the disagreement names no words to prefer the document for")
        from pheasant.services import artifact_records

        written = artifact_records.write(
            context,
            artifact_records.WriteRequest(
                text=f"when: {', '.join(terms)} -> prefer: {row[f'{side}_path']}",
                scope="org",
                kind="preference",
                principal=principal,
                tags=("conflict",),
            ),
        )
        effect = {"preference": written.get("record_id") or written.get("id"), "terms": terms}
    elif action == "archive":
        from pheasant.services import archive

        done = archive.archive_documents(
            context,
            archive.ArchiveRequest(
                documents=[str(row[f"{side}_document"])],
                knowledge_base=knowledge_base,
                principal=principal,
                principal_groups=principal_groups,
                actor=principal,
            ),
        )
        effect = {"archived": done.get("archived") or done.get("removed") or done}
    now = datetime.now(UTC).isoformat(timespec="seconds")
    context.state.execute(
        "INSERT INTO conflict_resolutions(kb_id, pair_key, action, side, note, resolved_by, "
        "resolved_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(kb_id, pair_key) DO UPDATE SET "
        "action=excluded.action, side=excluded.side, note=excluded.note, "
        "resolved_by=excluded.resolved_by, resolved_at=excluded.resolved_at",
        (kb_id, conflict_id, action, side, (note or "")[:500] or None, principal, now),
    )
    result = _row(_one(context, kb_id, conflict_id))
    result["effect"] = effect
    return result
