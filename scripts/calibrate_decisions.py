#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import random
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[1]
WORD = re.compile(r"[a-z0-9]{4,}")


def _passage(index: int, title: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(title=title, snippet=text, node_id=f"label:{index}", relative_path=title)


def _load_fetcher():
    spec = importlib.util.spec_from_file_location(
        "fetch_benchmark_corpus", REPO / "scripts" / "fetch_benchmark_corpus.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def scifact_examples(cache: Path, claims: int, seed: int) -> list[dict[str, Any]]:
    fetcher = _load_fetcher()
    manifest = json.loads((REPO / "benchmarks" / "scifact-retrieval.json").read_text("utf-8"))
    data_dir = fetcher.download(manifest["source"]["url"], cache)
    corpus = {
        int(row["doc_id"]): row
        for row in (json.loads(line) for line in (data_dir / "corpus.jsonl").open())
    }
    rows = [json.loads(line) for line in (data_dir / "claims_dev.jsonl").open()]
    evidenced = sorted((c for c in rows if c.get("evidence")), key=lambda c: int(c["id"]))
    chosen = evidenced[:claims]
    rng = random.Random(seed)
    words = {doc_id: set(WORD.findall(_abstract(row).lower())) for doc_id, row in corpus.items()}
    out: list[dict[str, Any]] = []
    for claim in chosen:
        cited = [int(doc_id) for doc_id in claim["evidence"] if int(doc_id) in corpus]
        if not cited:
            continue
        claim_words = set(WORD.findall(claim["claim"].lower()))
        decoys = sorted(
            (d for d in corpus if d not in cited),
            key=lambda d: (-len(claim_words & words[d]), d),
        )[:4]
        question = f"Is it true that {claim['claim'].rstrip('.')}?"
        anchors = {
            d: min((min(r.get("sentences") or [0]) for r in claim["evidence"][str(d)]), default=0)
            for d in cited
        }
        window = [(d, True) for d in cited[:2]] + [(d, False) for d in decoys]
        rng.shuffle(window)
        out.append(
            {
                "gate": "relevance",
                "question": question,
                "passages": [_doc(corpus[d], anchors.get(d, 0)) for d, _ in window],
                "labels": [label for _, label in window],
            }
        )
        out.append(
            {
                "gate": "sufficiency",
                "question": question,
                "intent": "knowledge",
                "passages": [_doc(corpus[d], anchors.get(d, 0)) for d, _ in window],
                "label": True,
            }
        )
        out.append(
            {
                "gate": "sufficiency",
                "question": question,
                "intent": "knowledge",
                "passages": [_doc(corpus[d]) for d in decoys],
                "label": False,
            }
        )
        doc_id = cited[0]
        rationale = claim["evidence"][str(doc_id)][0]
        sentences = corpus[doc_id]["abstract"]
        quoted = " ".join(sentences[i] for i in rationale.get("sentences", [])[:2])
        verdict = str(rationale.get("label") or "").upper()
        evidence = [_doc(corpus[doc_id]), _doc(corpus[decoys[0]])]
        answer_word = "No. " if verdict == "CONTRADICT" else "Yes. "
        grounded = f"{answer_word}The study reports: {quoted} [1]"
        out.append(
            {
                "gate": "accept",
                "question": question,
                "answer": grounded,
                "passages": evidence,
                "label": True,
                "kind": "grounded",
            }
        )
        out.append(
            {
                "gate": "accept",
                "question": question,
                "answer": f"{answer_word}The study reports: {quoted} [2]",
                "passages": evidence,
                "label": False,
                "kind": "miscited",
            }
        )
        flipped = (
            f"Yes. It is true that {claim['claim'].rstrip('.')} [1]."
            if verdict == "CONTRADICT"
            else f"No. It is not true that {claim['claim'].rstrip('.')} [1]."
        )
        out.append(
            {
                "gate": "accept",
                "question": question,
                "answer": flipped,
                "passages": evidence,
                "label": False,
                "kind": "contradicted",
            }
        )
    return out


def several_citation_examples(
    examples: list[dict[str, Any]], seed: int, count: int = 60
) -> list[dict[str, Any]]:
    single = [e for e in examples if e["gate"] == "accept" and e.get("kind") == "grounded"]
    rng = random.Random(seed)
    out: list[dict[str, Any]] = []
    for size in (4, 8):
        for _ in range(count if len(single) >= size else 0):
            parts = rng.sample(single, size)
            wrong = rng.randrange(size)
            passages: list[dict[str, str]] = []
            good, bad = [], []
            for position, part in enumerate(parts):
                own = len(passages) + 1
                passages += part["passages"]
                sentence = str(part["answer"]).rsplit("[1]", 1)[0]
                good.append(f"{sentence}[{own}]")
                bad.append(f"{sentence}[{own + 1 if position == wrong else own}]")
            for lines, label in ((good, True), (bad, False)):
                out.append(
                    {
                        "gate": "accept",
                        "question": " ".join(str(part["question"]) for part in parts),
                        "answer": "\n".join(lines),
                        "passages": passages,
                        "label": label,
                        "kind": f"{size}_citations_{'grounded' if label else 'miscited'}",
                        "size": size,
                    }
                )
    return out


def choose_two_bars(
    samples: list[tuple[float, float, bool, int]], *, false_positive_cost: float
) -> dict[str, Any]:
    if not samples:
        return {"threshold": None, "reason": "no labelled samples"}
    counts = Counter(size for *_rest, size in samples)
    grid = [step / 40 for step in range(1, 40)]

    def cost(bars: tuple[float, float]) -> float:
        total = 0.0
        for overall, cited, label, size in samples:
            passed = overall >= bars[0] and cited >= bars[1]
            if passed != label:
                total += (1.0 if label else false_positive_cost) / counts[size]
        return total

    accept, citation = min(product(grid, grid), key=cost)
    wrong = [
        (passed, label)
        for overall, cited, label, _size in samples
        if (passed := overall >= accept and cited >= citation) != label
    ]
    positives = sum(1 for _o, _c, label, _s in samples if label)
    return {
        "threshold": accept,
        "citation_threshold": citation,
        "false_positives": sum(1 for passed, _label in wrong if passed),
        "false_negatives": sum(1 for passed, _label in wrong if not passed),
        "accuracy": (len(samples) - len(wrong)) / len(samples),
        "samples": len(samples),
        "positives": positives,
        "negatives": len(samples) - positives,
    }


def _abstract(row: dict[str, Any]) -> str:
    return " ".join(row.get("abstract") or [])


def _doc(row: dict[str, Any], start: int = 0) -> dict[str, str]:
    sentences = list(row.get("abstract") or [])
    return {
        "title": str(row.get("title") or row.get("doc_id")),
        "text": " ".join(sentences[start:] or sentences),
    }


def ask(decider: Any, example: dict[str, Any]) -> list[tuple[Any, ...]]:
    from pheasant.assistant import decisions
    from pheasant.assistant.workflows import decision_gates as gates

    passages = [
        _passage(i, str(p.get("title") or f"passage {i}"), str(p.get("text") or "")[:700])
        for i, p in enumerate(example["passages"], start=1)
    ]
    question = str(example["question"])
    if example["gate"] == "sufficiency":
        intent = str(example.get("intent") or "knowledge")
        result = decider.decide(
            gates.evidence_input(question, intent, passages, {}),
            [decisions.predicate("sufficient", gates.SUFFICIENCY + gates.CRITERIA.get(intent, ""))],
        )
        return [(result.probability("sufficient"), bool(example["label"]))]
    if example["gate"] == "relevance":
        result = decider.decide(
            gates.evidence_input(question, "knowledge", passages, {}),
            gates._relevance_questions(len(passages)),
        )
        return [
            (result.probability(f"relevant_{i}"), bool(label))
            for i, label in enumerate(example["labels"], start=1)
        ]
    if example["gate"] == "accept":
        lines = [f"QUESTION: {question}", "", "ANSWER:", str(example["answer"]), "", "PASSAGES:"]
        answer = str(example["answer"])
        shown = range(1, len(example["passages"]) + 1)
        if example.get("size"):
            shown = [i for i in shown if f"[{i}]" in answer]
        for i in shown:
            passage = example["passages"][i - 1]
            lines += [
                f"[{i}] {passage.get('title') or ''}",
                str(passage.get("text") or "")[:4000],
                "",
            ]
        questions = gates.acceptance_questions(decider, answer, list(shown))
        result = decider.decide("\n".join(lines), questions)
        both = min(result.probability("grounded"), result.probability("responsive"))
        if decider.citation_threshold is None:
            return [(both, bool(example["label"]))]
        cited = gates.citation_support(result, questions).values()
        if None in cited:
            return []
        size = int(example.get("size") or 1)
        return [(both, min(cited, default=1.0), bool(example["label"]), size)]
    raise ValueError(f"unknown gate {example['gate']!r}")


GATE_SETTING = {
    "sufficiency": "sufficient_threshold",
    "relevance": "relevant_threshold",
    "accept": "accept_threshold",
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Set the Decisions gates' thresholds from labelled examples.\n"
            "\n"
            "The Decisions API returns probabilities; ``assistant.decisions`` acts on them\n"
            "through thresholds, and the API's own guidance is the rule this script\n"
            "enforces: set a threshold from labelled examples and the cost of each kind of\n"
            "mistake, never from the model agreeing with itself.\n"
            "\n"
            "It asks **the questions the workflow asks**, built by the same functions\n"
            "(``decision_gates.evidence_input``, ``SUFFICIENCY``/``CRITERIA``,\n"
            "``_relevance_questions``, ``GROUNDED``/``RESPONSIVE``), so a threshold\n"
            "calibrated here is a threshold for the prompts that run.\n"
            "\n"
            "Two sources of labels:\n"
            "\n"
            "``--scifact DIR``\n"
            "    SciFact's expert annotations (the benchmark ``fetch_benchmark_corpus.py``\n"
            "    already uses), turned into labels for all three gates:\n"
            "\n"
            "    * **relevance** — a claim's annotated documents are relevant; the\n"
            "      unannotated abstracts that share the most words with it are the\n"
            "      negatives. Hard negatives on purpose — they are what retrieval returns\n"
            "      — and approximate: SciFact is sparsely judged, so an unannotated\n"
            "      document is *probably*, not certainly, irrelevant.\n"
            '    * **sufficiency** — "is it true that <claim>?" over a window holding the\n'
            "      annotated document (sufficient: an expert says it settles the claim)\n"
            "      versus a window of decoys alone (insufficient).\n"
            "    * **acceptance** — an answer quoting the expert's rationale sentences and\n"
            "      citing their document (accepted); the same sentences cited to a decoy\n"
            "      (rejected: miscitation); and an answer asserting the claim where the\n"
            "      expert's label is CONTRADICT, or denying it where it is SUPPORT\n"
            "      (rejected: the cited passage says the opposite).\n"
            "\n"
            "``--labels FILE``\n"
            "    Your own JSONL, one example per line::\n"
            "\n"
            '        {"gate": "sufficiency", "question": "...", "intent": "knowledge",\n'
            '         "passages": [{"title": "...", "text": "..."}], "label": true}\n'
            '        {"gate": "relevance", "question": "...", "passages": [...],\n'
            '         "labels": [true, false, ...]}\n'
            '        {"gate": "accept", "question": "...", "answer": "... [1]",\n'
            '         "passages": [{"title": "...", "text": "..."}], "label": false}\n'
            "\n"
            "Costs say which mistake is worse and default to the workflow's: pruning a\n"
            "passage the answer needed costs five times reading one it did not; calling\n"
            "thin evidence sufficient, or accepting a bad answer, costs twice the extra\n"
            "round or rewrite the opposite mistake buys.\n"
            "\n"
            "Network: this calls the Decisions API (``OPENAI_API_KEY``), and ``--scifact``\n"
            "downloads SciFact once into ``--cache``. Run it where the key lives — for the\n"
            "lab, inside the api container.\n"
        ),
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument("--scifact", type=Path, help="cache directory for the SciFact release")
    parser.add_argument("--claims", type=int, default=60)
    parser.add_argument("--seed", type=int, default=20261020)
    parser.add_argument("--labels", type=Path, help="your own labelled JSONL")
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--base-url", default=None)
    parser.add_argument(
        "--api",
        choices=("decisions", "systemone"),
        default="decisions",
        help="systemone: Microsoft-Decision-1 on Azure AI Foundry (--base-url is the resource, "
        "--model its deployment name)",
    )
    parser.add_argument(
        "--api-key-env",
        default="OPENAI_API_KEY",
        help="the variable holding the key, e.g. AZURE_FOUNDRY_API_KEY",
    )
    parser.add_argument("--relevance-fn-cost", type=float, default=5.0)
    parser.add_argument("--sufficiency-fp-cost", type=float, default=2.0)
    parser.add_argument("--accept-fp-cost", type=float, default=2.0)
    parser.add_argument(
        "--citations",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="also ask whether each cited passage states its claim, and set citation_threshold; "
        "on for --api systemone",
    )
    parser.add_argument("--parallel", type=int, default=1, help="requests in flight at once")
    parser.add_argument("--out", type=Path, help="write samples and results as JSON here")
    args = parser.parse_args()

    sys.path.insert(0, str(REPO / "src"))
    from pheasant.assistant.decisions import Decider, DecisionUnavailable, choose_threshold

    key = os.environ.get(args.api_key_env)
    if not key:
        parser.error(f"{args.api_key_env} is not set")
    examples: list[dict[str, Any]] = []
    if args.scifact:
        examples += scifact_examples(args.scifact, args.claims, args.seed)
    if args.labels:
        examples += [
            json.loads(line) for line in args.labels.read_text("utf-8").splitlines() if line
        ]
    if not examples:
        parser.error("give --scifact and/or --labels")

    citations = args.api == "systemone" if args.citations is None else args.citations
    if citations:
        examples += several_citation_examples(examples, args.seed)
    decider = Decider(
        api_key=key,
        model=args.model,
        base_url=args.base_url,
        api=args.api,
        timeout=30.0,
        citation_threshold=0.0 if citations else None,
    )
    samples: dict[str, list[tuple[Any, ...]]] = {gate: [] for gate in GATE_SETTING}
    kinds: Counter[str] = Counter()
    failures = 0
    started = time.perf_counter()

    def judged(example: dict[str, Any]) -> list[tuple[Any, ...]] | DecisionUnavailable:
        try:
            return ask(decider, example)
        except DecisionUnavailable as exc:
            return exc

    with ThreadPoolExecutor(max(1, args.parallel)) as pool:
        answers = list(pool.map(judged, examples))
    for example, found in zip(examples, answers, strict=True):
        if isinstance(found, DecisionUnavailable):
            failures += 1
            print(f"  unavailable: {found}", file=sys.stderr)
            continue
        samples[example["gate"]] += [row for row in found if row[0] is not None]
        kinds[f"{example['gate']}:{example.get('kind', 'label')}"] += 1
    costs = {
        "relevance": {"false_negative_cost": args.relevance_fn_cost},
        "sufficiency": {"false_positive_cost": args.sufficiency_fp_cost},
        "accept": {"false_positive_cost": args.accept_fp_cost},
    }
    results = {
        gate: choose_two_bars(samples[gate], **costs[gate])
        if citations and gate == "accept"
        else choose_threshold(samples[gate], **costs[gate])
        for gate in GATE_SETTING
    }
    print(
        f"{len(examples)} labelled examples, {failures} unavailable, "
        f"{time.perf_counter() - started:.1f}s; {dict(kinds)}"
    )
    print()
    for gate, best in results.items():
        if best.get("threshold") is None:
            print(f"{gate:<12} no samples")
            continue
        label_at = 2 if "citation_threshold" in best else 1
        positives = sorted(row[0] for row in samples[gate] if row[label_at])
        negatives = sorted(row[0] for row in samples[gate] if not row[label_at])
        print(
            f"{gate:<12} threshold={best['threshold']:.3f}  accuracy={best['accuracy']:.3f}  "
            f"FP={best['false_positives']} FN={best['false_negatives']}  "
            f"(n={best['samples']}: {best['positives']}+ / {best['negatives']}-; "
            f"median p+={_median(positives):.2f}, p-={_median(negatives):.2f})"
        )
    print("\nassistant:\n  decisions:")
    for gate, best in results.items():
        if best.get("threshold") is not None:
            print(f"    {GATE_SETTING[gate]}: {best['threshold']:.3f}")
        if best.get("citation_threshold") is not None:
            print(f"    citation_threshold: {best['citation_threshold']:.3f}")
    if args.out:
        args.out.write_text(
            json.dumps({"results": results, "samples": samples, "kinds": kinds}, indent=1),
            encoding="utf-8",
        )
    return 0


def _median(values: list[float]) -> float:
    if not values:
        return float("nan")
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


if __name__ == "__main__":
    raise SystemExit(main())
