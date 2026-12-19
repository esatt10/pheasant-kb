"""Extractive, indexed-only Ask over Fluid's authorized search mask."""

from typing import Any

from pheasant.services import fluid_search


def _companion_matches(
    fluid: Any,
    actor: str,
    composition_id: str | None,
    expression: dict[str, Any] | None,
    origins: set[str] | None,
    question: str,
    target: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if len(question.strip()) > 512 or getattr(fluid, "state", None) is None:
        return []
    from pheasant.services import builder_questions

    try:
        page = builder_questions.list_builder_questions(
            fluid,
            actor,
            composition_id=composition_id,
            expression=expression,
            limit=3,
            origins=origins,
            query=question.strip(),
            target=target,
        )
    except ValueError:
        return []
    return [
        {
            k: row[k]
            for k in (
                "id",
                "question",
                "minimal_answer",
                "origin",
                "artifact_id",
                "source",
                "path",
                "revision",
                "source_digest",
                "evidence",
            )
            if k in row
        }
        for row in page.get("questions", [])
    ]


def ask(
    fluid: Any,
    actor: str,
    composition_id: str | None = None,
    question: str = "",
    limit: int = 3,
    origins: set[str] | None = None,
    *,
    expression: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> dict:
    """Return attributed excerpts and verified companion matches; refuse on drift."""
    if bool(composition_id) == (expression is not None):
        raise ValueError("provide exactly one of composition_id or expression")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question is required")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise ValueError("limit must be between 1 and 10")
    first = fluid_search.search(
        fluid,
        actor,
        composition_id,
        question,
        limit,
        origins,
        expression=expression,
        target=target,
        record_receipt=False,
    )
    citations = []
    for row in first["results"]:
        snippet = " ".join((row.get("text") or "").split())[:400].rstrip()
        if not snippet:
            continue
        citations.append(
            {
                "index": len(citations) + 1,
                "origin": row["origin"],
                "artifact_id": row["artifact_id"],
                "chunk_id": row["chunk_id"],
                "source": row["source_id"],
                "path": row["path"],
                "sha256": row["sha256"],
                "heading_path": row.get("heading_path"),
                "permitted_paths": row["permitted_paths"],
                "snippet": snippet,
            }
        )
    companion_matches = _companion_matches(
        fluid, actor, composition_id, expression, origins, question, target
    )
    if citations:
        answer = "\n".join(f"- {c['snippet']} [{c['index']}]" for c in citations)
    elif companion_matches:
        answer = "\n".join(
            f"- {m.get('minimal_answer') or m['question']} ({m['source']} / {m['path']})"
            for m in companion_matches
        )
    else:
        answer = "No eligible indexed passages matched this question."
    # Search itself rechecks scope and revisions after querying; repeat it at
    # the delivery boundary so the returned excerpts are still the same ones.
    current = fluid_search.search(
        fluid,
        actor,
        composition_id,
        question,
        limit,
        origins,
        expression=expression,
        target=target,
        record_receipt=False,
    )
    if first != current:
        raise ValueError("composition evidence changed during answer; retry")
    response: dict[str, Any] = {
        "composition_id": composition_id,
        "revision": first["revision"],
        "question": question,
        "answer": answer,
        "answer_mode": "extractive",
        "citations": citations,
        "companion_matches": companion_matches,
        "coverage": first["coverage"],
        "limitations": [
            "Indexed lexical matches only; excerpts are not a synthesized answer.",
            "Sources without a matching indexed passage are not represented.",
        ],
    }
    if composition_id:
        from pheasant.services import fluid_evidence

        response["run_id"] = fluid_evidence.record(
            fluid,
            actor,
            kind="ask",
            composition_id=composition_id,
            question=question,
            limit=limit,
            result=first,
            citations=citations,
            idempotency_key=idempotency_key,
            origins=origins,
        )
        fluid_evidence.get(fluid, actor, response["run_id"])
        fluid_evidence.mark_retained_ready(fluid, actor, response["run_id"])
    else:
        response["run_id"] = None
    return response
