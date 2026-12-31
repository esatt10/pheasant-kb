from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from pheasant.mcp_server.descriptions import TOOLS

try:
    from mcp.server.mcpserver import Context
except ImportError:
    Context = Any

logger = logging.getLogger(__name__)

ACTIONS = (
    "status",
    "publish",
    "unpublish",
    "tasks",
    "add",
    "remove",
    "review",
    "ask",
    "reply",
)
KEY = "agent_question"
MODERN = "2026-07-28"
MAX_ROUNDS = 5


class AgentTools:
    services: Any
    config: Any
    _remove_source: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def agents(  # noqa: PLR0911, PLR0913 - one branch per action, one argument per field
        self,
        knowledge_base: str,
        action: str = "status",
        name: str | None = None,
        address: str | None = None,
        question: str | None = None,
        question_id: str | None = None,
        answer: str | None = None,
        decision: str | None = None,
        options: dict | None = None,
    ) -> dict:
        from pheasant.services import a2a_publish, a2a_sources, a2a_tasks
        from pheasant.services.errors import InvalidRequest

        self._require_knowledge_base(knowledge_base)
        context, kb = self.services, knowledge_base
        given = dict(options or {})
        base = a2a_publish.configured_base(context)
        if action not in ACTIONS:
            raise InvalidRequest(f"action is one of {', '.join(ACTIONS)}")
        if action == "status":
            return {
                "published": a2a_publish.status(context, kb, base),
                "agents": a2a_sources.listed(context, kb),
                "questions": a2a_sources.questions(context, kb),
            }
        if action == "publish":
            fields = ("name", "description", "tags", "examples")
            _known(given, fields)
            a2a_publish.publish(context, kb, **{**given, **({"name": name} if name else {})})
            return a2a_publish.status(context, kb, base)
        if action == "unpublish":
            a2a_publish.unpublish(context, kb)
            return a2a_publish.status(context, kb, base)
        if action == "tasks":
            return a2a_tasks.recent(context, kb, int(given.get("limit") or 50))
        if action == "reply":
            if not question_id or not answer:
                raise InvalidRequest("action reply needs question_id and answer")
            return a2a_sources.reply(context, question_id, answer, kb)
        if not name:
            raise InvalidRequest(f"action {action} needs name")
        if action == "add":
            _known(given, ("key", "connection", "description", "mode", "options"))
            return a2a_sources.add(
                context, name=name, address=str(address or ""), knowledge_base=kb, **given
            )
        if action == "remove":
            return a2a_sources.remove(context, name, self._remove_source, kb)
        if action == "review":
            return a2a_sources.review(context, name, decision, kb)
        if not question:
            raise InvalidRequest("action ask needs question")
        return a2a_sources.ask(context, name, question, kb)


def _known(given: dict[str, Any], names: tuple[str, ...]) -> None:
    from pheasant.services.errors import InvalidRequest

    unknown = sorted(set(given) - set(names))
    if unknown:
        raise InvalidRequest(f"unknown option(s) {', '.join(unknown)}; known: {', '.join(names)}")


def _can_ask(ctx: Any) -> bool:
    try:
        capabilities = ctx.client_capabilities
        elicitation = getattr(capabilities, "elicitation", None)
    except Exception:  # noqa: BLE001 - outside a request there is nobody to ask
        return False
    if elicitation is None:
        return False
    return elicitation.form is not None or getattr(elicitation, "url", None) is None


def _request(question: dict[str, Any]) -> Any:
    from mcp.server.elicitation import render_elicitation_schema
    from mcp_types import ElicitRequest, ElicitRequestFormParams

    return ElicitRequest(
        params=ElicitRequestFormParams(
            message=_words(question), requested_schema=render_elicitation_schema(_schema())
        )
    )


def _schema() -> Any:
    from pydantic import BaseModel, Field

    class AgentAnswer(BaseModel):
        answer: str = Field(description="Your answer to the agent")

    return AgentAnswer


