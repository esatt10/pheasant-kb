from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

DSN = "PHEASANT_TEST_POSTGRES_DSN"
SETS = Path("benchmarks/public")
LATENCY = Path("benchmarks/assistant-latency-pheasant-kb.jsonl")
REQUESTS = Path("benchmarks/agent-requests.jsonl")


def add_parser(commands: Any) -> None:
    parser: argparse.ArgumentParser = commands.add_parser(
        "bench",
        help="Score this checkout on public benchmarks, in throwaway knowledge bases.",
    )
    parser.add_argument(
        "set",
        choices=("pr", "places", "requests", "latency"),
        help="pr: the free set, with no paid model. places: whether a running knowledge base "
        "finds the right page, picture or moment for your questions. requests: whether the agent "
        "plans 120 requests right, with the model of --config. latency: how long a running "
        "knowledge base takes for each stage of a search, or with --answers of an answer.",
    )
    parser.add_argument("--kb", default="", help="latency: the knowledge base to ask.")
    parser.add_argument("--repeats", type=int, default=3, help="latency: times each case is run.")
    parser.add_argument(
        "--answers",
        action="store_true",
        help="latency: ask for answers, which costs model calls. Off: searches only.",
    )
    parser.add_argument("--questions", type=Path, help="places, requests: the questions file.")
    parser.add_argument("--at-once", type=int, default=4, help="requests: how many at a time.")
    parser.add_argument("--config", "-c", default="pheasant.yaml", help="requests: the region.")
    parser.add_argument("--url", default="http://127.0.0.1:8765", help="places: the region.")
    parser.add_argument(
        "--token-env", default="PHEASANT_API_TOKEN", help="places: where the token is held."
    )
    parser.add_argument(
        "--dsn",
        default=os.environ.get(DSN, ""),
        help=f"A PostgreSQL login that may create databases. Default: ${DSN}",
    )
    parser.add_argument("--sets", type=Path, default=SETS, help=f"Set files. Default: {SETS}")
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path(".benchmark-cache/public"),
        help="Where downloads and vectors are kept between runs.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        help="Saved scores to compare with. Default: baseline.json beside the set files.",
    )
    parser.add_argument("--out", type=Path, help="Write the full result here as JSON.")
    parser.add_argument("--summary", type=Path, help="Append the Markdown summary to this file.")
    parser.add_argument(
        "--save-baseline", action="store_true", help="Make this run the saved scores."
    )
    parser.add_argument(
        "--with-questions",
        action="store_true",
        help="Put the text of the worst questions in --out. For local use: the sets' terms "
        "cover scoring, not republishing.",
    )
    parser.add_argument(
        "--enforce", action="store_true", help="Exit 1 when a stop is hit. Off: only report."
    )


def handle(args: argparse.Namespace) -> int:
    from pheasant.decision import blocking_failures
    from pheasant.evaluation.public import report
    from pheasant.evaluation.public.run import run
    from pheasant.evaluation.public.sets import ChangedDownload, TermsRefused
    from pheasant.evaluation.public.vectors import MissingExtra

    if args.set == "places":
        return _places(args)
    if args.set == "latency":
        return _latency(args)
    if args.set == "requests":
        return _requests(args)
    if not args.dsn:
        print(f"Set {DSN} or pass --dsn: a PostgreSQL 17 login that may create databases.")
        return 2
    if not (args.sets / "vector-model.json").is_file():
        print(f"No benchmark sets in {args.sets}. Run this from a checkout of the repository.")
        return 2
    baseline = args.baseline or args.sets / "baseline.json"
    earlier = json.loads(baseline.read_text(encoding="utf-8")) if baseline.is_file() else None
    try:
        result = run(
            args.dsn,
            args.sets,
            args.cache,
            earlier=earlier,
            enforce=args.enforce,
            with_questions=args.with_questions,
        )
    except (MissingExtra, TermsRefused, ChangedDownload) as error:
        print(error)
        return 2
    summary = report.markdown(result)
    print("\n" + summary)
    if args.out:
        _write(args.out, result)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle_:
            handle_.write(summary)
    if args.save_baseline:
        _write(baseline, report.saved(result))
    return 1 if blocking_failures(result["stops"]) else 0


def _places(args: argparse.Namespace) -> int:
    from pheasant.evaluation.public import places

    if not args.questions:
        print("Pass --questions: a file of questions, each with its document and place.")
        return 2
    try:
        questions = places.load(args.questions)
    except (OSError, ValueError) as error:
        print(error)
        return 2
    search = places.region_search(args.url, os.environ.get(args.token_env, ""))
    result = places.score(questions, search)
    summary = places.markdown(result)
    print("\n" + summary)
    if args.out:
        _write(args.out, result)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle_:
            handle_.write(summary)
    return 0


def _latency(args: argparse.Namespace) -> int:
    from pheasant.evaluation import latency

    try:
        rows = latency.load(args.questions or LATENCY)
    except (OSError, ValueError) as error:
        print(error)
        return 2
    if not args.kb:
        print("Pass --kb: the knowledge base to ask.")
        return 2
    repeats = max(1, args.repeats)
    kind = latency.ANSWER if args.answers else latency.SEARCH
    if args.answers:
        print(f"Asking {len(rows) * repeats} questions. Each one costs model calls.")
    token = os.environ.get(args.token_env, "")
    result = latency.run(args.url, token, args.kb, rows, kind, repeats)
    summary = latency.markdown(result)
    print("\n" + summary)
    if args.out:
        _write(args.out, result)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle_:
            handle_.write(summary)
    return 1 if result["failed"] else 0


def _requests(args: argparse.Namespace) -> int:
    from pheasant.config.loader import load_config
    from pheasant.mcp_server.tools import PheasantTools
    from pheasant.services import request_plan, request_scores

    questions = args.questions or REQUESTS
    if not questions.is_file():
        print(f"No requests in {questions}. Pass --questions.")
        return 2
    model = request_plan.writer(PheasantTools(load_config(Path(args.config))).services)
    if model is None:
        print("No model writes answers here, so there is nothing to score.")
        return 2
    cases = request_scores.read(questions)
    result: dict[str, Any] = {"requests": len(cases), "ways": {}}
    for way in request_scores.WAYS:
        scored = request_scores.run(cases, model, way, max(1, args.at_once))
        result["ways"][way] = request_scores.summary(scored)
    summary = request_scores.markdown(result)
    print("\n" + summary)
    if args.out:
        _write(args.out, result)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle_:
            handle_.write(summary)
    return 0


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
