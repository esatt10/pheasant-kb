"""The rows of a streamed answer: one for the answer, one for its diagram.

``POST /assistant/chat/stream`` returns its response object at once and
produces the answer on a worker thread afterwards, so the request's own row is
handed to the buffer long before there is anything to say about the answer.
The answer used to get a child row written *after* it finished, which meant a
failed answer left no row at all, a diagram drawn after it was never traced,
and nothing it called was counted onto it.

Now each is a child of the request in its trace, open for exactly the work it
describes (``telemetry/job_rows.observing``): the meter counts the answer, its
models and cost onto it, an exception marks it ``error`` with the steps it got
through, and a reader who left mid-stream is ``client_disconnected``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any

from pheasant.telemetry.interactions import InteractionBuffer, InteractionEvent, child_event
from pheasant.telemetry.job_rows import observing

logger = logging.getLogger(__name__)


class StreamRows:
    """Opens and fills a streamed answer's rows in ``buffer``; inert without one."""

    def __init__(
        self,
        buffer: InteractionBuffer | None,
        record_retrieval: Callable[..., Any],
    ) -> None:
        self.buffer = buffer
        self.record_retrieval = record_retrieval

    def open(self, parent: InteractionEvent | None, operation: str) -> InteractionEvent | None:
        if parent is None or self.buffer is None:
            return None
        try:
            return child_event(parent, operation)
        except Exception:  # noqa: BLE001 - observation must never fail a stream
            logger.debug("could not open a streamed answer's row", exc_info=True)
            return None

    def observing(self, event: InteractionEvent | None) -> Any:
        """The block runs as ``event``'s call; a no-op when nothing observes."""

        if event is None:
            return nullcontext()
        return observing(event, self.buffer)

    def answered(self, event: InteractionEvent | None, req: Any, answer: dict[str, Any]) -> None:
        """What the answer was: its retrieval, models, route and steps."""

        if event is None:
            return
        try:
            self.record_retrieval(
                None,
                query=req.question,
                payload=answer,
                criteria={"workflow": req.workflow} if req.workflow else None,
                answer=str(answer.get("answer") or "") or None,
                event=event,
            )
            from pheasant.services import usage_traces

            usage_traces.annotate_answer(req, answer, event=event)
        except Exception:  # noqa: BLE001 - an observation must never fail a stream
            logger.debug("could not observe a streamed answer", exc_info=True)

    def visual(
        self,
        parent: InteractionEvent | None,
        req: Any,
        answer: dict[str, Any],
        draw: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        """Draw the deferred diagram as its own row (``/assistant/chat/stream:visual``)."""

        event = self.open(parent, "/assistant/chat/stream:visual")
        if event is None:
            return draw()
        from pheasant.services import usage_traces

        request = _VisualAsked(req)
        with observing(event, self.buffer):
            event.attributes["kind"] = "action"
            with usage_traces.visual_trace(request) as trace:
                visual = draw()
            try:
                usage_traces.annotate_visual(request, {**answer, "visual": visual}, trace)
            except Exception:  # noqa: BLE001
                logger.debug("could not observe a streamed diagram", exc_info=True)
        return visual


class _VisualAsked:
    """A chat question, read as the diagram request it led to."""

    def __init__(self, req: Any) -> None:
        self.request = str(getattr(req, "question", "") or "")
        self.conversation_id = getattr(req, "conversation_id", None)
        self.kind = getattr(req, "visual", None)
        self.node_ids: list[str] = []
