from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pheasant.services.errors import InvalidRequest
from pheasant.telemetry.surface import SURFACES, UNATTRIBUTED, parse
from pheasant.telemetry.usage import current_channel

MAX_STEPS = 60
MAX_DETAIL = 300
MAX_TURNS = 100
CHANNELS = SURFACES


def channel_of(value: Any, default: str | None = None) -> str:
    surface = parse(value)
    if surface is not None:
        return surface.value
    if default is not None:
        return default
    ambient = parse(current_channel())
    return ambient.value if ambient is not None else UNATTRIBUTED


def _confidence(result: dict[str, Any]) -> dict[str, Any]:
    decisions = result.get("decisions")
    return {
        "decisions": decisions if isinstance(decisions, dict) else None,
        "accepted": (decisions or {}).get("accepted") if isinstance(decisions, dict) else None,
        "degraded": bool(result.get("degraded")),
        "status": result.get("status"),
        "answer_mode": result.get("answer_mode"),
    }


def _steps(result: dict[str, Any]) -> list[dict[str, Any]]:
    kept = []
    for step in (result.get("steps") or [])[:MAX_STEPS]:
        if not isinstance(step, dict):
            continue
        kept.append(
            {
                "name": step.get("name"),
                "detail": str(step.get("detail") or "")[:MAX_DETAIL],
                "passages": step.get("passages"),
                "duration_seconds": step.get("duration_seconds"),
                "model": step.get("model"),
            }
        )
    return kept


