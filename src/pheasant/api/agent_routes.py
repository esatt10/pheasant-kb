from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field

from pheasant.services import a2a_publish, a2a_sources, a2a_tasks


class PublishBody(BaseModel):
    name: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    examples: list[str] | None = None


class AddAgentBody(BaseModel):
    name: str
    address: str
    key: str | None = None
    connection: str | None = None
    description: str | None = None
    mode: str = "keep_cited"
    options: dict[str, Any] = Field(default_factory=dict)


class ReviewBody(BaseModel):
    decision: str


class AskBody(BaseModel):
    question: str


class ReplyBody(BaseModel):
    answer: str


def register_agent_routes(app: FastAPI, *, services: Any, remove_source: Any, base_of: Any) -> None:
    app.state.scheduler_upkeep = [
        *getattr(app.state, "scheduler_upkeep", []),
        lambda: a2a_sources.beat(services),
    ]

    @app.get(
        "/agents",
        description=(
            "Both halves of a knowledge base's Agents page: how it is published over A2A "
            "(`services.a2a_publish.status`) and the agents it asks (`services.a2a_sources`)."
        ),
    )
    def describe_agents(request: Request, knowledge_base: str | None = None) -> dict:
        return {
            "published": a2a_publish.status(services, knowledge_base, base_of(request)),
            "agents": a2a_sources.listed(services, knowledge_base),
            "questions": a2a_sources.questions(services, knowledge_base),
        }

    @app.put(
        "/agents/publication",
        description="Publish this knowledge base over A2A, or change its card.",
    )
    def publish(body: PublishBody, request: Request, knowledge_base: str | None = None) -> dict:
        a2a_publish.publish(services, knowledge_base, **body.model_dump(exclude_none=True))
        return a2a_publish.status(services, knowledge_base, base_of(request))

    @app.delete(
        "/agents/publication",
        description="Stop answering other agents from this knowledge base.",
    )
    def unpublish(request: Request, knowledge_base: str | None = None) -> dict:
        a2a_publish.unpublish(services, knowledge_base)
        return a2a_publish.status(services, knowledge_base, base_of(request))

    @app.get(
        "/agents/tasks",
        description="The tasks other agents started here: caller, state and cost.",
    )
    def agent_tasks(knowledge_base: str | None = None, limit: int = 50) -> dict:
        return a2a_tasks.recent(services, knowledge_base, limit)

    @app.get("/agents/questions", description="Questions remote agents are waiting on you for.")
    def agent_questions(knowledge_base: str | None = None) -> dict:
        return {"questions": a2a_sources.questions(services, knowledge_base)}

    @app.post(
        "/agents/questions/{question_id}",
        description=(
            "Answer a remote agent's question. 409 AGENT_INPUT_REQUIRED or 424 "
            "AGENT_AUTH_REQUIRED when it asks again."
        ),
    )
    def answer_agent(question_id: str, body: ReplyBody, knowledge_base: str | None = None) -> dict:
        return a2a_sources.reply(services, question_id, body.answer, knowledge_base)

    @app.post("/agents", description="Add an A2A agent this knowledge base may ask.")
    def add_agent(body: AddAgentBody, knowledge_base: str | None = None) -> dict:
        return a2a_sources.add(services, knowledge_base=knowledge_base, **body.model_dump())

    @app.get("/agents/{name}", description="One agent: its card and what the checks found.")
    def describe_agent(name: str, knowledge_base: str | None = None) -> dict:
        return a2a_sources.review(services, name, None, knowledge_base)

    @app.delete("/agents/{name}", description="Stop asking an agent and drop what was kept.")
    def remove_agent(name: str, knowledge_base: str | None = None) -> dict:
        return a2a_sources.remove(services, name, remove_source, knowledge_base)

    @app.post(
        "/agents/{name}/review",
        description="Decide on a card held for review: approve, reject or recheck.",
    )
    def review_agent(name: str, body: ReviewBody, knowledge_base: str | None = None) -> dict:
        return a2a_sources.review(services, name, body.decision, knowledge_base)

    @app.post(
        "/agents/{name}/ask",
        description=(
            "Ask one agent directly. 409 AGENT_INPUT_REQUIRED when it needs more, 424 "
            "AGENT_AUTH_REQUIRED when it needs you to sign in; both carry agent_question."
        ),
    )
    def ask_agent(name: str, body: AskBody, knowledge_base: str | None = None) -> dict:
        return a2a_sources.ask(services, name, body.question, knowledge_base)
