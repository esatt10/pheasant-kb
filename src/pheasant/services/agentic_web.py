"""Agentic web search: the web asked inside an answer's search loop.

``assistant.web.mode: agentic`` (the region's, or ``web: "agentic"`` on one
question) gives the answer a web arm (:class:`pheasant.web.arm.WebArm`) beside
its live sources, through the one slot the hybrid search keeps for results
that are not stored here (:class:`pheasant.federation.outside.OutsideQuery`).
Every search the answering loop makes asks it, a follow-up round included, so
the web fills the gap the loop is looking for rather than answering the first
question again afterwards, and the answer is written once.

Two halves, both called from the answer operation:

* :func:`attach`, before the answer: whether this answer gets a web arm, and
  with what limits. Anything other than ``agentic`` returns the live query it
  was given, so every other answer is byte-identical.
* :func:`finish`, after it: the ``web`` block from what the arm did, the
  answer's ``research_plan`` (each step's time, the calls and the budget, what
  was held back and which destinations were cooling off), and keeping the
  pages the answer cited.

Per-question limits ride ``options`` (no new request field):
``web_effort`` (low | medium | high), ``web_recency`` (day | week | month |
year), ``web_domains`` (a list of sites to keep to), and ``outbound: "off"``,
a private question: nothing leaves the region, neither web nor live source.
"""

from __future__ import annotations

import logging
from typing import Any

from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

RECENCIES = ("day", "week", "month", "year")


def options_of(request: Any) -> dict[str, Any]:
    options = getattr(request, "options", None)
    return options if isinstance(options, dict) else {}


def private(request: Any) -> bool:
    """Whether this question asked that nothing leave the region."""

    value = options_of(request).get("outbound")
    return value is False or str(value or "").strip().lower() in {"off", "private", "none"}


def attach(context: ServiceContext, request: Any, question: str, live: Any) -> Any:
    """The outside query this answer asks: ``live`` as given, or with the web."""

    from pheasant.services import web_research

    if private(request):
        return None
    try:
        mode, decided_by = web_research.mode_for(context, request)
    except Exception:  # a malformed switch was refused before the answer started
        return live
    if mode != "agentic":
        return live
    if decided_by == "region" and web_research.scoped(request):
        return live  # a scoped question gets the web only when it asks
    settings = web_research.current(context)
    from pheasant.web.search import provider_for

    provider = provider_for(settings)
    if provider is None:
        return live
    return compose(context, request, question, live, settings, provider)


def compose(
    context: ServiceContext,
    request: Any,
    question: str,
    live: Any,
    settings: Any,
    provider: Any,
    reader: Any = None,
) -> Any:
    from pheasant.assistant import keywords as first_words
    from pheasant.federation.outside import OutsideQuery
    from pheasant.web.arm import EFFORTS, WebArm
    from pheasant.web.reader import PageReader

    options = options_of(request)
    effort = str(options.get("web_effort") or settings.effort or "medium").lower()
    recency = str(options.get("web_recency") or "").lower() or None
    domains = options.get("web_domains")
    history = [
        str(turn.get("content") or "")
        for turn in getattr(request, "history", None) or []
        if isinstance(turn, dict) and turn.get("role") == "user"
    ]
    arm = WebArm(
        provider=provider,
        reader=reader or PageReader.from_settings(settings),
        question=first_words.read(question or "").text or question,
        history=history,
        effort=effort if effort in EFFORTS else settings.effort,
        recency=recency if recency in RECENCIES else None,
        domains=[str(d) for d in domains] if isinstance(domains, list) else None,
        timeout=float(settings.request_timeout_seconds),
        total_seconds=float(settings.total_seconds),
        results_per_search=int(settings.results_per_search),
    )
    return OutsideQuery(live, arm)


def arm_of(query: Any) -> Any:
    from pheasant.federation.outside import OutsideQuery

    return query.web if isinstance(query, OutsideQuery) else None


def finish(
    context: ServiceContext,
    request: Any,
    payload: dict[str, Any],
    block: dict[str, Any],
    query: Any,
    settings: Any,
    keep: Any,
) -> dict[str, Any]:
    """Fill the ``web`` block and the research plan from what the arm did."""

    arm = arm_of(query)
    if arm is None:
        if private(request):
            block["reason"] = "this question is private: nothing was sent outside the region"
        else:
            block["reason"] = block.get("reason") or "web search did not join this answer"
        return block
    report = arm.report()
    block.update(
        {
            "ran": bool(report["searches"] or report["steps"]),
            "reason": "the web was searched inside the answer's search loop",
            "queries": report["queries"],
            "considered": report["searches"],
            "read": report["read"],
            "refused": report["refused"],
            "effort": report["effort"],
        }
    )
    if report["degraded"]:
        block["degraded"] = report["degraded"]
    payload["research_plan"] = plan(payload, report, query)
    if any(c.get("type") == "web_page" for c in payload.get("citations") or []):
        keep(context, request, payload, settings, block)
    return block


def plan(payload: dict[str, Any], report: dict[str, Any], query: Any) -> dict[str, Any]:
    """The answer's research, as one object the chat expands: what was asked
    where, how long each step took, what it cost, and what was held back."""

    from pheasant import outbound

    steps = [
        {
            "name": step.get("name"),
            "detail": step.get("detail"),
            "seconds": step.get("duration_seconds"),
            "passages": step.get("passages"),
            "model": step.get("model"),
            "calls": step.get("provider_calls"),
            "tokens": (step.get("input_tokens") or 0) + (step.get("output_tokens") or 0),
        }
        for step in payload.get("steps") or []
        if isinstance(step, dict)
    ]
    outside = [
        {"name": step["name"], "detail": step["detail"], "seconds": step["seconds"]}
        for step in report["steps"]
    ]
    live = (query.summary() if query is not None else None) or {}
    receipt = payload.get("receipt") or {}
    return {
        "effort": report["effort"],
        "steps": steps,
        "outside": outside,
        "live": live.get("sources") or [],
        "web": {
            "searches": len(report["searches"]),
            "pages_read": len(report["read"]),
            "pages_refused": len(report["refused"]),
        },
        "budget": report["budget"],
        "held_back": report["held_back"],
        "cooling_off": outbound.GATE.open_destinations(),
        "degraded": report["degraded"],
        **({"cost": receipt.get("cost")} if receipt.get("cost") is not None else {}),
    }
