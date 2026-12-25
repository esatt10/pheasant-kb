from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

V1 = "1.0"
V03 = "0.3"
VERSIONS = (V1, V03)
VERSION_HEADER = "a2a-version"
JSONRPC = "JSONRPC"
REST = "HTTP+JSON"
BINDINGS = (JSONRPC, REST)
REST_MEDIA = "application/a2a+json"
ERROR_INFO = "type.googleapis.com/google.rpc.ErrorInfo"
BAD_REQUEST = "type.googleapis.com/google.rpc.BadRequest"
DOMAIN = "a2a-protocol.org"

SUBMITTED = "TASK_STATE_SUBMITTED"
WORKING = "TASK_STATE_WORKING"
COMPLETED = "TASK_STATE_COMPLETED"
FAILED = "TASK_STATE_FAILED"
CANCELED = "TASK_STATE_CANCELED"
INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
REJECTED = "TASK_STATE_REJECTED"
AUTH_REQUIRED = "TASK_STATE_AUTH_REQUIRED"
TERMINAL = frozenset({COMPLETED, FAILED, CANCELED, REJECTED})
INTERRUPTED = frozenset({INPUT_REQUIRED, AUTH_REQUIRED})
STATES = (
    SUBMITTED,
    WORKING,
    COMPLETED,
    FAILED,
    CANCELED,
    INPUT_REQUIRED,
    REJECTED,
    AUTH_REQUIRED,
)

SEND = "SendMessage"
STREAM = "SendStreamingMessage"
GET_TASK = "GetTask"
LIST_TASKS = "ListTasks"
CANCEL = "CancelTask"
SUBSCRIBE = "SubscribeToTask"
PUSH_CREATE = "CreateTaskPushNotificationConfig"
PUSH_GET = "GetTaskPushNotificationConfig"
PUSH_LIST = "ListTaskPushNotificationConfigs"
PUSH_DELETE = "DeleteTaskPushNotificationConfig"
EXTENDED_CARD = "GetExtendedAgentCard"
OPERATIONS = (
    SEND,
    STREAM,
    GET_TASK,
    LIST_TASKS,
    CANCEL,
    SUBSCRIBE,
    PUSH_CREATE,
    PUSH_GET,
    PUSH_LIST,
    PUSH_DELETE,
    EXTENDED_CARD,
)
STREAMING = frozenset({STREAM, SUBSCRIBE})
METHODS_03 = {
    "message/send": SEND,
    "message/stream": STREAM,
    "tasks/get": GET_TASK,
    "tasks/cancel": CANCEL,
    "tasks/resubscribe": SUBSCRIBE,
    "tasks/pushNotificationConfig/set": PUSH_CREATE,
    "tasks/pushNotificationConfig/get": PUSH_GET,
    "tasks/pushNotificationConfig/list": PUSH_LIST,
    "tasks/pushNotificationConfig/delete": PUSH_DELETE,
    "agent/getAuthenticatedExtendedCard": EXTENDED_CARD,
}

_ID = re.compile(r"[\x21-\x7e]{1,256}")
MAX_PARTS = 64


class A2AError(ValueError):
    rpc = -32603
    http = 500
    reason = "INTERNAL_ERROR"
    grpc = "INTERNAL"

    def __init__(self, message: str, **metadata: Any) -> None:
        super().__init__(message)
        self.metadata = {key: str(value) for key, value in metadata.items() if value is not None}

    def details(self) -> list[dict[str, Any]]:
        if self.reason == "INVALID_PARAMS":
            return [
                {
                    "@type": BAD_REQUEST,
                    "fieldViolations": [
                        {"field": self.metadata.get("field", ""), "description": str(self)}
                    ],
                }
            ]
        return [
            {
                "@type": ERROR_INFO,
                "reason": self.reason,
                "domain": DOMAIN,
                "metadata": {**self.metadata, "timestamp": now()},
            }
        ]


