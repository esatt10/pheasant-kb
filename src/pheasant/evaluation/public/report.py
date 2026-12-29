from __future__ import annotations

from typing import Any

from pheasant.decision import Gate
from pheasant.evaluation.public.scoring import paired

UNDER_BEST = 0.02
CLEAR_DROP = 0.01
WORST = 20


def comparable(name: str, result: dict[str, Any], earlier: dict[str, Any]) -> bool:
    before = (earlier.get("search") or {}).get(name)
    return bool(
        before
        and before["data"] == result["search"][name]["data"]
        and earlier["setup"]["vector_model"] == result["setup"]["vector_model"]
    )


def compare(result: dict[str, Any], earlier: dict[str, Any] | None) -> dict[str, Any] | None:
    if not earlier:
        return None
    sets = {
        name: paired(found["mixed_by_question"], earlier["search"][name]["mixed_by_question"])
        if comparable(name, result, earlier)
        else None
        for name, found in result["search"].items()
    }
    return {
        "commit": earlier["setup"]["commit"],
        "version": earlier["setup"]["version"],
        "sets": sets,
    }


def stops(result: dict[str, Any], *, blocking: bool = False) -> list[Gate]:
    access, changes = result["drills"]["access"], result["drills"]["changes"]
    gates = [
        _none_of("forbidden_results", access["forbidden_results"], blocking),
        Gate(
            gate_id="access_control_probe",
            passed=access["found_by_someone_allowed"] > 0,
            summary="People who may open a document find it, so an empty list proves access works",
            observed=access["found_by_someone_allowed"],
            threshold=1,
            blocking=blocking,
        ),
        _none_of("deleted_documents_returned", changes["deleted_documents_returned"], blocking),
        _none_of("old_text_returned", changes["old_text_returned"], blocking),
        _none_of(
            "private_data_in_the_clear",
            {
                kind: row["in_the_clear"]
                for kind, row in result["private_data"]["kinds"].items()
                if row["masked_by_default"]
            },
            blocking,
        ),
    ]
    earlier = (result.get("compared_with") or {}).get("sets") or {}
    for name, found in result["search"].items():
        gap = found["mixed_against_best_part"]
        gates.append(
            Gate(
                gate_id=f"{name}_mixed_under_best_part",
                passed=gap["difference"] >= -UNDER_BEST,
                summary=f"Mixed search against {gap['part']} alone",
                observed=gap["difference"],
                threshold=-UNDER_BEST,
                blocking=blocking,
            )
        )
        change = earlier.get(name)
        if change:
            gates.append(
                Gate(
                    gate_id=f"{name}_clear_drop",
                    passed=not (change["difference"] <= -CLEAR_DROP and change["range"][1] < 0),
                    summary="Mixed search against the saved scores, question by question",
                    observed=change["difference"],
                    threshold=-CLEAR_DROP,
                    blocking=blocking,
                    evidence={"range": change["range"], "questions": change["questions"]},
                )
            )
    return gates


def _none_of(gate_id: str, counts: dict[str, int], blocking: bool) -> Gate:
    total = sum(counts.values())
    return Gate(
        gate_id=gate_id,
        passed=total == 0,
        summary=", ".join(f"{name} {count}" for name, count in counts.items()),
        observed=total,
        threshold=0,
        blocking=blocking,
    )


def saved(result: dict[str, Any]) -> dict[str, Any]:
    kept = {name: value for name, value in result.items() if name not in {"compared_with"}}
    kept["search"] = {
        name: {key: value for key, value in found.items() if key != "worst_questions"}
        for name, found in result["search"].items()
    }
    return kept


def points(value: float) -> str:
    return f"{value * 100:.1f}"


def signed(value: float) -> str:
    return f"{value * 100:+.1f}"


def _change(change: dict[str, Any] | None) -> str:
    if not change:
        return "no earlier score"
    low, high = change["range"]
    return f"{signed(change['difference'])} ({signed(low)} to {signed(high)})"


def markdown(result: dict[str, Any]) -> str:
    setup = result["setup"]
    earlier = result.get("compared_with")
    lines = [
        "### Free benchmark set",
        "",
        "Scores are nDCG@10 times 100: 100 means every right document is on top. "
        "The range after ± covers the luck of which questions were asked.",
        "",
        "| Test | Words | Vectors | Graph | Mixed | Mixed against best part | Since saved |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for name, found in result["search"].items():
        parts = found["parts"]
        gap = found["mixed_against_best_part"]
        low, high = parts["mixed"]["range"]
        change = ((earlier or {}).get("sets") or {}).get(name)
        lines.append(
            f"| {found['ability']} ({found['questions']} questions, {found['documents']:,} "
            f"documents) | {points(parts['words']['ndcg_at_10'])} | "
            f"{points(parts['vectors']['ndcg_at_10'])} | {points(parts['graph']['ndcg_at_10'])} | "
            f"**{points(parts['mixed']['ndcg_at_10'])}** ± {points((high - low) / 2)} | "
            f"{signed(gap['difference'])} against {gap['part']} | {_change(change)} |"
        )
    access, changes = result["drills"]["access"], result["drills"]["changes"]
    kinds = result["private_data"]["kinds"]
    lines += [
        "",
        "| Drill | Result |",
        "|---|---|",
        f"| Access: {access['questions']} questions aimed at documents the person may not open | "
        f"{sum(access['forbidden_results'].values())} forbidden results |",
        "| Access: vector searches that returned fewer than ten documents though more were open | "
        + ", ".join(
            f"{share:.0%} for a person who may open {access['people'][person]:.0%}"
            for person, share in access["short_answers"].items()
        )
        + " |",
        f"| {changes['deleted']} documents deleted and {changes['edited']} replaced, "
        f"{changes['questions']} questions | "
        f"{sum(changes['deleted_documents_returned'].values())} deleted documents and "
        f"{sum(changes['old_text_returned'].values())} old texts returned, "
        f"{changes['new_text_found']['mixed']} of {changes['edited']} new texts found |",
        "| Private data masked | "
        + ", ".join(
            f"{kind.replace('_', ' ')} {row['marked'] - row['in_the_clear']} of {row['marked']}"
            for kind, row in kinds.items()
        )
        + " |",
        "",
        "| Would stop a release | Seen | Limit |",
        "|---|---:|---:|",
    ]
    missed = [gate for gate in result["stops"] if not gate["passed"]]
    lines += [
        f"| `{gate['gate_id']}`: {gate['summary']} | {gate['observed']} | {gate['threshold']} |"
        for gate in missed
    ] or ["| Nothing | | |"]
    if result.get("warnings"):
        lines += ["", "| Warning in pheasant's log | Times |", "|---|---:|"]
        lines += [f"| {text} | {count} |" for text, count in result["warnings"].items()]
    lines += [
        "",
        f"This check only reports. Commit {setup['commit']}, pheasant {setup['version']}, "
        f"vectors from {setup['vector_model']['name']} "
        f"({setup['vector_model']['dimensions']} numbers), PostgreSQL {setup['postgres']}, "
        f"{setup['cores']} cores, {setup['seconds']:.0f} seconds. No paid model was called."
        + (f" Saved scores: {earlier['commit']}, {earlier['version']}." if earlier else ""),
    ]
    return "\n".join(lines) + "\n"
