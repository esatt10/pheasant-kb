from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

TOP = 5
ABILITIES = ("page", "picture", "said", "shown")
Search = Callable[[str], list[dict[str, Any]]]


def load(path: Path) -> list[dict[str, Any]]:
    held = json.loads(path.read_text(encoding="utf-8"))
    questions = held.get("questions") if isinstance(held, dict) else held
    if not questions:
        raise ValueError(f"{path} holds no questions")
    for number, row in enumerate(questions, 1):
        if not row.get("question") or not row.get("document"):
            raise ValueError(f"question {number} in {path} needs a question and a document")
        if row.get("ability") not in ABILITIES:
            raise ValueError(f"question {number} in {path} needs an ability: {ABILITIES}")
    return list(questions)


def in_document(hit: dict[str, Any], wanted: str) -> bool:
    path = str(hit.get("relative_path") or "").replace("\\", "/")
    return path == wanted or path.endswith(f"/{wanted}")


def in_place(hit: dict[str, Any], row: dict[str, Any]) -> bool:
    place = hit.get("place") or {}
    if row.get("page"):
        return row["page"] in (place.get("pages") or [place.get("page")])
    if row.get("at_seconds") is not None:
        at = float(row["at_seconds"]) * 1000
        start, end = place.get("start_ms"), place.get("end_ms")
        return start is not None and end is not None and start <= at <= end
    return True


def score(questions: list[dict[str, Any]], search: Search) -> dict[str, Any]:
    kinds: dict[str, dict[str, Any]] = {}
    missed, waits = [], []
    for row in questions:
        started = time.perf_counter()
        hits = search(row["question"])[:TOP]
        waits.append((time.perf_counter() - started) * 1000)
        right = [in_document(hit, row["document"]) for hit in hits]
        placed = [ok and in_place(hit, row) for ok, hit in zip(right, hits, strict=True)]
        held = kinds.setdefault(
            row["ability"], {"questions": 0, "document_first": 0, "place_first": 0, "place_top": 0}
        )
        held["questions"] += 1
        held["document_first"] += bool(right and right[0])
        held["place_first"] += bool(placed and placed[0])
        held["place_top"] += any(placed)
        if not any(placed):
            missed.append(
                {
                    "question": row["question"],
                    "document": row["document"],
                    "got": [str(hit.get("relative_path")) for hit in hits],
                }
            )
    waits.sort()
    return {
        "questions": len(questions),
        "top": TOP,
        "abilities": kinds,
        "missed": missed,
        "search_ms": {
            "p50": round(waits[len(waits) // 2]),
            "p95": round(waits[min(len(waits) - 1, int(len(waits) * 0.95))]),
        },
    }


def markdown(result: dict[str, Any]) -> str:
    lines = [
        "### Pages, pictures and moments",
        "",
        f"| Finds | Questions | Right file first | Right place first | Right place in {TOP} |",
        "|---|---:|---:|---:|---:|",
    ]
    for ability, row in sorted(result["abilities"].items()):
        many = row["questions"]
        lines.append(
            f"| {ability} | {many} | {row['document_first'] / many:.0%} | "
            f"{row['place_first'] / many:.0%} | {row['place_top'] / many:.0%} |"
        )
    waits = result["search_ms"]
    lines += ["", f"Search took {waits['p50']} ms at p50 and {waits['p95']} ms at p95."]
    lines += [f"- Missed: {row['question']} ({row['document']})" for row in result["missed"]]
    return "\n".join(lines) + "\n\nThis check only reports.\n"


def region_search(base_url: str, token: str) -> Search:
    import httpx

    client = httpx.Client(
        base_url=base_url.rstrip("/"),
        headers={"Authorization": f"Bearer {token}"} if token else {},
        timeout=60,
    )

    def search(question: str) -> list[dict[str, Any]]:
        told = client.post(
            "/search", json={"query": question, "max_results": TOP, "live": "exclude"}
        )
        told.raise_for_status()
        return told.json()["results"]

    return search
