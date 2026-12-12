"""Build a Harness diagram from pinned passages with the core visual validator."""

from __future__ import annotations

import json
import re
from typing import Any

from pheasant.assistant.visuals import build_diagram, validate_spec
from pheasant_harness.broker import untrusted_instructions

_VISUAL_BLOCK = "\n```pheasant-diagram\n"
_INTENT = re.compile(
    r"\b(?:diagrams?|flowcharts?|architecture\s+visuals?|(?:image|visual)\b.*?\barchitectures?)\b",
    re.I,
)


def requested(question: str) -> bool:
    return bool(_INTENT.search(question))


class _MeasuredModel:
    def __init__(self, model: Any, remaining: dict):
        self.model = model
        self.remaining = remaining
        self.spent = {"model_calls": 0, "model_tokens": 0}

    def __getattr__(self, name: str) -> Any:
        return getattr(self.model, name)

    def complete(self, system: str, user: str, **kwargs: Any) -> str:
        input_tokens = (len(system) + len(user) + 3) // 4
        cap = min(
            int(kwargs["max_output_tokens"]),
            int(self.remaining["model_tokens"] - self.spent["model_tokens"] - input_tokens),
        )
        if self.spent["model_calls"] >= self.remaining["model_calls"] or cap < 256:
            raise ValueError("model budget exhausted")
        if self.remaining["spend_usd"] <= 0:
            raise ValueError("spend budget exhausted")
        self.spent["model_calls"] += 1
        self.spent["model_tokens"] += input_tokens
        reply = self.model.complete(system, user, **{**kwargs, "max_output_tokens": cap})
        self.spent["model_tokens"] += (len(reply) + 3) // 4
        return reply


def compose(ledger: Any, llm: Any) -> tuple[str | None, str | None, dict]:
    passages = [
        e
        for e in ledger.evidence
        if e["method"] == "read"
        and e["extract"].strip()
        and not untrusted_instructions(e["extract"])
    ][:12]
    if not passages:
        return None, "There are no usable source passages for the diagram.", {}
    citations = [
        {
            "index": index,
            "title": e["locator"]["path"],
            "relative_path": e["locator"]["path"],
            "harness_evidence": e["id"],
        }
        for index, e in enumerate(passages, start=1)
    ]
    evidence = {i: e["extract"][:1800] for i, e in enumerate(passages, start=1)}
    prompt = "\n\n".join(
        f"[{i}] {citations[i - 1]['title']}\n{text}" for i, text in evidence.items()
    )
    model = _MeasuredModel(llm, ledger.remaining())
    visual = build_diagram(
        ledger.request["question"], citations, model, prompt=prompt, evidence=evidence
    )
    if visual["status"] != "ok":
        return (
            None,
            f"Could not ground the diagram: {visual.get('reason', 'no valid diagram')}",
            model.spent,
        )
    used = visual["citations"]
    title = visual["diagram"]["title"]
    lines = [f"# {title}", "", "## Sources", ""]
    lines.extend(f"- `{citations[i - 1]['relative_path']}` [{passages[i - 1]['id']}]" for i in used)
    payload = {"visual": visual, "citations": [citations[i - 1] for i in used]}
    return "\n".join(lines) + _VISUAL_BLOCK + json.dumps(payload) + "\n```\n", None, model.spent


def split(markdown: str) -> tuple[str, dict]:
    text, marker, tail = markdown.rpartition(_VISUAL_BLOCK)
    if not marker or not tail.rstrip().endswith("\n```"):
        return markdown, {}
    try:
        payload = json.loads(tail.rstrip().removesuffix("\n```"))
    except ValueError:
        return markdown, {}
    if not isinstance(payload, dict) or not isinstance(payload.get("visual"), dict):
        return markdown, {}
    visual = payload["visual"]
    citations = payload.get("citations")
    if (
        visual.get("type") != "diagram"
        or visual.get("status") != "ok"
        or not isinstance(visual.get("diagram"), dict)
        or not isinstance(citations, list)
        or not citations
        or len(citations) > 12
        or any(
            not isinstance(c, dict)
            or not isinstance(c.get("index"), int)
            or not re.fullmatch(r"E[0-9a-f]{8}", str(c.get("harness_evidence")))
            or f"[{c['harness_evidence']}]" not in text
            for c in citations
        )
    ):
        return markdown, {}
    checked = validate_spec(visual["diagram"], citations)
    if checked["status"] != "ok":
        return markdown, {}
    return text.rstrip() + "\n", {"visual": checked, "citations": citations}
