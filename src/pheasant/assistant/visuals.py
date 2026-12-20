from __future__ import annotations

from typing import Any

from pheasant.assistant import visual_dialect, visual_prompt, visual_specs
from pheasant.assistant.providers import ProviderError
from pheasant.assistant.visual_export import to_markdown, to_mermaid
from pheasant.assistant.visual_prompt import DIAGRAM_SYSTEM
from pheasant.assistant.visual_specs import KINDS, MAX_NODES, normalize_kind

__all__ = [
    "DIAGRAM_SYSTEM",
    "KINDS",
    "MAX_NODES",
    "build_diagram",
    "declined",
    "graph_diagram",
    "validate_spec",
]

MIN_GROUNDED = 0.5

DIAGRAM_OUTPUT_TOKENS = 8192

_CALL_FAILURES = (ProviderError, OSError, ValueError)


def build_diagram(
    request: str,
    citations: list[dict],
    llm: Any,
    *,
    prompt: str,
    kind: str | None = None,
    evidence: dict[int, str] | None = None,
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    pinned = normalize_kind(kind)
    valid = sorted({int(c["index"]) for c in citations if c.get("index") is not None})
    system = visual_prompt.system(pinned)
    budget = max(
        int(max_output_tokens or 0),
        int(getattr(llm, "max_output_tokens", 0) or 0),
        DIAGRAM_OUTPUT_TOKENS,
    )
    turn = visual_prompt.user(prompt, request, valid)
    raw, failure = _ask(llm, system, turn, budget)
    if failure is not None:
        record_model_outcome(llm, "no_reply")
        return declined(f"the model did not return a diagram ({failure})", retryable=True)
    result = _read(raw, citations, pinned, evidence)
    if _readable(result):
        record_model_outcome(llm, "drawn" if result["status"] == "ok" else "ungrounded")
        return result

    problem = result.get("reason") or "it was not a diagram"
    repaired_raw, failure = _ask(
        llm, system, visual_prompt.repair(prompt, request, valid, raw, problem), budget
    )
    if failure is None:
        repaired = _read(repaired_raw, citations, pinned, evidence)
        if _readable(repaired):
            record_model_outcome(llm, "repaired" if repaired["status"] == "ok" else "ungrounded")
            return repaired
    record_model_outcome(llm, "unreadable")
    return result


def _ask(llm: Any, system: str, turn: str, budget: int) -> tuple[str | None, str | None]:
    try:
        return llm.complete(system, turn, max_output_tokens=budget, json_mode=True), None
    except _CALL_FAILURES as exc:
        return None, str(exc) or type(exc).__name__


def _read(
    raw: str | None,
    citations: list[dict],
    pinned: str | None,
    evidence: dict[int, str] | None,
) -> dict[str, Any]:
    parsed = visual_dialect.extract(raw)
    if parsed is None:
        return declined("the model did not return a diagram")
    spec = visual_dialect.normalize(parsed, kind=pinned)
    if pinned:
        spec["kind"] = pinned
    return validate_spec(spec, citations, source="model", evidence=evidence)


def _readable(result: dict[str, Any]) -> bool:
    return result.get("status") == "ok" or "grounding" in result


def record_model_outcome(llm: Any, outcome: str) -> None:
    from pheasant.telemetry import metrics

    metrics.REGISTRY.inc(
        "pheasant_assistant_visual_model_total",
        provider=str(getattr(llm, "provider", "") or "unknown"),
        outcome=outcome,
    )


def validate_spec(
    spec: dict[str, Any],
    citations: list[dict],
    *,
    source: str = "model",
    evidence: dict[int, str] | None = None,
) -> dict[str, Any]:
    valid = {int(c["index"]) for c in citations if c.get("index") is not None}
    kind = normalize_kind(spec.get("kind")) or "flow"
    checked = visual_specs.check(spec, valid, kind=kind, evidence=evidence)
    if isinstance(checked, str):
        return declined(checked)

    elements = visual_specs.elements(checked)
    cited = sum(1 for element in elements if not element["inferred"])
    ratio = cited / len(elements)
    if ratio < MIN_GROUNDED:
        return declined(
            f"only {cited} of {len(elements)} elements could be tied to a passage",
            grounding={"cited": cited, "inferred": len(elements) - cited, "ratio": ratio},
        )
    used = sorted({n for element in elements for n in element["cites"]})
    diagram = {
        "kind": kind,
        "title": visual_specs.label(spec.get("title"), 120) or "Diagram",
        "summary": visual_specs.label(spec.get("summary"), 300),
        **{key: value for key, value in checked.items() if key != "kind"},
    }
    viewpoint = visual_specs.label(spec.get("viewpoint"), 80)
    if viewpoint:
        diagram["viewpoint"] = viewpoint
    visual: dict[str, Any] = {
        "type": "diagram",
        "status": "ok",
        "source": source,
        "diagram": diagram,
        "citations": used,
        "grounding": {"cited": cited, "inferred": len(elements) - cited, "ratio": ratio},
        "mermaid": to_mermaid(diagram),
    }
    markdown = to_markdown(diagram)
    if markdown:
        visual["markdown"] = markdown
    return visual


def declined(reason: str, **extra: Any) -> dict[str, Any]:
    return {"type": "diagram", "status": "declined", "reason": reason, **extra}


def graph_diagram(citations: list[dict], facts: list[dict]) -> dict[str, Any]:
    by_node = {c.get("node_id"): int(c["index"]) for c in citations if c.get("node_id")}
    ids: dict[str, str] = {}
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    def node_for(graph_id: str, label: str, cite: int | None) -> str:
        if graph_id in ids:
            return ids[graph_id]
        local = f"n{len(ids) + 1}"
        ids[graph_id] = local
        nodes.append({"id": local, "label": label, "cites": [cite] if cite else []})
        return local

    for fact in facts:
        cite = by_node.get(fact.get("subject_id"))
        if cite is None:
            continue
        source = node_for(str(fact["subject_id"]), str(fact.get("subject") or ""), cite)
        target = node_for(
            str(fact["object_id"]), str(fact.get("object") or ""), by_node.get(fact["object_id"])
        )
        edges.append(
            {"from": source, "to": target, "label": fact.get("predicate") or "", "cites": [cite]}
        )
    for node in nodes:
        if not node["cites"]:
            node["cites"] = sorted(
                {c for edge in edges if edge["to"] == node["id"] for c in edge["cites"]}
            )
    spec = {
        "kind": "concept",
        "title": "What the cited sources connect to",
        "summary": "Relationships the index recorded between the cited sources.",
        "nodes": nodes,
        "edges": edges,
    }
    return validate_spec(spec, citations, source="graph")
