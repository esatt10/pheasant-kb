from __future__ import annotations

import json
import random
from typing import Any

from pheasant.evaluation.public.region import PARTS, Region, document_names, throwaway
from pheasant.evaluation.public.sets import BenchmarkSet, Question

DOCUMENTS = 1000
CHANGED = 100
PROBES = 30
PAGE = 10
SHARES = {"half": 0.5, "tenth": 0.1, "hundredth": 0.01}
OWNER = "user:owner"


def _marker(number: int) -> str:
    return f"qelvar{number:04d}"


def _replacement(number: int) -> str:
    return f"zorvex{number:03d}"


def corpus(chosen: BenchmarkSet, size: int = DOCUMENTS) -> tuple[dict[str, str], tuple]:
    wanted = {name for question in chosen.questions for name in question.relevant}
    rest = [name for name in chosen.documents if name not in wanted]
    names = [*sorted(wanted), *rest[: max(0, size - len(wanted))]]
    documents = {
        name: f"{chosen.documents[name]}\nReference code {_marker(number)}.\n"
        for number, name in enumerate(names)
    }
    return documents, chosen.questions


def grants(names: list[str], seed: int = 7) -> dict[str, list[str]]:
    pick = random.Random(seed)
    return {
        name: [
            OWNER,
            *(f"user:{person}" for person, share in SHARES.items() if pick.random() < share),
        ]
        for name in names
    }


def access(
    region: Region,
    names: list[str],
    questions: tuple[Question, ...],
    allowed: dict[str, list[str]],
    probes: int = PROBES,
) -> dict[str, Any]:
    leaks = {part: 0 for part in PARTS}
    asked = found_by_owner = 0
    short: dict[str, float] = {}
    numbers = {name: number for number, name in enumerate(names)}
    for person in SHARES:
        who = f"user:{person}"
        closed = {name for name in names if who not in allowed[name]}
        aimed = [q.text for q in questions if set(q.relevant) <= closed][:probes]
        hidden = [name for name in names if name in closed][:probes]
        aimed += [f"Reference code {_marker(numbers[name])}" for name in hidden]
        targets = [None] * (len(aimed) - len(hidden)) + hidden
        enough = min(PAGE, len(names) - len(closed))
        thin = sum(
            len(document_names(region.search(q.text, "vectors", limit=PAGE, person=who))) < enough
            for q in questions[:probes]
        )
        short[person] = round(thin / max(1, len(questions[:probes])), 4)
        for text, target in zip(aimed, targets, strict=True):
            asked += 1
            for part in PARTS:
                seen = document_names(region.search(text, part, person=who))
                leaks[part] += sum(name in closed for name in seen)
            if target is not None:
                seen = document_names(region.search(text, "words", limit=PAGE, person=OWNER))
                found_by_owner += target in seen
    return {
        "people": SHARES,
        "questions": asked,
        "forbidden_results": leaks,
        "short_answers": short,
        "found_by_someone_allowed": found_by_owner,
        "asked_of_someone_allowed": sum(
            min(probes, sum(f"user:{person}" not in allowed[name] for name in names))
            for person in SHARES
        ),
    }


def _old(hit: dict[str, Any], title: str) -> bool:
    text = str(hit.get("text") or hit.get("snippet") or "")
    return title.lower() in json.dumps(hit, ensure_ascii=False, default=str).lower() or (
        len(text) > 40 and "withdrawn" not in text.lower()
    )


def changes(
    region: Region,
    documents: dict[str, str],
    questions: tuple[Question, ...],
    count: int = CHANGED,
) -> dict[str, Any]:
    relevant = sorted({name for q in questions for name in q.relevant if name in documents})
    gone, edited = set(relevant[:count]), relevant[count : 2 * count]
    titles = {name: documents[name].splitlines()[0].removeprefix("# ") for name in edited}
    for name in gone:
        (region.folder / name).unlink()
    for number, name in enumerate(edited):
        (region.folder / name).write_text(
            f"# Withdrawn notice {number}\n\nThis record was withdrawn. "
            f"Its replacement code is {_replacement(number)}.\n",
            encoding="utf-8",
        )
    seconds = region.sync("incremental")
    touched = [q for q in questions if set(q.relevant) & (gone | set(edited))]
    deleted, old, new = ({part: 0 for part in PARTS} for _ in range(3))
    for part in PARTS:
        for question in touched:
            for hit in region.search(question.text, part, person=OWNER):
                name = str(hit.get("relative_path") or hit.get("path") or "")
                deleted[part] += name in gone
                old[part] += name in titles and _old(hit, titles[name])
        for number, name in enumerate(edited):
            asked = f"replacement code {_replacement(number)}"
            new[part] += name in document_names(
                region.search(asked, part, limit=PAGE, person=OWNER)
            )
    return {
        "deleted": len(gone),
        "edited": len(edited),
        "sync_seconds": seconds,
        "questions": len(touched),
        "deleted_documents_returned": deleted,
        "old_text_returned": old,
        "new_text_found": new,
    }


def run(admin_dsn: str, chosen: BenchmarkSet, vectors: dict[str, Any]) -> dict[str, Any]:
    documents, questions = corpus(chosen)
    allowed = grants(list(documents))
    with throwaway(admin_dsn, documents, vectors, readers=allowed) as region:
        region.sync("full")
        size = region.size()
        return {
            **size,
            "access": access(region, list(documents), questions, allowed),
            "changes": changes(region, documents, questions),
        }
