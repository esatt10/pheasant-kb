from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

CARD = {
    "name": "Fleet Atlas",
    "description": "Answers questions about vehicles, routes and depots with sources.",
    "version": "3.1.0",
    "capabilities": {"streaming": False},
    "defaultInputModes": ["text/plain"],
    "defaultOutputModes": ["text/markdown"],
    "skills": [
        {
            "id": "routes",
            "name": "Route questions",
            "description": "Finds which depot serves a route and when it runs.",
            "tags": ["routes", "depots"],
            "examples": ["Which depot serves route 12?"],
        }
    ],
}


class RemoteAgent:
    def __init__(self, *, version: str = "1.0", binding: str = "JSONRPC") -> None:
        self.version, self.binding = version, binding
        self.asked: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.canceled: list[str] = []
        self.tasks: dict[str, dict[str, Any]] = {}
        self.card_changes: dict[str, Any] = {}
        self.need: str | None = None
        self.polls_before_done = 1
        remote = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                return

            def _send(self, status: int, body: Any) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/.well-known/agent-card.json":
                    return self._send(200, remote.card())
                task = remote.poll(self.path.rsplit("/", 1)[-1])
                return self._send(200 if task else 404, task or {"error": {"message": "none"}})

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw)
                remote.headers.append({k.lower(): v for k, v in self.headers.items()})
                if remote.binding == "HTTP+JSON":
                    return self._send(200, {"task": remote.send(body)})
                method, params = body["method"], body["params"]
                if method in ("SendMessage", "message/send"):
                    task = remote.send(params)
                    result = {"task": task} if remote.version == "1.0" else task
                elif method in ("GetTask", "tasks/get"):
                    result = remote.poll(params["id"])
                else:
                    remote.canceled.append(params["id"])
                    result = remote.tasks[params["id"]]
                return self._send(200, {"jsonrpc": "2.0", "id": body["id"], "result": result})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def card(self) -> dict[str, Any]:
        found = dict(CARD)
        if self.version == "1.0":
            found["supportedInterfaces"] = [
                {
                    "url": self.url,
                    "protocolBinding": self.binding,
                    "protocolVersion": "1.0",
                }
            ]
        else:
            found |= {
                "url": self.url,
                "protocolVersion": "0.3.0",
                "preferredTransport": "JSONRPC",
            }
        return {**found, **self.card_changes}

    def _state(self, name: str) -> str:
        if self.version == "1.0":
            return f"TASK_STATE_{name}"
        return name.lower().replace("_", "-")

    def _text(self, text: str) -> dict[str, Any]:
        return {"text": text} if self.version == "1.0" else {"kind": "text", "text": text}

    def send(self, params: dict[str, Any]) -> dict[str, Any]:
        message = params["message"]
        text = message["parts"][0]["text"]
        self.asked.append(text)
        task_id = message.get("taskId") or str(uuid.uuid4())
        task: dict[str, Any] = {
            "id": task_id,
            "contextId": "remote-context",
            "status": {"state": self._state("WORKING")},
        }
        if self.version != "1.0":
            task["kind"] = "task"
        if self.need and not message.get("taskId"):
            task["status"] = {
                "state": self._state(self.need),
                "message": {
                    "messageId": "m",
                    "role": "ROLE_AGENT" if self.version == "1.0" else "agent",
                    "parts": [self._text("Which region do you mean?")],
                },
            }
        self.tasks[task_id] = {**task, "polls": 0}
        return task

    def poll(self, task_id: str) -> dict[str, Any] | None:
        task = self.tasks.get(task_id)
        if task is None:
            return None
        task["polls"] += 1
        if task["polls"] >= self.polls_before_done:
            data = {"title": "depots.csv", "source": "atlas", "locator": {"path": "depots.csv"}}
            part = {"data": data} if self.version == "1.0" else {"kind": "data", "data": data}
            task["status"] = {"state": self._state("COMPLETED")}
            task["artifacts"] = [
                {
                    "artifactId": "a",
                    "parts": [self._text("Route 12 is served by the Harrow depot."), part],
                }
            ]
        return {key: value for key, value in task.items() if key != "polls"}
