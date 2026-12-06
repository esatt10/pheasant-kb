"""Score a saved evidence report against facts labeled in a frozen snapshot."""

from __future__ import annotations

from collections import Counter, defaultdict
from math import isfinite
from typing import Any

from pydantic import Field

from pheasant_gtm.catalog import Model, Scalar, words
from pheasant_gtm.sources import host


class Fact(Model):
    field: str
    value: Scalar
    url: str
    quote: str | None = None
    relation: str | None = None


class Labels(Model):
    snapshot: str
    facts: list[Fact] = Field(min_length=1)
    excluded_technologies: list[str] = Field(default_factory=list)
    collection_budget: int | None = Field(default=None, ge=0)


def _value_key(value: Scalar) -> tuple[type, Scalar]:
    return type(value), words(value) if isinstance(value, str) else value


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def _values(report: dict, labels: Labels) -> dict:
    answer = defaultdict(dict)
    scored = {fact.field for fact in labels.facts}
    for key, field in report["fields"].items():
        if (
            key not in scored
            or key == "technology_stack"
            or field.get("status") not in {"observed", "derived"}
        ):
            continue
        for item in field.get("items") or [field]:
            if type(item["value"]) in {str, int, float, bool}:
                answer[key][(_value_key(item["value"]), None)] = item.get("evidence", [])
    if "technology_stack" in scored:
        typed = any(fact.relation for fact in labels.facts if fact.field == "technology_stack")
        for edge in report["technology_edges"]:
            key = (_value_key(edge["name"]), edge["relation"] if typed else None)
            answer["technology_stack"].setdefault(key, []).extend(edge["evidence"])
    return answer


def score(report: dict, labels: Labels, *, model_cost: float | None = None) -> dict:
    if model_cost is not None and (not isfinite(model_cost) or model_cost < 0):
        raise ValueError("model cost must be a finite, nonnegative amount")
    expected = defaultdict(lambda: defaultdict(set))
    for row in labels.facts:
        expected[row.field][(_value_key(row.value), row.relation)].add((row.url, row.quote))
    predictions = _values(report, labels)
    metrics = {}
    good_citations = citations = matched = 0
    admitted = (
        {
            source["url"]
            for source in report["source_outcomes"]
            if source["attributed"] and not source["quarantined"]
        }
        if "source_outcomes" in report
        else None
    )
    reference_count = acquired_count = extracted_count = 0
    for field, truth in sorted(expected.items()):
        observed = predictions[field]
        hits = truth.keys() & observed.keys()
        matched += len(hits)
        reference_count += len(truth)
        for key, values in observed.items():
            sources = truth.get(key, set())
            for value in values:
                citations += 1
                if any(
                    value["url"] == url and (quote is None or quote == value["quote"])
                    for url, quote in sources
                ):
                    good_citations += 1
        metrics[field] = {
            "correct": len(hits),
            "expected": len(truth),
            "predicted": len(observed),
            "precision": _ratio(len(hits), len(observed)),
            "recall": _ratio(len(hits), len(truth)),
        }
        if admitted is not None:
            acquired = {
                key for key, sources in truth.items() if any(url in admitted for url, _ in sources)
            }
            extracted = acquired & hits
            acquired_count += len(acquired)
            extracted_count += len(extracted)
            metrics[field].update(
                admitted_facts=len(acquired),
                acquisition_recall=_ratio(len(acquired), len(truth)),
                extraction_recall=_ratio(len(extracted), len(acquired)),
            )
    forbidden = {words(name) for name in labels.excluded_technologies}
    forbidden_hits = sorted(
        {edge["name"] for edge in report["technology_edges"] if words(edge["name"]) in forbidden}
    )
    attempts = report["crawl_coverage"]["collection_budget_used"]
    linking = report.get("technology_linking", {})
    attempted = linking.get("decision_questions", 0)
    return {
        "snapshot": labels.snapshot,
        "fields": metrics,
        **(
            {
                "acquisition_recall": _ratio(acquired_count, reference_count),
                "extraction_recall": _ratio(extracted_count, acquired_count),
            }
            if admitted is not None
            else {}
        ),
        "citation_precision": _ratio(good_citations, citations),
        "correct_values_per_fetch": _ratio(matched, attempts),
        "collection_attempts": attempts,
        "budget_passed": labels.collection_budget is None or attempts <= labels.collection_budget,
        "cost_per_correct_value": round(model_cost / matched, 6)
        if model_cost is not None and matched
        else None,
        "excluded_technology_hits": forbidden_hits,
        "abstain_rate": _ratio(attempted - len(linking.get("proposals", [])), attempted),
    }


def review_candidates(reports: list[dict[str, Any]], minimum: int = 3) -> list[dict]:
    """Group the reviewed workflow's unresolved labels by distinct company."""
    companies = defaultdict(set)
    options = defaultdict(Counter)
    for report in reports:
        if not report.get("website"):
            continue
        for row in report.get("technology_linking", {}).get("unresolved", []):
            label = words(row["alias"])
            if not label:
                continue
            companies[label].add(report.get("configured_domain") or host(report["website"]))
            options[label].update(item["name"] for item in row["choices"])
    return [
        {
            "alias": alias,
            "company_count": len(origins),
            "candidates": [name for name, _ in options[alias].most_common()],
            "status": "review",
        }
        for alias, origins in sorted(companies.items())
        if len(origins) >= minimum
    ]
