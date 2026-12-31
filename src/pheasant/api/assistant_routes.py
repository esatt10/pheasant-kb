from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, model_validator

from pheasant import stage_clock
from pheasant.api.artifact_routes import channel as artifact_channel
from pheasant.assistant import after_answer
from pheasant.assistant.workflows import step_payload
from pheasant.connections import environment as connection_environment
from pheasant.extensions import take_search_filters
from pheasant.services import answer_late, answer_resume
from pheasant.services import assistant as assistant_service

logger = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    question: str
    session_id: str | None = None
    mode: str = "hybrid"
    max_results: int | None = None
    source_name: str | None = None
    source_types: list[str] | None = None
    exclude_source_types: list[str] | None = None
    principal: str | None = None
    principal_groups: list[str] = []
    workflow: str | None = None
    options: dict | None = None
    artifact_policy: dict | str | None = None
    artifacts: str | bool | None = None
    live: str | None = None
    history: list[dict[str, Any]] = []
    depth: str | None = None
    visual: str | None = None
    path_prefix: str | None = None
    exclude_documents: list[str] | None = None
    current_document: str | None = None
    current_directory: str | None = None
    intent: str | None = None
    source_names: list[str] | None = None
    answer_id: str | None = None
    save: bool | None = None
    conversation_id: str | None = None
    model: str | None = None
    decision_model: str | None = None
    model_routing: dict[str, Any] | None = None
    attachments: list[str] | None = None
    web: str | bool | None = None
    reuse: str | None = None
    knowledge_bases: list[str] | None = None
    composition_v1: bool = False
    include_sponsors: bool | None = None
    as_of: str | None = None
    filters: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _extension_filters(cls, data: Any) -> Any:
        return take_search_filters(data)

    def service_request(self, channel: str = "api") -> assistant_service.AnswerRequest:
        return assistant_service.AnswerRequest(
            question=self.question,
            answer_id=self.answer_id,
            mode=self.mode,
            max_results=self.max_results,
            source_name=self.source_name,
            source_types=self.source_types,
            exclude_source_types=self.exclude_source_types,
            principal=self.principal,
            principal_groups=self.principal_groups,
            workflow=self.workflow,
            options=self.options,
            memory=self.artifact_policy,
            artifacts=self.artifacts,
            live=self.live,
            history=list(self.history or []),
            depth=self.depth,
            visual=self.visual,
            path_prefix=self.path_prefix,
            exclude_documents=self.exclude_documents,
            current_document=self.current_document,
            current_directory=self.current_directory,
            intent=self.intent,
            source_names=self.source_names,
            save=self.save,
            conversation_id=self.conversation_id,
            channel=channel,
            model=self.model,
            decision_model=self.decision_model,
            model_routing=self.model_routing,
            attachments=self.attachments,
            web=self.web,
            reuse=self.reuse,
            knowledge_bases=self.knowledge_bases,
            composition_v1=self.composition_v1,
            include_sponsors=self.include_sponsors,
            as_of=self.as_of,
            filters=self.filters,
        )


class AttachedDocument(BaseModel):
    relative_path: str
    text: str
    idempotency_key: str | None = None
    metadata: dict | None = None


class AttachRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Files to ask about: ``text`` base64 (or utf-8) per ``content_encoding``."
            )
        }
    )

    documents: list[AttachedDocument]
    content_encoding: str = "base64"
    knowledge_base: str | None = None


class ConfirmRequest(ChatRequest):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "The question asked with attachments, and the receipt ids its answer cited."
            )
        }
    )

    cited: list[str] | None = None


class VisualRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Draw `request` from named passages (`node_ids`) or from a search for it."
            )
        }
    )

    request: str
    node_ids: list[str] = []
    kind: str | None = None
    session_id: str | None = None
    source_name: str | None = None
    principal: str | None = None
    principal_groups: list[str] = []
    conversation_id: str | None = None


class AssessRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Judge `passages` (and optionally `answer`) for `question` — your own evidence."
            )
        }
    )

    question: str
    passages: list[Any]
    intent: str | None = None
    answer: str | None = None
    relevance: bool = True


class VoiceSessionRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "Start one dictation. ``session_id`` is a pasted key's opaque handle."
        }
    )

    session_id: str | None = None


