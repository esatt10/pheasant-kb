from __future__ import annotations

from pheasant.services.errors import ServiceError


class A2ANotPublishable(ServiceError):
    status, code = 409, "A2A_NOT_PUBLISHABLE"


class A2AOff(ServiceError):
    status, code = 409, "A2A_OFF"

    def __init__(self) -> None:
        super().__init__("Agent to agent is off on this region (server.a2a.enabled)")


class AgentCardUnavailable(ServiceError):
    status, code, retryable = 502, "AGENT_CARD_UNAVAILABLE", True


class AgentCardQuarantined(ServiceError):
    status, code = 409, "AGENT_CARD_QUARANTINED"

    def __init__(self, name: str, reasons: list[str]) -> None:
        shown = "; ".join(reasons[:4]) or "it did not pass the checks"
        super().__init__(f"The card of {name} is held for review: {shown}")


class AgentInputRequired(ServiceError):
    status, code = 409, "AGENT_INPUT_REQUIRED"

    def __init__(self, question: dict[str, object]) -> None:
        super().__init__(f"{question.get('agent')} asks: {question.get('question')}")
        self.question = question

    def as_dict(self) -> dict[str, object]:
        return {**super().as_dict(), "agent_question": self.question}


class AgentAuthRequired(AgentInputRequired):
    status, code = 424, "AGENT_AUTH_REQUIRED"


class AgentQuestionNotFound(ServiceError):
    status, code = 404, "UNKNOWN_AGENT_QUESTION"

    def __init__(self, question_id: str) -> None:
        super().__init__(f"No question from an agent is waiting under {question_id}")
