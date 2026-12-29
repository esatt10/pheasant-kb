from __future__ import annotations

import json
import logging
import os
import platform
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from pheasant.evaluation.public import drills, private_data, report
from pheasant.evaluation.public.region import PARTS, Region, throwaway
from pheasant.evaluation.public.scoring import ndcg, paired, summarize
from pheasant.evaluation.public.sets import BenchmarkSet, load_manifest, load_set
from pheasant.evaluation.public.vectors import SmallModel, serving
from pheasant.version import __version__


class WarningCount(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen: Counter[str] = Counter()

    def emit(self, record: logging.LogRecord) -> None:
        self.seen[f"{record.name}: {str(record.msg).splitlines()[0]}"] += 1


@contextmanager
def counting_warnings() -> Iterator[WarningCount]:
    log = logging.getLogger("pheasant")
    counter, passed_on = WarningCount(), log.propagate
    log.addHandler(counter)
    log.propagate = False
    try:
        yield counter
    finally:
        log.propagate = passed_on
        log.removeHandler(counter)


SEARCH_SETS = ("scifact", "cosqa")
Say = Callable[[str], None]


def score_search(
    region: Region, chosen: BenchmarkSet, *, with_questions: bool = False
) -> dict[str, Any]:
    region.ranked("warm up", "mixed")
    relevant = {q.id: q.relevant for q in chosen.questions}
    scored = [q.id for q in chosen.questions if q.scored]
    ranked = {part: {q.id: region.ranked(q.text, part) for q in chosen.questions} for part in PARTS}
    by_question = {
        part: {name: ndcg(found[name], relevant[name]) for name in scored}
        for part, found in ranked.items()
    }
    parts = {
        part: summarize({name: found[name] for name in scored}, relevant)
        for part, found in ranked.items()
    }
    best = max((part for part in PARTS if part != "mixed"), key=lambda p: parts[p]["ndcg_at_10"])
    texts = {q.id: q.text for q in chosen.questions}
    losses = sorted(scored, key=lambda n: by_question["mixed"][n] - by_question[best][n])
    out: dict[str, Any] = {
        "ability": chosen.manifest.ability,
        "title": chosen.manifest.title,
        "data": {name: spec["sha256"] for name, spec in chosen.manifest.files.items()},
        "questions": len(scored),
        "parts": parts,
        "mixed_against_best_part": {
            "part": best,
            **(paired(by_question["mixed"], by_question[best]) or {}),
        },
        "mixed_by_question": {name: round(v, 4) for name, v in by_question["mixed"].items()},
        "worst_questions": [
            {
                "id": name,
                "mixed": round(by_question["mixed"][name], 4),
                best: round(by_question[best][name], 4),
                **({"question": texts[name]} if with_questions else {}),
            }
            for name in losses[: report.WORST]
            if by_question["mixed"][name] < by_question[best][name]
        ],
    }
    if len(scored) < len(chosen.questions):
        out["with_tuning_questions"] = {
            "why": "The whole published split, only for setting beside published scores",
            "questions": len(chosen.questions),
            "ndcg_at_10": {
                part: summarize(found, relevant)["ndcg_at_10"] for part, found in ranked.items()
            },
        }
    return out


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def _setup(model: dict[str, Any]) -> dict[str, Any]:
    return {
        "ran_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit": _git("rev-parse", "--short", "HEAD") or "unknown",
        "uncommitted_changes": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "version": __version__,
        "vector_model": {
            "name": model["name"],
            "dimensions": model["dimensions"],
            "sha256": model["archive"]["sha256"],
        },
        "python": platform.python_version(),
        "system": platform.platform(),
        "cores": os.cpu_count(),
    }


def run(
    admin_dsn: str,
    sets: Path,
    cache: Path,
    *,
    earlier: dict[str, Any] | None = None,
    enforce: bool = False,
    with_questions: bool = False,
    say: Say = partial(print, flush=True),
) -> dict[str, Any]:
    started = time.perf_counter()
    chosen = {
        name: load_set(load_manifest(sets / f"{name}.json"), cache)
        for name in (*SEARCH_SETS, "presidio")
    }
    model_spec = json.loads((sets / "vector-model.json").read_text(encoding="utf-8"))
    model = SmallModel(model_spec, cache)
    result: dict[str, Any] = {
        "version": 1,
        "set": "pr",
        "setup": _setup(model_spec),
        "search": {},
    }
    with serving(model) as address, counting_warnings() as warnings:
        vectors = {
            "model": model_spec["name"],
            "base_url": address,
            "dimensions": model.dimensions,
        }
        for name in SEARCH_SETS:
            one = chosen[name]
            say(f"{one.manifest.title}: {len(one.documents):,} documents")
            with throwaway(admin_dsn, one.documents, vectors, kind=one.kind) as region:
                result["setup"]["postgres"] = region.postgres()
                seconds = region.sync("full")
                say(f"  indexed in {seconds:.0f} s, asking {len(one.questions)} questions")
                result["search"][name] = {
                    **score_search(region, one, with_questions=with_questions),
                    **region.size(),
                    "index_seconds": seconds,
                }
            model.save()
        say("Access, deletions and replacements")
        result["drills"] = drills.run(admin_dsn, chosen["scifact"], vectors)
        model.save()
    say("Private data")
    result["private_data"] = private_data.score(chosen["presidio"].samples)
    result["setup"]["seconds"] = round(time.perf_counter() - started, 1)
    result["setup"]["vectors_computed"] = model.computed
    result["warnings"] = dict(warnings.seen.most_common())
    result["compared_with"] = report.compare(result, earlier)
    result["stops"] = [gate.as_dict() for gate in report.stops(result, blocking=enforce)]
    return result
