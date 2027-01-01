from __future__ import annotations

import re
import time
from typing import Any

from pheasant.assistant.chat import mark_used_citations
from pheasant.assistant.markup import outside_code


def gather(
    retriever: Any, citations: list[dict], max_facts: int | str
) -> tuple[list[dict], list[dict], list[dict[str, Any]]]:
    timings: list[dict[str, Any]] = []
    node_ids = [c["node_id"] for c in citations if c.get("node_id")]
    started = time.perf_counter()
    facts = retriever.facts(node_ids, int(max_facts))
    if node_ids:
        timings.append(_chip("facts", time.perf_counter() - started, len(facts)))
    collect = getattr(retriever, "figures", None)
    figures: list[dict] = []
    if callable(collect) and citations:
        started = time.perf_counter()
        figures = collect(citations)
        timings.append(_chip("figures", time.perf_counter() - started, len(figures)))
    return facts, figures, timings


def _chip(phase: str, seconds: float, items: int) -> dict[str, Any]:
    return {"mode": "graph", "phase": phase, "duration_seconds": seconds, "items": items}


def checked_markers(answer: str, citations: list[dict]) -> tuple[str, set[int]]:
    valid = {c["index"] for c in citations}
    dangling: set[int] = set()

    def replace(match: re.Match[str]) -> str:
        index = int(match.group(1))
        if index in valid:
            return match.group(0)
        dangling.add(index)
        return ""

    cleaned = outside_code(
        answer,
        lambda prose: re.sub(r" +([.,;:])", r"\1", re.sub(r"\[(\d{1,2})\]", replace, prose)),
    )
    mark_used_citations(cleaned, citations)
    return cleaned, dangling
