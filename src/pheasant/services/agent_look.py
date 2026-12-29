from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from pheasant.assistant import look_reader, request_reader
from pheasant.assistant.look_reader import Look
from pheasant.services import ServiceContext, agent_lookups, manage_more, request_plan
from pheasant.services.agent_scope import Scope

logger = logging.getLogger(__name__)
ROUNDS = 3
LOOK_SECONDS = 20.0
WRITE_SECONDS = 25.0
ALL_SECONDS = 50.0
MOST_RESULTS = 60_000
MOST_SHOWN = 8


@dataclass(frozen=True)
class Seen:
    text: str = ""
    plan: request_reader.Plan | None = None
    looked: tuple[str, ...] = ()


def _once(looks: Sequence[Look], done: set[str]) -> list[Look]:
    fresh = []
    for look in looks:
        key = json.dumps([look.get, look.values], sort_keys=True, default=str)
        if key not in done:
            done.add(key)
            fresh.append(look)
    return fresh


def _looked(
    asked: agent_lookups.Asked, look: Look, web: Any, track: Callable[..., Any] | None
) -> dict[str, Any]:
    outside = look.get == agent_lookups.WEB
    if outside and web is None:
        return {"lookup": look.get, "asked": look.values, "knowledge_bases": []}
    with track(look.get, look.values) if track else nullcontext() as step:
        if outside:
            found = web.look(look.values)
            if step is not None:
                step.used = {"web": web.report()}
        else:
            found = agent_lookups.look(asked, look.get, look.values)
            if step is not None:
                names = [one["name"] for one in found["knowledge_bases"]]
                step.used = {"knowledge_bases": names}
        if step is not None and found.get("problem"):
            step.result = {"says": found["problem"]}
    return found


def _writer(context: ServiceContext, effort: str | None) -> Any:
    try:
        return request_plan._model(context, effort)
    except Exception:  # noqa: BLE001 - without a writer the results are shown as they are
        logger.warning("no model to write the agent's answer", exc_info=True)
        return None


def _prompt(text: str, names: str, before: str, results: list[str]) -> str:
    now = f"NOW: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M')} UTC"
    held = "\n".join(results)[:MOST_RESULTS]
    parts = [names, before, now, f"RESULTS\n{held}", f"MESSAGE:\n{text}"]
    return "\n\n".join(part for part in parts if part)


def see(
    context: ServiceContext,
    text: str,
    recent: Sequence[Any],
    scope: Scope,
    looks: Sequence[Look],
    principal: str | None = None,
    *,
    web: Any = None,
    track: Callable[..., Any] | None = None,
    effort: str | None = None,
) -> Seen:
    ends = time.monotonic() + ALL_SECONDS
    done: set[str] = set()
    found: list[dict[str, Any]] = []
    results: list[str] = []
    llm = _writer(context, effort)
    offered = web is not None and web.offered
    names, before = request_plan._names(context, scope), request_plan._before(recent)
    operations = request_reader.operations(manage_more.described())
    waiting = _once(looks, done)
    for turn in range(ROUNDS):
        until = min(time.monotonic() + LOOK_SECONDS, ends)
        asked = agent_lookups.Asked(context, scope, principal, until)
        for look in waiting:
            one = _looked(asked, look, web, track)
            found.append(one)
            results.append(agent_lookups.fitted(one))
        left = ends - time.monotonic()
        if llm is None or left < 2:
            break
        model = replace(llm, timeout=min(WRITE_SECONDS, left)) if hasattr(llm, "timeout") else llm
        told = look_reader.write(
            _prompt(text, names, before, results),
            agent_lookups.described(offered),
            operations,
            agent_lookups.known(offered),
            model,
        )
        if told is None:
            break
        looked = tuple(dict.fromkeys(str(one["lookup"]) for one in found))
        if told.answer:
            return Seen(text=told.answer, looked=looked)
        if told.do is not None:
            known = {*request_reader.OPERATIONS, *manage_more.described()}
            steps = request_reader.steps_of(told.do, known)
            if steps:
                return Seen(plan=request_reader.Plan(request_reader.DO, steps), looked=looked)
            break
        waiting = _once(told.looks, done)
        if not waiting or turn == ROUNDS - 1:
            break
    return Seen(text=plainly(found), looked=tuple(str(one["lookup"]) for one in found))


def _count(number: Any, one: str) -> str:
    return f"{int(number or 0):,} {one}{'' if int(number or 0) == 1 else 's'}"


def _contents_text(found: dict[str, Any]) -> str:
    held, sources = found["totals"], found["sources"]
    if not sources:
        return "Nothing yet."
    named = ", ".join(one["source"] for one in sources[:MOST_SHOWN])
    more = f" and {len(sources) - MOST_SHOWN} more" if len(sources) > MOST_SHOWN else ""
    lines = [str(found["description"]).rstrip(".") + "."] if found["description"] else []
    subjects = [each for one in sources for each in one.get("about", [])[:3]]
    if subjects:
        lines.append(f"About: {', '.join(dict.fromkeys(subjects[:MOST_SHOWN]))}.")
    documents, held_in = _count(held["documents"], "document"), _count(held["sources"], "source")
    lines.append(f"{documents} from {held_in}: {named}{more}.")
    return " ".join(lines)


def _line(value: Any) -> str:
    if isinstance(value, dict):
        said = [f"{str(k).replace('_', ' ')}: {_line(v)}" for k, v in value.items()]
        return "; ".join(said)
    if isinstance(value, list):
        return ", ".join(_line(one) for one in value)
    return str(value)


def _other_text(found: dict[str, Any]) -> str:
    kept = agent_lookups._cut(found, MOST_SHOWN)
    lines = []
    for key, value in kept.items():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            lines += [f"- {_line(one)}" for one in value]
        else:
            lines.append(f"- {key.replace('_', ' ')}: {_line(value)}")
    return "\n".join(lines) or "Nothing."


def plainly(found: Sequence[dict[str, Any]]) -> str:
    parts = []
    for one in found:
        if problem := one.get("problem"):
            parts.append(str(problem))
        parts += [f"- [{page['title']}]({page['address']})" for page in one.get("pages") or ()]
        for held in one["knowledge_bases"]:
            contents = one["lookup"] == "contents"
            said = held.get("problem")
            if said is None:
                said = (_contents_text if contents else _other_text)(held["found"])
            parts.append(f"**{held['name']}**\n\n{said}")
        if skipped := one.get("not_looked_at"):
            parts.append(f"Not looked at this time: {', '.join(skipped)}.")
    return "\n\n".join(parts) or "I found nothing to show."
