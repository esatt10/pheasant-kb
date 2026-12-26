from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import os
import statistics
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

QUESTIONS = (
    "When does the launch window open?",
    "Who rehearses the mooring drill?",
    "How does a deployment roll back?",
    "What does the search fuse?",
    "Which credentials rotate nightly?",
)


def _post(
    base: str, path: str, body: dict[str, Any], token: str | None, stream: bool = False
) -> tuple[float, float, dict[str, Any]]:
    parts = urlsplit(base)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    link = kind(parts.hostname or "127.0.0.1", parts.port, timeout=300)
    headers = {"Content-Type": "application/json", "A2A-Version": "1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    started = time.perf_counter()
    link.request("POST", path, json.dumps(body), headers)
    answer = link.getresponse()
    if answer.status != 200:
        raise RuntimeError(f"{path} answered {answer.status}: {answer.read(300)!r}")
    if not stream:
        payload = json.loads(answer.read())
        took = time.perf_counter() - started
        link.close()
        return took, took, payload
    first = None
    last: dict[str, Any] = {}
    for line in answer:
        if line.startswith(b"data: "):
            first = first or time.perf_counter() - started
            last = json.loads(line[6:])
    link.close()
    return first or 0.0, time.perf_counter() - started, last


def _message(text: str) -> dict[str, Any]:
    return {
        "message": {
            "messageId": str(uuid.uuid4()),
            "role": "ROLE_USER",
            "parts": [{"text": text}],
        }
    }


def _shape(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    at = lambda q: ordered[min(len(ordered) - 1, int(q * len(ordered)))]  # noqa: E731
    return {
        "n": len(ordered),
        "p50_ms": round(statistics.median(ordered) * 1000, 1),
        "p95_ms": round(at(0.95) * 1000, 1),
        "max_ms": round(ordered[-1] * 1000, 1),
    }


def overhead(base: str, kb: str, token: str | None, count: int) -> dict[str, Any]:
    ask: list[float] = []
    a2a: list[float] = []
    for number in range(count + 2):
        text = f"{QUESTIONS[number % len(QUESTIONS)]} ({number})"
        chat = {"question": text, "live": "exclude", "web": "off", "save": False}
        pair = [
            (ask, f"/k/{kb}/assistant/chat", chat),
            (a2a, f"/a2a/{kb}/v1/message:send", _message(text)),
        ]
        for samples, path, body in pair if number % 2 else reversed(pair):
            took, _, payload = _post(base, path, body, token)
            if number >= 2:
                samples.append(took)
            state = (payload.get("task") or {}).get("status", {}).get("state")
            if state not in (None, "TASK_STATE_COMPLETED"):
                raise RuntimeError(f"a task ended {state}")
    paired = [b - a for a, b in zip(ask, a2a, strict=True)]
    return {
        "ask": _shape(ask),
        "a2a": _shape(a2a),
        "added_p50_ms": round(statistics.median(paired) * 1000, 1),
        "added_p95_ms": round((_shape(a2a)["p95_ms"] - _shape(ask)["p95_ms"]), 1),
    }


def load(base: str, kb: str, token: str | None, at_once: int, total: int) -> dict[str, Any]:
    def one(number: int) -> tuple[float, float, str]:
        text = f"{QUESTIONS[number % len(QUESTIONS)]} [{number}]"
        first, whole, last = _post(
            base, f"/a2a/{kb}/v1/message:stream", _message(text), token, stream=True
        )
        state = last.get("statusUpdate", {}).get("status", {}).get("state", "none")
        return first, whole, state

    started = time.perf_counter()
    errors: list[str] = []
    done: list[tuple[float, float, str]] = []
    with concurrent.futures.ThreadPoolExecutor(at_once) as pool:
        for future in [pool.submit(one, number) for number in range(total)]:
            try:
                done.append(future.result())
            except Exception as exc:  # noqa: BLE001 - counted and shown
                errors.append(str(exc)[:200])
    errors += [state for _, _, state in done if state != "TASK_STATE_COMPLETED"]
    return {
        "at_once": at_once,
        "tasks": total,
        "errors": errors,
        "first_event": _shape([first for first, _, _ in done]) if done else None,
        "whole_task": _shape([whole for _, whole, _ in done]) if done else None,
        "seconds": round(time.perf_counter() - started, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="What A2A adds to an answer, and under load.")
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--knowledge-base", required=True)
    parser.add_argument("--token-env", default="PHEASANT_API_TOKEN")
    parser.add_argument("--count", type=int, default=40)
    parser.add_argument("--at-once", type=int, default=50)
    parser.add_argument("--tasks", type=int, default=50)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    token = os.environ.get(args.token_env)
    result = {
        "overhead": overhead(args.base, args.knowledge_base, token, args.count),
        "load": load(args.base, args.knowledge_base, token, args.at_once, args.tasks),
    }
    text = json.dumps(result, indent=2)
    print(text)
    if args.output:
        args.output.write_bytes((text + "\n").encode())


if __name__ == "__main__":
    main()