def register_assistant_routes(
    app: FastAPI,
    *,
    services: Any,
    session_keys: Callable[[], Any],
    stream_rows: Any,
) -> None:
    from pheasant.api.app import observed, record_retrieval

    @app.post(
        "/assistant/chat",
        description=(
            "Transport adapter. The operation is `services.assistant.answer`.\n"
            "\n"
            "What stays here is HTTP's: the session key a browser pasted, which MCP\n"
            "has no session to hold."
        ),
    )
    async def assistant_chat(req: ChatRequest, request: Request) -> dict:
        import asyncio
        from contextvars import copy_context

        handler_started = time.perf_counter()
        answer_request = req.service_request(artifact_channel(request))
        assistant_service.admit(services, answer_request)
        permit = await assistant_service.acquire_waiting(services, answer_request)
        budget = assistant_service.create_request_budget(services, answer_request)
        credential = session_keys().get(req.session_id)
        environ = connection_environment()

        def run_answer() -> dict[str, Any]:
            worker_started = time.perf_counter()
            with after_answer.bound(after_answer.After()):
                result = assistant_service.answer(
                    services,
                    answer_request,
                    credential=credential,
                    env=environ,
                    permit=permit,
                    request_budget=budget,
                )
            result["executor_wait_ms"] = (worker_started - handler_started) * 1000
            return result

        worker_context = copy_context()
        loop = asyncio.get_running_loop()
        try:
            future = loop.run_in_executor(None, worker_context.run, run_answer)
        except Exception:
            permit.release()
            raise
        future.add_done_callback(lambda _future: permit.release())
        answer = await asyncio.shield(future)
        received = getattr(request.state, "server_received_monotonic", None)
        answer["server_queue_wait_ms"] = (
            max(0.0, (handler_started - received) * 1000) if received is not None else None
        )
        answer["server_observed_ms"] = (
            max(0.0, (time.perf_counter() - received) * 1000) if received is not None else None
        )
        record_retrieval(
            request,
            query=req.question,
            payload=answer,
            criteria={"mode": req.mode, "workflow": req.workflow} if req.mode else None,
            answer=str(answer.get("answer") or "") or None,
        )
        return answer

    @app.post(
        "/assistant/attachments",
        description="Add files to ask about. The operation is `services.attachments.add`.",
    )
    def assistant_attach(req: AttachRequest) -> dict:
        from pheasant.services import attachments
        from pheasant.services import ingestion as ingestion_service

        items = [
            ingestion_service.SubmissionItem(
                relative_path=entry.relative_path,
                content=ingestion_service.decode_submission_content(
                    entry.text, req.content_encoding
                ),
                idempotency_key=entry.idempotency_key,
                metadata=entry.metadata or {},
            )
            for entry in req.documents
        ]
        return attachments.add(services, items, req.knowledge_base)

    @app.post(
        "/assistant/attachments/confirm",
        description=(
            "Whether an answer read before indexing stands, now that it is indexed.\n"
            "\n"
            "`services.attachments.confirm`: ``pending`` (no search) until every\n"
            "attachment is indexed, then ``confirmed`` or ``updated`` with a new answer."
        ),
    )
    def assistant_confirm(req: ConfirmRequest, request: Request) -> dict:
        from pheasant.services import attachments

        answer_request = req.service_request(artifact_channel(request))
        credential = session_keys().get(req.session_id)
        environ = connection_environment()
        return attachments.confirm(
            services,
            answer_request,
            req.cited,
            ask=lambda again: assistant_service.answer(
                services, again, credential=credential, env=environ
            ),
        )

    @app.post(
        "/assistant/chat/stream",
        description=(
            "The same answer as ``/assistant/chat``, with progress as it happens.\n"
            "\n"
            "Server-sent events: a ``step`` when each workflow stage finishes,\n"
            "optional provisional ``draft`` text during generation, then a single\n"
            "verified ``answer`` (or ``error``). The agent loop can take a while, and a\n"
            'client that shows "planning… retrieved 35 passages… grading" is\n'
            "waiting rather than wondering. The answer runs in a worker thread;\n"
            "completed LangGraph steps wake the SSE coroutine on the event loop.\n"
            "The async generator holds no anyio thread-pool token while waiting,\n"
            "and there is no polling delay before the final answer event."
        ),
    )
    async def assistant_chat_stream(req: ChatRequest, request: Request):
        import asyncio
        import json as json_module
        import threading
        from contextvars import copy_context

        from starlette.responses import StreamingResponse

        answer_request = req.service_request(artifact_channel(request))
        answer_resume.check_answer_id(req.answer_id)
        assistant_service.admit(services, answer_request)
        permit = await assistant_service.acquire_waiting(services, answer_request)
        budget = assistant_service.create_request_budget(services, answer_request)

        loop = asyncio.get_running_loop()
        events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        recorder: answer_resume.AnswerRecorder | None = None
        disconnected = threading.Event()

        def emit(event: dict[str, Any] | None) -> None:
            if recorder is not None:
                _record(recorder, event)
            if event is not None and event.get("type") == "visual":
                event = {key: value for key, value in event.items() if key != "answer"}
            if event is not None and event.get("type") == "conflicts":
                event = {key: value for key, value in event.items() if key != "whole"}
            try:
                loop.call_soon_threadsafe(events.put_nowait, event)
            except RuntimeError:
                disconnected.set()

        credential = session_keys().get(req.session_id)
        environ = connection_environment()
        parent_event = observed(request)
        if parent_event is not None:
            parent_event.attributes["stream"] = True
        if parent_event is not None and not parent_event.session_id and req.conversation_id:
            parent_event.session_id = str(req.conversation_id)[:200]
        answer_started = time.perf_counter()
        received = getattr(request.state, "server_received_monotonic", None)
        server_queue_wait_ms = (
            max(0.0, (time.perf_counter() - received) * 1000) if received is not None else None
        )

        def run() -> None:
            nonlocal recorder
            answer_row = stream_rows.open(parent_event, "/assistant/chat/stream")
            steps: list[dict[str, Any]] = []
            after = after_answer.After(
                on_passages=lambda found: emit({"type": "passages", **found})
            )

            def on_draft(delta: str) -> None:
                stage_clock.mark(stage_clock.FIRST_WORDS)
                emit({"type": "draft", "delta": delta})

            def on_step(step: Any) -> None:
                payload = step_payload(step)
                steps.append(payload)
                emit({"type": "step", **payload})

            try:
                with stream_rows.observing(answer_row):
                    if answer_row is not None:
                        answer_row.query_text = req.question
                    try:
                        recorder = answer_resume.start(services, req.answer_id, _principal(request))
                        worker_started = time.perf_counter()
                        with after_answer.bound(after):
                            answer = assistant_service.answer(
                                services,
                                answer_request,
                                credential=credential,
                                env=environ,
                                defer_visual=True,
                                permit=permit,
                                request_budget=budget,
                                on_step=on_step,
                                on_draft=on_draft,
                            )
                        answer["executor_wait_ms"] = (worker_started - answer_started) * 1000
                        answer["server_queue_wait_ms"] = server_queue_wait_ms
                        answer["server_observed_ms"] = (
                            (time.perf_counter() - received) * 1000 if received else None
                        )
                        if req.conversation_id:
                            answer.setdefault("conversation_id", req.conversation_id)
                        stream_rows.answered(answer_row, req, answer)
                        emit({"type": "answer", "answer": answer})
                    except Exception:
                        if answer_row is not None:
                            answer_row.attributes.setdefault("steps", steps[-50:])
                        raise
                    finally:
                        if answer_row is not None and disconnected.is_set():
                            answer_row.attributes["client_disconnected"] = True
                if (answer.get("visual") or {}).get("status") == "pending":
                    visual = stream_rows.visual(
                        parent_event,
                        req,
                        answer,
                        lambda: assistant_service.render_visual(
                            services, answer, credential=credential, env=environ
                        ),
                    )
                    emit(
                        {
                            "type": "visual",
                            "visual": visual,
                            "steps": answer["steps"],
                            "answer": {**answer, "visual": visual},
                        }
                    )
                    answer = {**answer, "visual": visual}
                permit.release()
                if (told := answer_late.result(after.running)) is not None:
                    emit({"type": "conflicts", **told, "whole": answer_late.merged(answer, told)})
            except Exception as exc:
                logger.exception("streaming chat failed")
                emit({"type": "error", "error": str(exc)})
            finally:
                permit.release()
                emit(None)

        worker_context = copy_context()
        worker = threading.Thread(
            target=worker_context.run,
            args=(run,),
            name="pheasant-chat-stream",
            daemon=True,
        )
        try:
            worker.start()
        except Exception:
            permit.release()
            raise

        async def publish():
            while True:
                item = await events.get()
                if item is None:
                    return
                yield f"data: {json_module.dumps(item)}\n\n"

        return StreamingResponse(
            publish(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get(
        "/assistant/chat/answers/{answer_id}",
        description=(
            "A streamed answer collected after its connection dropped.\n"
            "\n"
            "Transport adapter over `services.answer_resume.read`, and HTTP only:\n"
            "it is the stream's other half, and MCP has no stream to lose."
        ),
    )
    def assistant_chat_answer(answer_id: str, request: Request) -> dict:
        collected = answer_resume.read(services, answer_id, _principal(request))
        event = observed(request)
        if event is not None:
            event.attributes["resumed_answer_id"] = answer_id
            answer = collected.get("answer") or {}
            conversation = answer.get("conversation_id") or (answer.get("trace") or {}).get(
                "conversation_id"
            )
            if conversation and (
                not event.session_id or str(event.session_id).startswith("trace:")
            ):
                event.session_id = str(conversation)[:200]
        return collected

    @app.get(
        "/assistant/answers/{run_id}/checks",
        description=(
            "What an answer's late checks found, by its receipt's `run_id`: which cited "
            "passages disagree and, after a rewrite, the second judgement. Only the person "
            "who asked can read it, for an hour. `wait` holds the call up to 20 seconds."
        ),
    )
    def assistant_answer_checks(run_id: str, wait: float = 0.0) -> dict:
        return answer_late.read(services, run_id, wait)

    @app.post(
        "/assistant/visual",
        description="Transport adapter. The operation is `services.assistant.visualize`.",
    )
    def assistant_visual(req: VisualRequest) -> dict:
        return assistant_service.visualize(
            services,
            assistant_service.VisualRequest(
                request=req.request,
                node_ids=list(req.node_ids or []),
                kind=req.kind,
                source_name=req.source_name,
                principal=req.principal,
                principal_groups=req.principal_groups,
                conversation_id=req.conversation_id,
            ),
            credential=session_keys().get(req.session_id),
            env=connection_environment(),
        )

    @app.post(
        "/assistant/assess",
        description="Transport adapter. The operation is `services.assistant.assess_evidence`.",
    )
    def assistant_assess(req: AssessRequest) -> dict:
        return assistant_service.assess_evidence(
            services,
            assistant_service.AssessRequest(
                question=req.question,
                passages=req.passages,
                intent=req.intent,
                answer=req.answer,
                relevance=req.relevance,
            ),
            env=connection_environment(),
        )

    @app.get(
        "/assistant/voice",
        description=(
            "Whether the composer may offer dictation. The operation is\n"
            "`services.voice.voice_status`.\n"
            "\n"
            "HTTP only, on purpose: dictation is for a person's microphone, and an\n"
            "agent sends its question as text through ``ask_knowledge_base``."
        ),
    )
    def assistant_voice(session_id: str | None = None) -> dict:
        from pheasant.services import voice as voice_service

        return voice_service.voice_status(
            services, credential=session_keys().get(session_id), env=connection_environment()
        )

    @app.post(
        "/assistant/voice/session",
        description=(
            "A short-lived secret for one live transcription session.\n"
            "\n"
            "The operation is `services.voice.start_voice_session`; HTTP only, like\n"
            "``GET /assistant/voice``. The browser streams its microphone straight\n"
            "to the transcriber with this secret — the region's key never leaves\n"
            "the process and no audio passes through it. ``no-store``: a secret\n"
            "that a cache kept would outlive the dictation it was minted for."
        ),
    )
    def assistant_voice_session(req: VoiceSessionRequest) -> Response:
        import json as json_module

        from pheasant.services import voice as voice_service

        minted = voice_service.start_voice_session(
            services, credential=session_keys().get(req.session_id), env=connection_environment()
        )
        return Response(
            content=json_module.dumps(minted),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    from pheasant.services.voice_relay import RelayGate

    relay_gate = RelayGate()

    @app.websocket("/api/assistant/voice/relay")
    @app.websocket("/assistant/voice/relay")
    async def assistant_voice_relay(websocket: WebSocket) -> None:
        from starlette.concurrency import run_in_threadpool
        from starlette.websockets import WebSocketDisconnect

        from pheasant.services import voice as voice_service
        from pheasant.services import voice_relay

        ticket = voice_service.relay_ticket(websocket.headers.get("sec-websocket-protocol", ""))
        target = await run_in_threadpool(
            voice_service.open_relay, services, ticket, env=connection_environment()
        )
        if target is None:
            voice_relay.count("refused")
            await websocket.close(code=voice_relay.CLOSE_POLICY)
            return
        settings = services.config.assistant.voice
        if not relay_gate.acquire(int(settings.max_relay_sessions)):
            voice_relay.count("busy")
            await websocket.close(code=voice_relay.CLOSE_TRY_AGAIN)
            return

        async def receive() -> str | bytes | None:
            try:
                message = await websocket.receive()
            except (WebSocketDisconnect, RuntimeError):
                return None
            if message.get("type") == "websocket.disconnect":
                return None
            if message.get("text") is not None:
                return str(message["text"])
            if message.get("bytes") is not None:
                return bytes(message["bytes"])
            return ""

        async def send(frame: str | bytes) -> None:
            if isinstance(frame, bytes):
                await websocket.send_bytes(frame)
            else:
                await websocket.send_text(frame)

        async def close(code: int, reason: str) -> None:
            await websocket.close(code=code, reason=reason or None)

        try:
            await voice_relay.run(
                voice_relay.BrowserSide(
                    accept=lambda: websocket.accept(subprotocol="realtime"),
                    receive=receive,
                    send=send,
                    close=close,
                ),
                target,
            )
        finally:
            relay_gate.release()

    @app.get(
        "/assistant/apps/knowledge-view",
        description=(
            "The MCP App view, for the UI to host exactly as an MCP host would.\n"
            "\n"
            "One renderer for agents and people: the chat panel loads this into a\n"
            "sandboxed iframe and speaks the host half of the MCP Apps protocol.\n"
            "Served with a ``sandbox`` CSP so that opening it directly still runs\n"
            "it in an opaque origin, never in the API's."
        ),
    )
    def knowledge_view() -> Response:
        from pheasant.mcp_server.assistant_tools import app_html

        return Response(
            content=app_html(),
            media_type="text/html",
            headers={
                "Content-Security-Policy": "sandbox allow-scripts; default-src 'none'; "
                "script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-cache",
            },
        )

    @app.get(
        "/media",
        description=(
            "An indexed image's bytes. The operation is `services.media.get_media`.\n"
            "\n"
            "Served inline with ``nosniff`` and a restrictive CSP: the type comes\n"
            "from the extension pheasant indexed (raster formats only, never SVG),\n"
            "and a browser must not be talked into reading it as anything else.\n"
            "Content-addressed, so it is safe to cache for as long as it exists."
        ),
    )
    def media(node_id: str, principal: str | None = None) -> Response:
        from pheasant.services.media import MediaRequest, get_media

        found = get_media(services, MediaRequest(node_id=node_id, principal=principal))
        return Response(
            content=found["content"],
            media_type=found["mime_type"],
            headers={
                "Content-Disposition": "inline",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "private, max-age=86400",
                "ETag": f'"{found["sha256"]}"',
            },
        )


def _principal(request: Request) -> str | None:
    return getattr(getattr(request.state, "identity", None), "principal", None)


def _record(recorder: answer_resume.AnswerRecorder, event: dict[str, Any] | None) -> None:
    if event is None:
        recorder.finish()
    elif event["type"] == "step":
        recorder.step({key: value for key, value in event.items() if key != "type"})
    elif event["type"] == "answer":
        recorder.answered(event["answer"])
    elif event["type"] == "visual":
        recorder.visual(event["answer"])
    elif event["type"] == "conflicts":
        recorder.visual(event["whole"])
    elif event["type"] == "error":
        recorder.failed(str(event.get("error")))
