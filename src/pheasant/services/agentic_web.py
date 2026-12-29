from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from pheasant.persistence import time_travel
from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

RECENCIES = ("day", "week", "month", "year")


def options_of(request: Any) -> dict[str, Any]:
    options = getattr(request, "options", None)
    return options if isinstance(options, dict) else {}


def allowed_domains(options: dict) -> list[str] | None:
    domains = options.get("web_domains")
    return (
        [str(d).strip().lower().lstrip(".") for d in domains if d]
        if isinstance(domains, list)
        else None
    )


def private(request: Any) -> bool:
    value = options_of(request).get("outbound")
    return value is False or str(value or "").strip().lower() in {"off", "private", "none"}


def attach(context: ServiceContext, request: Any, question: str, live: Any) -> Any:
    from pheasant.services import web_research

    if private(request):
        return None
    try:
        mode, decided_by = web_research.mode_for(context, request)
    except Exception:
        return live
    if mode != "agentic":
        if mode != "always" or decided_by == "region":
            return live
        from pheasant.assistant import keywords
        from pheasant.assistant.chat import classify_intent

        intent = getattr(request, "intent", None) or options_of(request).get("intent")
        if not intent or intent == "auto":
            intent = classify_intent(keywords.read(question).text)[0]
        if intent != "compose":
            return live
    if decided_by == "region" and web_research.scoped(request):
        return live
    settings = web_research.current(context)
    from pheasant.services import search_providers

    provider = search_providers.provider_chain(
        context,
        getattr(request, "knowledge_base", None),
        "agentic",
        as_of=time_travel.bound(),
    )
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
        domains=allowed_domains(options),
        timeout=float(settings.request_timeout_seconds),
        total_seconds=web_research_seconds(settings),
        results_per_search=int(settings.results_per_search),
        max_pages=page_limit(settings, options),
    )
    return OutsideQuery(live, arm)


def page_limit(settings: Any, options: dict) -> int:
    from pheasant.web.arm import EFFORTS

    effort = str(options.get("web_effort") or settings.effort).lower()
    limits = EFFORTS.get(effort, EFFORTS[settings.effort])
    return min(int(settings.max_pages), limits["pages"])


def web_research_seconds(settings: Any) -> float:
    from pheasant.request_budget import remaining_seconds

    remaining = remaining_seconds()
    total = float(settings.total_seconds)
    return min(total, max(0.0, remaining - 5.0)) if remaining is not None else total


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
    arm = arm_of(query)
    if arm is None:
        from pheasant.services import web_research

        if private(request):
            block["reason"] = "this question is private: nothing was sent outside the region"
        else:
            block["reason"] = (
                web_research.NOT_DATED
                if time_travel.bound()
                else block.get("reason") or "web search did not join this answer"
            )
        return block
    report = arm.report()
    block.update(
        {
            "ran": bool(report["searches"]),
            "reason": (
                "the web was searched inside the answer's search loop"
                if report["searches"]
                else "the web joined the search loop but no search completed"
            ),
            "queries": report["queries"],
            "considered": report["searches"],
            "read": report["read"],
            "refused": report["refused"],
            "effort": report["effort"],
        }
    )
    _dated(block, report)
    if report["degraded"]:
        block["degraded"] = report["degraded"]
    payload["research_plan"] = plan(payload, report, query)
    if any(c.get("type") == "web_page" for c in payload.get("citations") or []):
        keep(context, request, payload, settings, block)
    return block


def _dated(block: dict[str, Any], report: dict[str, Any]) -> None:
    if not report.get("as_of"):
        return
    block["as_of"] = report["as_of"]
    if report["fallbacks"]:
        block["fallbacks"] = report["fallbacks"]


def plan(payload: dict[str, Any], report: dict[str, Any], query: Any) -> dict[str, Any]:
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


SEARCH_EFFORT = "low"
SEARCH_WORDS = {"on": None, "true": None, "include": None, "yes": None}
OFF_WORDS = {"", "off", "false", "exclude", "no", "none"}


def search_effort(value: Any) -> str | None:
    from pheasant.services.errors import InvalidRequest
    from pheasant.web.arm import EFFORTS

    if value is None or value is False:
        return None
    if value is True:
        return SEARCH_EFFORT
    word = str(value).strip().lower() if isinstance(value, str) else None
    if word in OFF_WORDS:
        return None
    if word in SEARCH_WORDS:
        return SEARCH_EFFORT
    if word in EFFORTS:
        return word
    raise InvalidRequest(f"web must be true, false, or one of {', '.join(EFFORTS)}; got {value!r}")


def for_search(
    context: ServiceContext,
    effort: str,
    query: str,
    live: Any,
    knowledge_base: str | None = None,
    reader: Any = None,
) -> tuple[Any, dict[str, Any]]:
    from pheasant.services import search_providers, session_settings, web_research

    block: dict[str, Any] = {"asked": True, "ran": False, "effort": effort}
    session_settings.refuse_locked(context, {"web": session_settings.ON})
    settings = web_research.current(context, knowledge_base)
    if settings.mode == "off":
        block["reason"] = "web research is off in this region"
        return live, block
    as_of = time_travel.bound()
    provider = search_providers.provider_chain(context, knowledge_base, "search", as_of=as_of)
    if provider is None:
        block["reason"] = web_research.NOT_DATED if as_of else "no web search service is connected"
        return live, block
    request = _SearchAsk(effort=effort)
    return compose(context, request, query, live, settings, provider, reader), block


class _SearchAsk:
    def __init__(self, effort: str) -> None:
        self.options = {"web_effort": effort}
        self.history = None


def search_block(query: Any, block: dict[str, Any]) -> dict[str, Any]:
    arm = arm_of(query)
    if arm is None:
        return block
    report = arm.report()
    block.update(
        {
            "ran": bool(report["searches"]),
            "queries": report["queries"],
            "considered": report["searches"],
            "read": report["read"],
            "refused": report["refused"],
            "budget": report["budget"],
        }
    )
    _dated(block, report)
    if report["held_back"]:
        block["held_back"] = report["held_back"]
    if report["degraded"]:
        block["degraded"] = report["degraded"]
    return block


@dataclass(frozen=True)
class SearchWeb:
    outside: Any
    block: dict[str, Any]
    asked_live: bool


def plan_search(
    context: ServiceContext, web: Any, query: str, kb_id: str, live: Any
) -> SearchWeb | None:
    effort = search_effort(web)
    if effort is None:
        return None
    outside, block = for_search(context, effort, query, live, kb_id)
    return SearchWeb(outside, block, live is not None)


def finish_search(payload: dict[str, Any], web: SearchWeb | None) -> dict[str, Any]:
    if web is None:
        return payload
    payload["web"] = search_block(web.outside, web.block)
    counts = payload.get("counts")
    if web.asked_live or not isinstance(counts, dict):
        if isinstance(counts, dict):
            results = payload.get("results") or []
            counts["web"] = sum(1 for hit in results if hit.get("origin") == "web")
        return payload
    if "live" in counts:
        counts["web"] = counts.pop("live")
    if not payload.get("live"):
        payload.pop("live", None)
    return payload