class ParseError(A2AError):
    rpc, http, reason, grpc = -32700, 400, "PARSE_ERROR", "INVALID_ARGUMENT"


class BadRequest(A2AError):
    rpc, http, reason, grpc = -32600, 400, "INVALID_REQUEST", "INVALID_ARGUMENT"


class MethodNotFound(A2AError):
    rpc, http, reason, grpc = -32601, 404, "METHOD_NOT_FOUND", "UNIMPLEMENTED"


class InvalidParams(A2AError):
    rpc, http, reason, grpc = -32602, 400, "INVALID_PARAMS", "INVALID_ARGUMENT"


class MessageReplayed(A2AError):
    rpc, http, reason, grpc = -32602, 409, "MESSAGE_REPLAYED", "ALREADY_EXISTS"


class TaskNotFound(A2AError):
    rpc, http, reason, grpc = -32001, 404, "TASK_NOT_FOUND", "NOT_FOUND"


class TaskNotCancelable(A2AError):
    rpc, http, reason, grpc = -32002, 400, "TASK_NOT_CANCELABLE", "FAILED_PRECONDITION"


class PushNotSupported(A2AError):
    rpc, http = -32003, 400
    reason, grpc = "PUSH_NOTIFICATION_NOT_SUPPORTED", "FAILED_PRECONDITION"


class UnsupportedOperation(A2AError):
    rpc, http, reason, grpc = -32004, 400, "UNSUPPORTED_OPERATION", "FAILED_PRECONDITION"


class ContentTypeNotSupported(A2AError):
    rpc, http, reason, grpc = -32005, 400, "CONTENT_TYPE_NOT_SUPPORTED", "INVALID_ARGUMENT"


class InvalidAgentResponse(A2AError):
    rpc, http, reason, grpc = -32006, 500, "INVALID_AGENT_RESPONSE", "INTERNAL"


class VersionNotSupported(A2AError):
    rpc, http, reason, grpc = -32009, 400, "VERSION_NOT_SUPPORTED", "FAILED_PRECONDITION"


class AgentNotFound(A2AError):
    rpc, http, reason, grpc = -32600, 404, "AGENT_NOT_FOUND", "NOT_FOUND"


class CallerNotPermitted(A2AError):
    rpc, http, reason, grpc = -32600, 403, "PERMISSION_DENIED", "PERMISSION_DENIED"


class TooManyTasks(A2AError):
    rpc, http, reason, grpc = -32603, 429, "RESOURCE_EXHAUSTED", "RESOURCE_EXHAUSTED"


class InternalError(A2AError): ...


def rpc_error(error: A2AError, request_id: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": error.rpc, "message": str(error), "data": error.details()},
    }


def rest_error(error: A2AError) -> dict[str, Any]:
    return {
        "error": {
            "code": error.http,
            "status": error.grpc,
            "message": str(error),
            "details": error.details(),
        }
    }


def now() -> str:
    moment = datetime.now(UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def version_of(value: str | None) -> str:
    text = str(value or "").strip()
    if not text:
        return V03
    matched = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)?", text)
    short = f"{matched.group(1)}.{matched.group(2)}" if matched else text
    if short not in VERSIONS:
        raise VersionNotSupported(
            f"A2A {text} is not supported; use {' or '.join(VERSIONS)}",
            requested=text[:32],
            supported=",".join(VERSIONS),
        )
    return short


def text_part(text: str, media_type: str = "text/markdown") -> dict[str, Any]:
    return {"text": text, "mediaType": media_type}


def data_part(data: dict[str, Any], **metadata: Any) -> dict[str, Any]:
    part: dict[str, Any] = {"data": data, "mediaType": "application/json"}
    if metadata:
        part["metadata"] = metadata
    return part


def agent_message(text: str, *, message_id: str, task_id: str, context_id: str) -> dict[str, Any]:
    return {
        "messageId": message_id,
        "contextId": context_id,
        "taskId": task_id,
        "role": "ROLE_AGENT",
        "parts": [text_part(text, "text/plain")],
    }