def _words(question: dict[str, Any]) -> str:
    if question["kind"] == "auth_required":
        return (
            f"{question['agent']} needs you to sign in: {question['question']}\n"
            "Do not type a password here. Answer 'done' once you have signed in."
        )
    return f"{question['agent']} asks: {question['question']}"


def _elicit(ctx: Any, question: dict[str, Any]) -> str | None:
    import anyio.from_thread

    try:
        outcome = anyio.from_thread.run(ctx.elicit, _words(question), _schema())
    except Exception as exc:  # noqa: BLE001 - the question is in the result instead
        logger.debug("could not elicit: %s", exc)
        return None
    if outcome.action != "accept":
        return None
    return str(outcome.data.answer).strip() or None


def telling(ctx: Any) -> Callable[[dict[str, Any]], None] | None:
    if ctx is None:
        return None

    def tell(found: dict[str, Any]) -> None:
        import anyio.from_thread

        names = [str(one.get("title") or one.get("relative_path")) for one in found["passages"]]
        said = f"{found['found']} passages found: {', '.join(names)}"
        try:
            anyio.from_thread.run(ctx.report_progress, 1, 2, said)
        except Exception as exc:  # noqa: BLE001 - progress never costs the answer
            logger.debug("could not report progress: %s", exc)

    return tell


def _returned(ctx: Any) -> tuple[str | None, str | None, bool]:
    try:
        responses, state = ctx.input_responses, ctx.request_state
    except Exception:  # noqa: BLE001 - no request, no answer
        return None, None, False
    held = (responses or {}).get(KEY) if responses else None
    if held is None or not state:
        return None, None, False
    content = getattr(held, "content", None) or {}
    if getattr(held, "action", None) != "accept" or not content.get("answer"):
        return None, None, True
    return str(state), str(content["answer"]), False


def with_questions(
    ctx: Any,
    run: Callable[[], dict],
    reply: Callable[[str, str], Any],
    questions: Callable[[dict], list[dict[str, Any]]],
) -> Any:
    from pheasant.services.a2a_errors import AgentInputRequired

    question_id, answer, declined = _returned(ctx)
    if question_id and answer:
        try:
            reply(question_id, answer)
        except AgentInputRequired:
            logger.debug("the agent asked again")
    for _ in range(MAX_ROUNDS):
        result = run()
        waiting = [q for q in questions(result) if q.get("id")]
        if not waiting or declined or not _can_ask(ctx):
            return result
        asked = waiting[0]
        if str(getattr(ctx, "protocol_version", None) or "") >= MODERN:
            from mcp_types import InputRequiredResult

            return InputRequiredResult(
                input_requests={KEY: _request(asked)}, request_state=str(asked["id"])
            )
        said = _elicit(ctx, asked)
        if said is None:
            return result
        try:
            reply(str(asked["id"]), said)
        except AgentInputRequired:
            continue
    return result


def in_answer(payload: dict[str, Any]) -> list[dict[str, Any]]:
    live = payload.get("live") if isinstance(payload, dict) else None
    return list((live or {}).get("questions") or [])


def register_agent_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    def agents(  # noqa: PLR0913 - one argument per field
        knowledge_base: str,
        action: str = "status",
        name: str | None = None,
        address: str | None = None,
        question: str | None = None,
        question_id: str | None = None,
        answer: str | None = None,
        decision: str | None = None,
        options: dict | None = None,
        ctx: Context = None,
    ) -> dict:
        from pheasant.services.a2a_errors import AgentInputRequired

        def run() -> dict:
            try:
                return tools.agents(
                    knowledge_base,
                    action,
                    name,
                    address,
                    question,
                    question_id,
                    answer,
                    decision,
                    options,
                )
            except AgentInputRequired as exc:
                return exc.as_dict()

        if action not in ("ask", "reply"):
            return run()
        return with_questions(
            ctx,
            run,
            lambda found, said: tools.agents(
                knowledge_base, "reply", question_id=found, answer=said
            ),
            lambda result: [result["agent_question"]] if result.get("agent_question") else [],
        )

    mcp.tool(description=TOOLS["agents"])(anticipated(agents))
