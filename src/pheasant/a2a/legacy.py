from __future__ import annotations

from typing import Any

from pheasant.a2a import protocol as p

_LOWER = {
    p.SUBMITTED: "submitted",
    p.WORKING: "working",
    p.COMPLETED: "completed",
    p.FAILED: "failed",
    p.CANCELED: "canceled",
    p.INPUT_REQUIRED: "input-required",
    p.REJECTED: "rejected",
    p.AUTH_REQUIRED: "auth-required",
}
_UPPER = {value: key for key, value in _LOWER.items()}
_UPPER["TASK_STATE_CANCELLED"] = p.CANCELED
_ROLES = {"user": "ROLE_USER", "agent": "ROLE_AGENT"}
_ROLES_BACK = {value: key for key, value in _ROLES.items()}


def state_in(value: Any) -> str:
    text = str(value or "")
    return _UPPER.get(text, text if text in p.STATES else "TASK_STATE_UNSPECIFIED")


def part_in(part: Any) -> Any:
    if not isinstance(part, dict):
        return part
    out: dict[str, Any] = {}
    if part.get("metadata") is not None:
        out["metadata"] = part["metadata"]
    if isinstance(part.get("text"), str):
        return {"text": part["text"], **out}
    if part.get("data") is not None:
        data = part["data"]
        if part.get("kind") != "data" and isinstance(data, dict) and set(data) == {"data"}:
            data = data["data"]
        return {"data": data, **out}
    file = part.get("file")
    if isinstance(file, dict):
        uri = file.get("uri") or file.get("fileWithUri")
        raw = file.get("bytes") or file.get("fileWithBytes")
        if uri:
            out["url"] = uri
        elif raw:
            out["raw"] = raw
        if file.get("name"):
            out["filename"] = file["name"]
        if file.get("mimeType"):
            out["mediaType"] = file["mimeType"]
    return out


def message_in(message: Any) -> Any:
    if not isinstance(message, dict):
        return message
    out = {key: value for key, value in message.items() if key not in ("kind", "content")}
    role = str(message.get("role") or "")
    out["role"] = _ROLES.get(role, role)
    parts = message.get("parts", message.get("content"))
    out["parts"] = [part_in(part) for part in parts] if isinstance(parts, list) else parts
    return out


def push_in(config: Any) -> Any:
    if not isinstance(config, dict):
        return config
    out = {key: config[key] for key in ("id", "url", "token") if config.get(key) is not None}
    auth = config.get("authentication")
    if isinstance(auth, dict):
        schemes = auth.get("schemes")
        out["authentication"] = {
            "scheme": schemes[0] if isinstance(schemes, list) and schemes else auth.get("scheme"),
            "credentials": auth.get("credentials"),
        }
    return out


def params_in(operation: str, params: dict[str, Any]) -> dict[str, Any]:
    if operation in (p.SEND, p.STREAM):
        out = {"message": message_in(params.get("message", params.get("request")))}
        if params.get("metadata") is not None:
            out["metadata"] = params["metadata"]
        given = params.get("configuration")
        if isinstance(given, dict):
            configuration: dict[str, Any] = {}
            for key in ("acceptedOutputModes", "historyLength"):
                if given.get(key) is not None:
                    configuration[key] = given[key]
            if given.get("blocking") is False:
                configuration["returnImmediately"] = True
            push = given.get("pushNotificationConfig", given.get("pushNotification"))
            if push:
                configuration["taskPushNotificationConfig"] = push_in(push)
            out["configuration"] = configuration
        elif given is not None:
            out["configuration"] = given
        return out
    if operation == p.PUSH_CREATE:
        held = params.get("pushNotificationConfig")
        if held is None and isinstance(params.get("config"), dict):
            held = params["config"].get("pushNotificationConfig")
        return {"taskId": params.get("taskId"), **(push_in(held) or {})}
    if operation == p.PUSH_GET:
        return {"taskId": params.get("id"), "id": params.get("pushNotificationConfigId")}
    if operation == p.PUSH_DELETE:
        return {"taskId": params.get("id"), "id": params.get("pushNotificationConfigId")}
    if operation == p.PUSH_LIST:
        return {"taskId": params.get("id")}
    return dict(params)