@dataclass(frozen=True)
class Incoming:
    message_id: str
    text: str
    context_id: str | None = None
    task_id: str | None = None
    message: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    accepted_modes: tuple[str, ...] = ()
    history_length: int | None = None
    immediately: bool = False
    push: dict[str, Any] | None = None


def identifier(value: Any, name: str, *, required: bool = False) -> str | None:
    if value in (None, ""):
        if required:
            raise InvalidParams(f"{name} is required", field=name)
        return None
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise InvalidParams(f"{name} is 1 to 256 printable characters", field=name)
    return value


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InvalidParams(f"{name} is an object", field=name)
    return value


def history_length(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise InvalidParams("historyLength is a whole number", field="historyLength") from exc
    if isinstance(value, bool) or number < 0:
        raise InvalidParams("historyLength is 0 or more", field="historyLength")
    return number


def question_of(message: dict[str, Any]) -> str:
    parts = message.get("parts")
    if not isinstance(parts, list) or not parts:
        raise InvalidParams("message.parts holds at least one part", field="message.parts")
    if len(parts) > MAX_PARTS:
        raise InvalidParams(f"a message holds at most {MAX_PARTS} parts", field="message.parts")
    texts: list[str] = []
    for index, part in enumerate(parts):
        where = f"message.parts[{index}]"
        if not isinstance(part, dict):
            raise InvalidParams(f"{where} is an object", field=where)
        kinds = [kind for kind in ("text", "raw", "url", "data") if part.get(kind) is not None]
        if len(kinds) != 1:
            raise InvalidParams(f"{where} holds one of text, raw, url or data", field=where)
        if kinds[0] in ("raw", "url"):
            raise ContentTypeNotSupported(
                "this agent reads text and data parts; it does not take files",
                mediaType=str(part.get("mediaType") or "")[:80] or None,
            )
        if kinds[0] == "text":
            if not isinstance(part["text"], str):
                raise InvalidParams(f"{where}.text is a string", field=where)
            texts.append(part["text"])
        elif isinstance(part["data"], dict) and isinstance(part["data"].get("question"), str):
            texts.append(part["data"]["question"])
    return "\n".join(text.strip() for text in texts if text.strip()).strip()


def incoming(params: dict[str, Any]) -> Incoming:
    message = params.get("message")
    if not isinstance(message, dict):
        raise InvalidParams("message is required", field="message")
    role = message.get("role")
    if role != "ROLE_USER":
        raise InvalidParams("message.role is ROLE_USER", field="message.role")
    configuration = _mapping(params.get("configuration"), "configuration")
    modes = configuration.get("acceptedOutputModes") or []
    if not isinstance(modes, list) or not all(isinstance(mode, str) for mode in modes):
        raise InvalidParams("acceptedOutputModes is a list of media types", field="configuration")
    push = configuration.get("taskPushNotificationConfig")
    return Incoming(
        message_id=str(identifier(message.get("messageId"), "message.messageId", required=True)),
        text=question_of(message),
        context_id=identifier(message.get("contextId"), "message.contextId"),
        task_id=identifier(message.get("taskId"), "message.taskId"),
        message=message,
        metadata={
            **_mapping(params.get("metadata"), "metadata"),
            **_mapping(message.get("metadata"), "message.metadata"),
        },
        accepted_modes=tuple(modes),
        history_length=history_length(configuration.get("historyLength")),
        immediately=bool(configuration.get("returnImmediately")),
        push=_mapping(push, "taskPushNotificationConfig") if push else None,
    )


def trimmed(task: dict[str, Any], length: int | None) -> dict[str, Any]:
    found = dict(task)
    history = list(found.get("history") or [])
    if length is not None:
        history = history[-length:] if length else []
    if history:
        found["history"] = history
    else:
        found.pop("history", None)
    return found


def raw_bytes(value: Any) -> bytes:
    try:
        return base64.b64decode(str(value), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidParams("raw is base64", field="raw") from exc
