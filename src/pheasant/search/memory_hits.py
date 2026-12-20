from __future__ import annotations

from typing import Any

from pheasant.artifacts.policy import PREFER_SHARE, describe, resolve


def annotate_memory(
    results: list[dict[str, Any]],
    memory_index: dict[str, dict[str, Any]],
    policy: Any,
) -> None:
    for item in results:
        record = resolve(item, memory_index)
        if record is None:
            continue
        item["memory"] = describe(record)
        item["artifact"] = {**item["memory"], "semantic_type": record.get("kind", "fact")}
        provenance = item.get("provenance")
        if isinstance(provenance, dict):
            provenance["memory"] = True
    _ = policy


def prefer_memory(
    text_results: list[dict[str, Any]],
    vector_results: list[dict[str, Any]],
    graph_results: list[dict[str, Any]],
    memory_index: dict[str, dict[str, Any]],
    max_results: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    reserved = max(1, int(max_results * PREFER_SHARE))

    def promote(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        remembered = [r for r in results if resolve(r, memory_index) is not None]
        if not remembered:
            return results
        rest = [r for r in results if resolve(r, memory_index) is None]
        return remembered[:reserved] + rest + remembered[reserved:]

    return promote(text_results), promote(vector_results), promote(graph_results)