def part_out(part: dict[str, Any], *, rest: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if part.get("metadata") is not None:
        out["metadata"] = part["metadata"]
    if part.get("text") is not None:
        kind: dict[str, Any] = {"text": part["text"]}
        name = "text"
    elif part.get("data") is not None:
        data = part["data"]
        kind = {"data": {"data": data} if rest else data}
        name = "data"
    else:
        name = "file"
        if rest:
            file = {"fileWithUri": part.get("url"), "fileWithBytes": part.get("raw")}
        else:
            file = {"uri": part.get("url"), "bytes": part.get("raw"), "name": part.get("filename")}
        file["mimeType"] = part.get("mediaType")
        kind = {"file": {key: value for key, value in file.items() if value is not None}}
    if rest:
        return kind
    return {"kind": name, **kind, **out}


def message_out(message: dict[str, Any] | None, *, rest: bool = False) -> dict[str, Any] | None:
    if message is None:
        return None
    out = {key: value for key, value in message.items() if key != "parts"}
    parts = [part_out(part, rest=rest) for part in message.get("parts") or []]
    if rest:
        out["content"] = parts
        return out
    out["parts"] = parts
    out["role"] = _ROLES_BACK.get(str(message.get("role")), "agent")
    out["kind"] = "message"
    return out


def status_out(status: dict[str, Any], *, rest: bool = False) -> dict[str, Any]:
    state = status["state"]
    if rest:
        shown = "TASK_STATE_CANCELLED" if state == p.CANCELED else state
    else:
        shown = _LOWER.get(state, "unknown")
    out: dict[str, Any] = {"state": shown}
    if status.get("message"):
        out["message"] = message_out(status["message"], rest=rest)
    if status.get("timestamp"):
        out["timestamp"] = status["timestamp"]
    return out


def artifact_out(artifact: dict[str, Any], *, rest: bool = False) -> dict[str, Any]:
    return {
        **artifact,
        "parts": [part_out(part, rest=rest) for part in artifact.get("parts") or []],
    }


def task_out(task: dict[str, Any], *, rest: bool = False) -> dict[str, Any]:
    out = {
        "id": task["id"],
        "contextId": task["contextId"],
        "status": status_out(task["status"], rest=rest),
    }
    if task.get("artifacts"):
        out["artifacts"] = [artifact_out(item, rest=rest) for item in task["artifacts"]]
    if task.get("history"):
        out["history"] = [message_out(item, rest=rest) for item in task["history"]]
    if task.get("metadata"):
        out["metadata"] = task["metadata"]
    if not rest:
        out["kind"] = "task"
    return out


def push_out(config: dict[str, Any], *, rest: bool = False) -> dict[str, Any]:
    inner = {key: config[key] for key in ("id", "url") if config.get(key) is not None}
    auth = config.get("authentication")
    if auth:
        inner["authentication"] = {"schemes": [auth.get("scheme")]}
    if rest:
        name = f"tasks/{config['taskId']}/pushNotificationConfigs/{config['id']}"
        return {"name": name, "pushNotificationConfig": inner}
    return {"taskId": config["taskId"], "pushNotificationConfig": inner}


def event_out(event: dict[str, Any], *, rest: bool = False) -> dict[str, Any]:
    if "task" in event:
        shown = task_out(event["task"], rest=rest)
        return {"task": shown} if rest else shown
    if "message" in event:
        shown = message_out(event["message"], rest=rest) or {}
        return {"message": shown} if rest else shown
    if "statusUpdate" in event:
        update = event["statusUpdate"]
        state = update["status"]["state"]
        shown = {
            "taskId": update["taskId"],
            "contextId": update["contextId"],
            "status": status_out(update["status"], rest=rest),
            "final": state in p.TERMINAL or state in p.INTERRUPTED,
        }
        if update.get("metadata"):
            shown["metadata"] = update["metadata"]
        return {"statusUpdate": shown} if rest else {"kind": "status-update", **shown}
    update = event["artifactUpdate"]
    shown = {**update, "artifact": artifact_out(update["artifact"], rest=rest)}
    return {"artifactUpdate": shown} if rest else {"kind": "artifact-update", **shown}


def result_out(operation: str, result: Any, *, rest: bool = False) -> Any:
    if operation in (p.SEND, p.STREAM, p.SUBSCRIBE):
        return event_out(result, rest=rest)
    if operation in (p.GET_TASK, p.CANCEL):
        return task_out(result, rest=rest)
    if operation == p.LIST_TASKS:
        return {**result, "tasks": [task_out(task, rest=rest) for task in result["tasks"]]}
    if operation in (p.PUSH_CREATE, p.PUSH_GET):
        return push_out(result, rest=rest)
    if operation == p.PUSH_LIST:
        shown = [push_out(config, rest=rest) for config in result["configs"]]
        return {"configs": shown} if rest else shown
    if operation == p.EXTENDED_CARD:
        return card_out(result)
    return result


def message_from_03(message: Any) -> Any:
    return message_in(message)


def task_in(task: dict[str, Any]) -> dict[str, Any]:
    status = task.get("status") if isinstance(task.get("status"), dict) else {}
    out = {key: value for key, value in task.items() if key != "kind"}
    out["status"] = {
        **status,
        "state": state_in(status.get("state")),
        **({"message": message_in(status["message"])} if status.get("message") else {}),
    }
    out["artifacts"] = [
        {**item, "parts": [part_in(part) for part in item.get("parts") or []]}
        for item in task.get("artifacts") or []
        if isinstance(item, dict)
    ]
    return out


def card_out(card: dict[str, Any]) -> dict[str, Any]:
    interfaces = [i for i in card["supportedInterfaces"] if i["protocolVersion"] == p.V03]
    first = interfaces[0] if interfaces else card["supportedInterfaces"][0]
    out = {
        "protocolVersion": "0.3.0",
        "name": card["name"],
        "description": card["description"],
        "url": first["url"],
        "preferredTransport": first["protocolBinding"],
        "additionalInterfaces": [
            {"url": item["url"], "transport": item["protocolBinding"]} for item in interfaces
        ],
        "version": card["version"],
        "capabilities": {
            key: value
            for key, value in card["capabilities"].items()
            if key in ("streaming", "pushNotifications")
        },
        "defaultInputModes": card["defaultInputModes"],
        "defaultOutputModes": card["defaultOutputModes"],
        "skills": card["skills"],
        "supportsAuthenticatedExtendedCard": bool(card["capabilities"].get("extendedAgentCard")),
    }
    for key in ("provider", "documentationUrl", "iconUrl"):
        if card.get(key):
            out[key] = card[key]
    if card.get("securitySchemes"):
        out["securitySchemes"] = {
            name: {"type": "http", "scheme": scheme["httpAuthSecurityScheme"]["scheme"].lower()}
            for name, scheme in card["securitySchemes"].items()
            if "httpAuthSecurityScheme" in scheme
        }
        out["security"] = [{name: []} for name in out["securitySchemes"]]
    return out
