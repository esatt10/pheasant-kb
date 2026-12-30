from __future__ import annotations

import re
from typing import Any

from pheasant.services import findings, workspace_search
from pheasant.services.agent_ready import finding_code as code
from pheasant.services.errors import ServiceError

SHOWN = 5
CODE = re.compile(r"([0-9a-f]{8})\.(\d+)", re.IGNORECASE)


def _waiting(
    services: Any, knowledge_base: str | None, sources: list[str] | None, everywhere: bool = False
) -> list[dict[str, Any]]:
    bases: list[str | None] = [knowledge_base]
    if everywhere:
        bases = list(workspace_search.visible(services))
    held = [
        finding
        for kb_id in bases
        for finding in findings.list_findings(services, knowledge_base=kb_id, limit=200)["findings"]
    ]
    if not sources:
        return held
    return [
        finding
        for finding in held
        if finding["evidence"]
        and all(
            any(str(p["source"]) == s or str(p["source"]).endswith(f"~{s}") for s in sources)
            for p in finding["evidence"]
        )
    ]


def show(
    services: Any,
    outlet: Any,
    knowledge_base: str | None,
    sources: list[str] | None,
    base: str = "",
    everywhere: bool = False,
) -> None:
    waiting = _waiting(services, knowledge_base, sources, everywhere)
    if not waiting:
        outlet.post("No findings are waiting for a decision here.")
        return
    lines = [f"{len(waiting)} waiting." if len(waiting) > SHOWN else "Waiting for a decision:"]
    for finding in waiting[:SHOWN]:
        pages = ", ".join(str(page["path"]) for page in finding["evidence"][:3])
        who = finding["agent"] or finding["written_by"] or "an agent"
        lines.append(
            f"- {finding['text'][:400]}\n  From {who}, citing {pages or 'nothing'}\n"
            f"  *confirm {code(finding)}* or *reject {code(finding)} <why>*"
        )
    parts: list[dict[str, Any]] = [{"type": "text", "text": lines[0]}]
    for finding in waiting[:SHOWN]:
        parts.append(
            {"type": "finding", "finding": finding, "code": code(finding), "can_review": True}
        )
        parts.append({"type": "text", "text": f"To turn it down: `reject {code(finding)} why`"})
    outlet.post("\n".join(lines), parts, base)


def decision(word: str, rest: str) -> tuple[str, str, int, str] | None:
    named, _, reason = rest.strip().partition(" ")
    found = CODE.fullmatch(named)
    if word not in ("confirm", "reject") or found is None:
        return None
    return word, found[1].lower(), int(found[2]), reason.strip()


def decide(
    services: Any,
    outlet: Any,
    knowledge_base: str | None,
    sources: list[str] | None,
    action: str,
    short: str,
    version: int,
    reason: str,
    everywhere: bool = False,
) -> None:
    waiting = _waiting(services, knowledge_base, sources, everywhere)
    chosen = [finding for finding in waiting if code(finding)[:8] == short]
    if len(chosen) != 1:
        outlet.post("That finding isn't waiting any more. Say *findings* to see what is.")
        return
    try:
        findings.review(
            services,
            chosen[0]["id"],
            action,
            version,
            reason=reason,
            knowledge_base=chosen[0]["knowledge_base"] if everywhere else knowledge_base,
        )
    except ServiceError as exc:
        outlet.post(f"Not {action}ed: {exc}")
        return
    outlet.post("Shared with the team." if action == "confirm" else "Rejected. The agent sees why.")