def trace_of(
    result: dict[str, Any],
    *,
    question: str,
    conversation_id: str | None = None,
    channel: str | None = None,
    answer_id: str | None = None,
) -> dict[str, Any]:
    route = result.get("route") if isinstance(result.get("route"), dict) else {}
    lineage = result.get("lineage") if isinstance(result.get("lineage"), dict) else {}
    return {
        "question": question,
        "conversation_id": conversation_id,
        "channel": channel_of(channel),
        "answer_id": answer_id or result.get("answer_id"),
        "trace_id": result.get("trace_id") or lineage.get("trace_id"),
        "keywords": result.get("keywords"),
        "intent": route.get("intent"),
        "depth": route.get("depth"),
        "workflow": result.get("workflow") or route.get("workflow"),
        "confidence": _confidence(result),
        "steps": _steps(result),
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


THREAD_NUMBERING = "thread"


def _source_key(citation: dict[str, Any]) -> tuple[str, ...]:
    return (
        str(citation.get("source") or ""),
        str(citation.get("path") or ""),
        str(citation.get("section") or ""),
        str(citation.get("chunk_id") or ""),
        str(citation.get("revision") or ""),
    )


def _remap(text: str, mapping: dict[str, int]) -> str:
    from pheasant.services.artifact_evidence import remap

    return remap(text or "", {key: f"[{value}]" for key, value in mapping.items()})


def renumber(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    numbered: dict[tuple[str, ...], dict[str, Any]] = {}
    for turn in turns:
        mapping: dict[str, int] = {}
        cited = []
        for citation in turn.get("citations") or []:
            local = citation.get("turn_index", citation.get("index"))
            entry = numbered.setdefault(
                _source_key(citation),
                {
                    **citation,
                    "index": len(numbered) + 1,
                    "source": citation.get("source"),
                    "path": citation.get("path"),
                    "section": citation.get("section"),
                    "turns": [],
                },
            )
            if turn["turn"] not in entry["turns"]:
                entry["turns"].append(turn["turn"])
            mapping[str(local)] = entry["index"]
            cited.append({**citation, "turn_index": local, "index": entry["index"]})
        turn["citations"] = cited
        turn["citation_map"] = mapping
    return list(numbered.values())


def transcript(turns: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for turn in turns:
        trace = turn.get("trace") or {}
        meta = [str(v) for v in (trace.get("intent"), trace.get("channel")) if v]
        mapping = turn.get("citation_map") or {}
        lines += [f"## {turn['turn']}. {turn['question'] or '(no question)'}", ""]
        if meta:
            lines += [f"*{' · '.join(meta)}*", ""]
        lines += [_remap(turn["answer"], mapping).strip() or "_(no answer)_", ""]
        cited = [c for c in turn.get("citations") or [] if c.get("path")]
        if cited:
            seen: set[int] = set()
            listed = []
            for c in cited:
                if c["index"] not in seen:
                    seen.add(c["index"])
                    listed.append(f"[{c['index']}] {c.get('source')} · {c.get('path')}")
            lines += ["Sources: " + "; ".join(listed), ""]
        if turn.get("files") and mapping:
            pairs = ", ".join(f"[{local}] = [{thread}]" for local, thread in mapping.items())
            lines += [f"*This turn's files cite its own numbering: {pairs}.*", ""]
    return "\n".join(lines)


def renumbered(payload: dict[str, Any]) -> dict[str, Any]:
    turns = payload.get("turns") or []
    citations = renumber(turns)
    visual_turn = payload.get("visual_turn")
    out = {
        **payload,
        "citations": citations,
        "answer": transcript(turns),
        "citation_numbering": THREAD_NUMBERING,
    }
    for turn in turns:
        if turn.get("turn") == visual_turn:
            out["visual_citations"] = [
                {**c, "index": c["turn_index"]} for c in turn.get("citations") or []
            ]
    return out


def thread_payload(
    turns: Any, *, conversation_id: str | None, channel: str | None
) -> tuple[dict[str, Any], str]:
    from pheasant.assistant.artifact_files import artifact_payload

    if not isinstance(turns, list) or not turns:
        raise InvalidRequest("a thread needs turns: [{question, answer}], oldest first")
    if len(turns) > MAX_TURNS:
        raise InvalidRequest(f"a thread holds at most {MAX_TURNS} turns; this one has {len(turns)}")
    from pheasant.services.artifact_files import kept_visual

    kept: list[dict[str, Any]] = []
    served: set[str] = set()
    files: list[dict[str, Any]] = []
    visual: dict[str, Any] | None = None
    visual_turn: int | None = None
    for number, turn in enumerate(turns, 1):
        if not isinstance(turn, dict):
            raise InvalidRequest(f"turns[{number - 1}] must be an object")
        question = str(turn.get("question") or "")
        answer = turn.get("answer") if isinstance(turn.get("answer"), dict) else {}
        compact = artifact_payload({**answer, "answer_mode": None}) if answer else {}
        turn_citations = compact.get("citations") or []
        served.update(compact.get("served") or ())
        turn_files = []
        if (answer.get("route") or {}).get("intent") == "compose":
            for file in artifact_payload(answer).get("files") or []:
                turn_files.append(f"turn-{number}-{file['name']}")
                files.append({**file, "name": turn_files[-1]})
        answered = answer.get("visual") if isinstance(answer.get("visual"), dict) else None
        turn_visual = kept_visual(turn.get("visual")) or (
            kept_visual(answered)
            if (answered or {}).get("status") == "ok" and (answered or {}).get("diagram")
            else None
        )
        if turn_visual:
            visual, visual_turn = turn_visual, number
        kept.append(
            {
                "turn": number,
                "question": question,
                "answer": str(answer.get("answer") or turn.get("text") or ""),
                "citations": turn_citations,
                "files": turn_files,
                "visual": turn_visual,
                "trace": trace_of(
                    answer,
                    question=question,
                    conversation_id=conversation_id,
                    channel=channel,
                    answer_id=turn.get("answer_id"),
                ),
            }
        )
    title = next((t["question"] for t in kept if t["question"].strip()), "Conversation")
    payload = {
        "question": kept[0]["question"],
        "turns": kept,
        "served": sorted(served),
        "files": files,
        "visual": visual,
        "visual_turn": visual_turn,
    }
    return renumbered(payload), title


def trace_summary(payload: dict[str, Any]) -> dict[str, Any] | None:
    trace = payload.get("trace")
    if not isinstance(trace, dict):
        return None
    confidence = trace.get("confidence") or {}
    return {
        "intent": trace.get("intent"),
        "keywords": trace.get("keywords"),
        "accepted": confidence.get("accepted"),
        "degraded": confidence.get("degraded"),
        "trace_id": trace.get("trace_id"),
    }
