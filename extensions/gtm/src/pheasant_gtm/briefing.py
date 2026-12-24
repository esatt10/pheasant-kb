from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from pheasant.services import ServiceContext, drafts
from pheasant.services.draft_store import Caller
from pheasant_gtm import catalog_service

SECTIONS = (
    ("bottom_line", "Bottom line", "Say who they are and why they matter, in one paragraph.", ""),
    (
        "key_facts",
        "What they do",
        "State what the company sells and where it works.",
        "products services offerings industry location",
    ),
    (
        "means",
        "Who they serve",
        "Name the customers and markets they describe.",
        "customers audience markets buyers",
    ),
    (
        "changed",
        "What changed lately",
        "List dated news and changes, newest first.",
        "news announcement launch acquisition",
    ),
    (
        "open_questions",
        "What to ask them",
        "List what the research leaves open, as questions.",
        "initiatives plans technology needs",
    ),
)


class BriefingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latitude: str | None = None
    answers: dict[str, Any] | None = None
    skip_questions: bool = False
    principal: str | None = None
    session_id: str | None = None


def outline(company: str) -> list[dict[str, str]]:
    return [
        {"role": role, "title": title, "job": job, "query": f"{company} {words}".strip()}
        for role, title, job, words in SECTIONS
    ]


def start(
    context: ServiceContext, source_name: str, company_id: str, body: BriefingRequest
) -> dict[str, Any]:
    found = catalog_service.company(context, source_name, company_id)
    name = str(found["company"])
    return drafts.create(
        context,
        drafts.NewDraft(
            request=f"a briefing on {name}",
            title=f"{name}: account briefing",
            outline=outline(name),
            answers={"intent": "brief", **(body.answers or {})},
            latitude=body.latitude,
            skip_questions=body.skip_questions,
            within={
                "source_name": found["source_name"],
                "path_prefix": f"{company_id}/",
            },
        ),
        Caller(principal=body.principal),
    )
