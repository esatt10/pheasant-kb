from __future__ import annotations

import json
import time
import urllib.request
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SEARCH, ANSWER = "search", "answer"


def load(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    if not rows or any(not str(row.get("question") or "").strip() for row in rows):
        raise ValueError(f"{path} needs one JSON object per line, each with a question")
    return rows


def _post(url: str, token: str, path: str, body: dict[str, Any], seconds: float) -> Any:
    headers = {"Content-Type": "application/json", "X-Pheasant-Modality": "cli"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url.rstrip("/") + path, json.dumps(body).encode(), headers, method="POST"
    )
    return urllib.request.urlopen(request, timeout=seconds)


def _events(held: Iterable[bytes]) -> Iterable[dict[str, Any]]:
    for raw in held:
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith("data:"):
            yield json.loads(line[5:].strip())


def search_once(url: str, token: str, kb: str, row: dict[str, Any]) -> dict[str, Any]:
    body = {"query": row["question"], "knowledge_base": kb, "mode": "hybrid", "max_results": 8}
    began = time.perf_counter()
    with _post(url, token, "/search", body, 60.0) as answer:
        held = json.loads(answer.read())
    seconds = time.perf_counter() - began
    return {"seconds": seconds, "timings": held.get("timings"), "found": len(held["results"])}


def answer_once(url: str, token: str, kb: str, row: dict[str, Any]) -> dict[str, Any]:
    body = {
        "question": row["question"],
        "knowledge_base": kb,
        "depth": row.get("depth") or "short",
        "history": row.get("history") or [],
        "answer_id": uuid.uuid4().hex,
        "reuse": "off",
        "save": False,
    }
    began = time.perf_counter()
    seen: dict[str, Any] = {}
    with _post(url, token, "/assistant/chat/stream", body, 180.0) as answer:
        for event in _events(answer):
            now, kind = time.perf_counter() - began, event.get("type")
            if kind == "error":
                raise RuntimeError(str(event.get("error")))
            seen.setdefault(f"{kind}_seconds", now)
            if kind == "answer":
                seen["answer"] = event["answer"]
    held = seen.pop("answer", {})
    return {
        **seen,
        "seconds": seen.get("answer_seconds"),
        "timings": held.get("timings"),
        "facts": facts(str(held.get("answer") or ""), row.get("expected_facts") or []),
    }


def facts(answer: str, wanted: list[Any]) -> dict[str, int]:
    said = answer.lower()
    kept = sum(
        any(str(word).lower() in said for word in (one if isinstance(one, list) else [one]))
        for one in wanted
    )
    return {"kept": kept, "wanted": len(wanted)}


def middle(values: list[float], share: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    place = share * (len(ordered) - 1)
    low = int(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


def run(
    url: str, token: str, kb: str, rows: list[dict[str, Any]], kind: str, repeats: int
) -> dict[str, Any]:
    once = answer_once if kind == ANSWER else search_once
    runs, failed = [], []
    for repeat in range(repeats):
        for row in rows:
            name = str(row.get("id") or row["question"][:60])
            try:
                runs.append({"id": name, "repeat": repeat, **once(url, token, kb, row)})
            except Exception as error:  # noqa: BLE001 - a failed case is a result
                failed.append({"id": name, "repeat": repeat, "error": str(error)[:300]})
    return {"kind": kind, "cases": len(rows), "repeats": repeats, "runs": runs, "failed": failed}


def summary(result: dict[str, Any]) -> list[dict[str, Any]]:
    held: dict[str, list[float]] = {}
    for one in result["runs"]:
        for name, value in one.items():
            if name.endswith("seconds") and value is not None:
                held.setdefault(name.removesuffix("_seconds"), []).append(1000 * value)
        timed = one.get("timings") or {}
        stages: dict[str, float] = {}
        for stage in timed.get("stages") or []:
            stages[stage["stage"]] = stages.get(stage["stage"], 0.0) + stage["ms"]
        if timed:
            stages["unnamed"] = timed["unnamed_ms"]
        for name, value in stages.items():
            held.setdefault(f"stage {name}", []).append(value)
    return [
        {
            "what": "whole, as the caller waited" if name == "seconds" else name,
            "count": len(values),
            **{f"p{round(100 * q)}_ms": round(middle(values, q) or 0.0) for q in (0.5, 0.9, 0.95)},
        }
        for name, values in held.items()
    ]


def markdown(result: dict[str, Any]) -> str:
    out = [
        f"## Latency: {result['kind']}, {result['cases']} cases x {result['repeats']}",
        "",
        "| What | Runs | p50 ms | p90 ms | p95 ms |",
        "|---|---:|---:|---:|---:|",
    ]
    for one in summary(result):
        out.append(
            f"| {one['what']} | {one['count']} | {one['p50_ms']} | {one['p90_ms']} "
            f"| {one['p95_ms']} |"
        )
    wanted = sum((one.get("facts") or {}).get("wanted", 0) for one in result["runs"])
    if wanted:
        kept = sum((one.get("facts") or {}).get("kept", 0) for one in result["runs"])
        out += ["", f"Facts kept: {kept} of {wanted}."]
    if result["failed"]:
        out += ["", f"Failed: {len(result['failed'])}."]
    return "\n".join(out) + "\n"
