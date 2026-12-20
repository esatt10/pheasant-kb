from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from typing import Any

from pheasant.assistant import compose_review
from pheasant.assistant.chat import short_reason
from pheasant.assistant.providers import ProviderError
from pheasant.assistant.workflows import WorkflowStep

COMPOSE_DEFAULTS: dict[str, Any] = {
    "staged_retrieval": False,
    "defer_graph_until_insufficient": False,
    "combine_grade_and_answer": False,
    "planned_queries": 24,
    "followup_queries": 4,
    "per_query_results": 10,
    "max_context_passages": 64,
    "passages_per_document": "auto",
    "document_fraction": 0.25,
    "document_floor": 2,
    "document_window_share": 0.75,
    "scale_document_chars": True,
    "chars_per_passage": 4000,
    "expand_per_node": 2,
    "passage_chars": 12_000,
    "code_passage_chars": 24_000,
    "context_budget_chars": 400_000,
    "max_output_tokens": 24_000,
}

PLANNER_COMPOSE_RULE = """
- This request composes a new artifact from many documented parts. List the \
components it needs and plan ONE query per component, each naming that \
component exactly as the corpus vocabulary spells it, in full. When the \
documents in scope are listed and one of them is that component's own page, \
add that document's name to the query too. Breadth across components matters \
more than depth on any one."""


REVISE_RULE = """

REVISION: the question lists changes to the artifact given after the passages \
as DRAFT TO CORRECT. Return the WHOLE artifact again, complete, with the same \
files each in its own fenced code block, making exactly the changes the \
question asks for and keeping every other line of the draft as it is. Where \
the passages do not document what a change needs, keep the draft's version of \
that part and say so after the artifact; never drop a component the draft has \
unless the question asks for it to go."""


def revision_draft(options: dict) -> str:
    return str(options.get("compose_draft") or "").strip()


def documents_in_scope(retriever: Any) -> str:
    read = getattr(retriever, "document_names", None)
    names = read() if callable(read) else []
    return f"\nDocuments in scope, by name: {', '.join(names)}" if names else ""


def document_quota(chunk_count: int | None, options: dict) -> int | None:
    cap = options.get("passages_per_document")
    if isinstance(cap, bool):
        return None
    if isinstance(cap, int):
        return cap if cap > 0 else None
    if str(cap or "").lower() != "auto":
        return None
    limit = int(options["max_context_passages"])
    floor = max(1, int(options.get("document_floor") or 2))
    ceiling = max(floor, int(limit * float(options.get("document_window_share") or 0.75)))
    if not chunk_count:
        return floor
    fraction = float(options.get("document_fraction") or 0.25)
    return max(floor, min(ceiling, math.ceil(chunk_count * fraction)))


def document_sizes(retriever: Any, passages: list, options: dict) -> dict[str, int]:
    if str(options.get("passages_per_document") or "").lower() != "auto":
        return {}
    read = getattr(retriever, "metadata", None)
    node_ids = list(dict.fromkeys(str(p.node_id) for p in passages if getattr(p, "node_id", None)))
    if not callable(read) or not node_ids:
        return {}
    try:
        shapes = read(node_ids)
    except Exception:  # noqa: BLE001 - sizes refine the window, never block it
        return {}
    return {node: int(meta.get("chunk_count") or 0) for node, meta in shapes.items()}


_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[._/][A-Za-z0-9]+)+")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{3,}")


def own_pages_first(passages: list, texts: list[str]) -> list:
    names = {match.group(0) for text in texts for match in _NAME.finditer(text or "")}
    words = {match.group(0).lower() for text in texts for match in _WORD.finditer(text or "")}
    if not names and not words:
        return passages
    first, rest, seen = [], [], set()
    for passage in passages:
        key = str(getattr(passage, "node_id", "") or passage.key())
        title = str(getattr(passage, "relative_path", None) or getattr(passage, "title", "") or "")
        stem = title.replace("\\", "/").rsplit("/", 1)[-1].split(".", 1)[0].lower()
        if key not in seen and (
            stem in words or any(compose_review.names_page(name, title) for name in names)
        ):
            seen.add(key)
            first.append(passage)
        else:
            rest.append(passage)
    return first + rest


def synthesis_window(passages: list, options: dict, sizes: dict[str, int] | None = None) -> list:
    limit = int(options["max_context_passages"])
    if document_quota(1, options) is None:
        return passages[:limit]
    taken: dict[str, int] = {}
    quotas: dict[str, int] = {}
    window = []
    for passage in passages:
        key = str(getattr(passage, "node_id", "") or passage.key())
        if key not in quotas:
            quotas[key] = document_quota((sizes or {}).get(key), options) or limit
        if taken.get(key, 0) >= quotas[key]:
            continue
        taken[key] = taken.get(key, 0) + 1
        window.append(passage)
        if len(window) >= limit:
            break
    return window


_DECLARATION = re.compile(r'^\s*[A-Za-z_][\w-]*\s+"[^"]+"(?:\s+"[^"]+")?\s*\{', re.M)


