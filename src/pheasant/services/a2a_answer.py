from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from pheasant.a2a import protocol as p
from pheasant.registry.kb_names import local_name, owner_of
from pheasant.services import ServiceContext

_COMMAND = re.compile(r"(?<!\S)@+(?=\w)")
MAX_HISTORY = 4
MAX_TURN_CHARS = 4000


_PLACE = ("kind", "time", "start_ms", "end_ms", "boxes", "preview", "play", "link", "sponsor")


def plain(question: str) -> str:
    return _COMMAND.sub("", question).strip()


def cited(answer: dict[str, Any]) -> list[dict[str, Any]]:
    found = [c for c in answer.get("citations") or [] if isinstance(c, dict)]
    used = [c for c in found if c.get("used")]
    return used or found


def _locator(citation: dict[str, Any]) -> dict[str, Any]:
    found = {
        "path": citation.get("relative_path"),
        "section": citation.get("heading_path"),
        "page_start": citation.get("page_start"),
        "page_end": citation.get("page_end"),
        "chunk_id": citation.get("chunk_id"),
        "url": citation.get("url"),
    }
    place = citation.get("place") or {}
    found.update({name: place.get(name) for name in _PLACE})
    if place.get("page"):
        found["page_start"] = found["page_end"] = place["page"]
    return {key: value for key, value in found.items() if value not in (None, "", [])}


def evidence(context: ServiceContext, answer: dict[str, Any]) -> list[dict[str, Any]]:
    from pheasant.services import indexing_timings

    citations = cited(answer)
    synced = indexing_timings.visible_at(context, citations)
    configured = context.config.knowledge_base_id
    out = []
    for citation in citations:
        source = str(citation.get("source_id") or citation.get("source") or "")
        path = str(citation.get("relative_path") or "")
        passage = {
            "index": citation.get("index"),
            "source": local_name(source) or None,
            "knowledge_base": owner_of(source, configured) if source else None,
            "title": citation.get("title"),
            "locator": _locator(citation),
            "synced_at": synced.get((source, path)),
            "text": citation.get("snippet"),
        }
        out.append({key: value for key, value in passage.items() if value is not None})
        out[-1].setdefault("synced_at", None)
    return out


def artifact(context: ServiceContext, task_id: str, answer: dict[str, Any]) -> dict[str, Any]:
    parts = [p.text_part(str(answer.get("answer") or ""))]
    parts += [p.data_part(item, kind="citation") for item in evidence(context, answer)]
    timed = {"metadata": {"timings": answer["timings"]}} if answer.get("timings") else {}
    return {
        "artifactId": f"answer-{task_id}",
        "name": "answer",
        "description": "The answer, then one part for each passage it cites",
        "parts": parts,
        **timed,
    }


def history(rows: list[dict[str, Any]], endpoint: str) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    for row in rows:
        if row["endpoint"] != endpoint:
            continue
        artifacts = row["task"].get("artifacts") or []
        parts = artifacts[0].get("parts") if artifacts else []
        text = next((part["text"] for part in parts or [] if part.get("text")), "")
        turns.append({"role": "user", "content": plain(row["question"])[:MAX_TURN_CHARS]})
        turns.append({"role": "assistant", "content": text[:MAX_TURN_CHARS]})
    return turns[-2 * MAX_HISTORY :]


def request(
    question: str,
    kb_ids: list[str],
    *,
    context_id: str,
    past: list[dict[str, str]],
    depth: str | None = None,
) -> Any:
    from pheasant.services.assistant import AnswerRequest

    one = len(kb_ids) == 1
    asked = AnswerRequest(
        question=plain(question),
        knowledge_base=kb_ids[0] if one else None,
        channel="a2a",
        history=past,
        conversation_id=context_id,
        live="exclude",
        web="off",
        save=False,
        depth=depth if depth in ("short", "medium") else None,
    )
    return asked if one else replace(asked, knowledge_bases=list(kb_ids))


def step_text(step: Any) -> tuple[str, dict[str, Any]]:
    name = str(getattr(step, "name", "") or "working")
    words = {
        "plan": "Planning the search",
        "retrieve": "Reading the sources",
        "read": "Reading the documents",
        "grade": "Checking the evidence",
        "answer": "Writing the answer",
        "accept": "Checking the answer",
        "verify": "Checking the citations",
    }
    shown = next((text for key, text in words.items() if key in name.lower()), "Working")
    found: dict[str, Any] = {"step": name[:60]}
    passages = getattr(step, "passages", None)
    if isinstance(passages, int):
        found["passages"] = passages
    return shown, found
