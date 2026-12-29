from __future__ import annotations

from typing import Any

from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, briefs, findings, kb_scope, wiki

BRIEF, PROPOSE, WIKI = "brief", "propose-finding", "wiki"
SKILLS: tuple[dict[str, Any], ...] = (
    {
        "id": BRIEF,
        "name": "Brief for a task",
        "description": (
            "The pages to read first for a task, from the index only: no model writes it. "
            "Set skillId to brief in the message's metadata and send the task as the text."
        ),
        "tags": ["brief", "context"],
    },
    {
        "id": PROPOSE,
        "name": "Propose a finding",
        "description": (
            "Leave something you learned, with metadata evidence as [{source, path}]. A person "
            "here decides whether it is shared."
        ),
        "tags": ["finding", "feedback"],
    },
)

WIKI_SKILL: dict[str, Any] = {
    "id": WIKI,
    "name": "Read the wiki",
    "description": (
        "Pages written from this knowledge base's documents, each sentence with its citation. "
        "Set skillId to wiki in the message's metadata: with page, that page; without it, the "
        "list of pages, narrowed by query."
    ),
    "tags": ["wiki", "citations"],
}


def skills_of(context: ServiceContext, kb_id: str) -> list[dict[str, Any]]:
    return [*SKILLS, *([WIKI_SKILL] if wiki.has_pages(context, kb_id) else [])]


class KnowledgeAgent:
    working = "Reading the index"

    def __init__(self, kb_id: str, text: str, metadata: dict[str, Any]) -> None:
        self.asked = {
            "view": str(metadata.get("skillId")),
            "knowledge_base": kb_id,
            "text": text,
            "evidence": metadata.get("evidence"),
            "agent": str(metadata.get("agent") or "outside agent")[:120],
            "page": str(metadata.get("page") or "")[:200],
            "query": str(metadata.get("query") or "")[:200],
        }

    def _wiki(self, context: ServiceContext, asked: dict[str, Any]) -> dict[str, Any]:
        who = effective_principal(None) or None
        with kb_scope.bound_owner(context.state, asked["knowledge_base"]):
            if asked["page"]:
                return wiki.read(context, asked["page"], principal=who)
            return wiki.index(context, query=asked["query"], principal=who)

    def read(self, context: ServiceContext, asked: dict[str, Any]) -> dict[str, Any]:
        if asked["view"] == WIKI:
            return self._wiki(context, asked)
        if asked["view"] == BRIEF:
            found = briefs.build(
                context,
                briefs.BriefRequest(
                    asked["text"], asked["knowledge_base"], pages_only=True, agent=asked["agent"]
                ),
            )
            return {key: found[key] for key in ("text", "items", "reason", "sections")}
        left = findings.leave(
            context,
            findings.LeaveRequest(
                findings.parse([{"text": asked["text"], "evidence": asked["evidence"]}]),
                agent=asked["agent"],
                knowledge_base=asked["knowledge_base"],
            ),
        )["findings"][0]
        return {"finding": left["id"], "state": left["state"]}


def agent_for(kb_ids: list[str], text: str, metadata: dict[str, Any]) -> KnowledgeAgent | None:
    if metadata.get("skillId") not in (BRIEF, PROPOSE, WIKI) or len(kb_ids) != 1:
        return None
    return KnowledgeAgent(kb_ids[0], text, metadata)