def lost_code(draft: str, revised: str) -> bool:
    before = "\n".join(compose_review.code_blocks(draft))
    after = "\n".join(compose_review.code_blocks(revised))
    declared = len(_DECLARATION.findall(before))
    if declared:
        kinds = {kind for kind, _ in compose_review.components(before) if kind}
        kept = {kind for kind, _ in compose_review.components(after) if kind}
        return len(_DECLARATION.findall(after)) < declared or not kinds <= kept
    return len(compose_review.code_blocks(revised)) < len(compose_review.code_blocks(draft))


REVIEW_PAGES = 16


def reference_for_review(retriever: Any, answer: str, documents: dict) -> dict:
    code = "\n".join(compose_review.code_blocks(answer))
    wanted = dict.fromkeys(kind for kind, _ in compose_review.declared_components(code) if kind)

    def whole(kind: str) -> bool:
        return any(
            compose_review.names_page(kind, compose_review.page_name(document))
            and not getattr(document, "truncated", False)
            for document in documents.values()
        )

    missing = [kind for kind in wanted if not whole(kind)]
    index_of = getattr(retriever, "document_index", None)
    read = getattr(retriever, "documents", None)
    if not missing or not callable(index_of) or not callable(read):
        return {}
    index = index_of()
    ids = []
    for kind in missing:
        node_id = next(
            (i for stem, i in index.items() if compose_review.names_page(kind, stem)), None
        )
        if node_id and node_id not in ids:
            ids.append(node_id)
    if not ids:
        return {}
    try:
        pages = read(
            ids[:REVIEW_PAGES],
            max_chars=24_000,
            large_file_bytes=10**9,
            budget_chars=24_000 * REVIEW_PAGES,
        )
    except Exception:  # noqa: BLE001 - a check's extra evidence, never a blocker
        return {}
    return {f"reference:{node_id}": page for node_id, page in pages.items()}


@dataclass
class _Reviewed:
    text: str
    steps: list[WorkflowStep]


def review_artifact(
    state: dict,
    ctx: dict,
    options: dict,
    answer: str,
    documents: dict,
    system: str,
    prompt: str,
) -> _Reviewed:
    llm = ctx["llm"]
    started = time.perf_counter()
    reference = reference_for_review(ctx.get("retriever"), answer, documents)
    checked = compose_review.review(
        llm,
        state["question"],
        answer,
        documents,
        max_chars=int(options.get("context_budget_chars") or 400_000),
        reference=reference,
    )
    steps = [
        WorkflowStep(
            name="review",
            detail=checked.summary(),
            passages=len(documents),
            duration_seconds=time.perf_counter() - started,
        )
    ]
    if not checked.found():
        return _Reviewed(answer, steps)
    named = len(checked.unknown) + len(checked.issues)
    revised, step = _edit(
        llm, system, prompt, options, checked, answer, f"correcting {named} identifier(s)"
    )
    steps.append(step)
    essential = compose_review.Review(
        omitted=checked.omitted,
        unresolved=checked.unresolved,
        required=checked.required,
        types=checked.types,
    )
    if revised is None and essential.found() and essential.revision() != checked.revision():
        revised, step = _edit(
            llm,
            system,
            prompt,
            options,
            essential,
            answer,
            f"adding {len(essential.omitted)} missing component(s) and "
            f"{len(essential.unresolved) + len(essential.required)} declaration(s)",
        )
        steps.append(step)
    if revised is None:
        return _Reviewed(answer, steps)
    recheck_reference = reference_for_review(ctx.get("retriever"), revised, documents)
    recheck = compose_review.review(
        None, state["question"], revised, documents, max_chars=0, reference=recheck_reference
    )
    before = compose_review.suspects(answer, {**documents, **reference})
    introduced = [key for key in recheck.unknown if recheck.where.get(key) and key not in before]
    left = compose_review.Review(
        unresolved=recheck.unresolved,
        required=recheck.required,
        unknown=introduced,
        where={key: recheck.where[key] for key in introduced},
        types=recheck.types,
    )
    if not left.found():
        return _Reviewed(revised, steps)
    fixed, step = _edit(
        llm,
        system,
        prompt,
        options,
        left,
        revised,
        f"correcting {len(left.unresolved) + len(left.required) + len(introduced)} "
        f"reference(s) or argument(s) and {len(left.types)} type(s) the rewrite left",
    )
    steps.append(step)
    return _Reviewed(fixed or revised, steps)


def _edit(
    llm: Any,
    system: str,
    prompt: str,
    options: dict,
    checked: compose_review.Review,
    answer: str,
    what: str,
) -> tuple[str | None, WorkflowStep]:
    started = time.perf_counter()
    draft = "" if checked.no_artifact else f"\n\nDRAFT TO CORRECT:\n{answer}"
    try:
        revised = llm.complete(
            system + checked.revision(),
            prompt + draft,
            max_output_tokens=options.get("max_output_tokens"),
        )
    except ProviderError as exc:
        detail = f"rewrite unavailable ({short_reason(str(exc))}); returned as written"
        return None, WorkflowStep(name="revise", detail=detail)
    elapsed = time.perf_counter() - started
    if lost_code(answer, revised):
        detail = "the rewrite dropped part of the artifact; kept the previous version"
        return None, WorkflowStep(name="revise", detail=detail, duration_seconds=elapsed)
    return revised, WorkflowStep(
        name="revise", detail=f"rewrote the artifact {what}", duration_seconds=elapsed
    )
