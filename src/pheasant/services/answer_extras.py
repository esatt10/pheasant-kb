"""What happens around an answer: reuse, the conflict check, and the receipt.

Kept out of ``services/assistant.py`` so that file stays one readable path:
:func:`begin` before the workflow runs (is this a repeat whose evidence is
unchanged? `services/answer_reuse.py`), :func:`after` once the answer exists
(do the sources it cited disagree? `services/conflicts.py`), and
:func:`finish` once it is complete (what it cost, and keep it for the next
identical question).

Every answer carries a ``receipt``: seconds, model calls, tokens in (and the
share a provider served from cache), tokens out, and each step's time, read
from the steps the workflow already reports. Its cost is shown only to an
operator admin, as the Usage tab's is (`services.usage.is_operator`). A reused
answer's receipt says so and counts no calls, because none were made.
"""

from __future__ import annotations

from typing import Any

from pheasant.services import ServiceContext, answer_reuse
from pheasant.services.answer_reuse import Probe


def begin(
    context: ServiceContext,
    request: Any,
    kb_id: str,
    asked: str,
    scope: tuple,
    live: Any,
    model: Any,
) -> Probe:
    """Look for a reusable answer; never fails the question it was asked for."""

    try:
        return answer_reuse.lookup(context, request, kb_id, asked, scope, live, model)
    except Exception:  # reuse is an optimization, never a dependency
        import logging

        logging.getLogger(__name__).warning("answer reuse lookup failed", exc_info=True)
        return Probe(asked=answer_reuse.FRESH.sub("", asked, count=1))


def after(
    context: ServiceContext,
    request: Any,
    probe: Probe,
    payload: dict[str, Any],
    config: Any,
    env: dict[str, str],
    credential: Any,
    routed: bool,
    on_step: Any = None,
) -> None:
    """Check the cited sources for disagreement (a reused answer kept its check)."""

    if probe.hit is not None:
        return
    from pheasant.services import conflicts

    conflicts.check(context, request, payload, config, env, credential, routed, on_step)


def receipt(config: Any, payload: dict[str, Any], cost: Any = None) -> dict[str, Any]:
    """What one answer took: time, calls, tokens, and (for an operator) cost."""

    steps = payload.get("steps") or []
    calls = sum(int(s.get("provider_calls") or 0) for s in steps)
    tokens_in = sum(int(s.get("input_tokens") or 0) for s in steps)
    cached = sum(int(s.get("cached_input_tokens") or 0) for s in steps)
    tokens_out = sum(int(s.get("output_tokens") or 0) for s in steps)
    calls = max(calls, int(payload.get("provider_call_count") or 0))
    reused = bool((payload.get("reuse") or {}).get("hit"))
    seconds = float(payload.get("server_processing_ms") or 0.0) / 1000.0
    out: dict[str, Any] = {
        "seconds": round(seconds, 3),
        "model_calls": 0 if reused else calls,
        "input_tokens": 0 if reused else tokens_in,
        "cached_input_tokens": 0 if reused else cached,
        "cached_share": round(cached / tokens_in, 3) if tokens_in and not reused else None,
        "output_tokens": 0 if reused else tokens_out,
        "reused": reused,
        "steps": [
            {
                "name": s.get("name"),
                "seconds": round(float(s.get("duration_seconds") or 0.0), 3),
                "model": s.get("model"),
                "calls": int(s.get("provider_calls") or 0),
            }
            for s in steps
        ],
    }
    from pheasant.services.usage import is_operator

    if cost is not None and is_operator(config):
        out["cost"] = {
            "usd": round(cost.micros / 1_000_000, 6),
            "priced_calls": cost.priced_calls,
            "unpriced_models": sorted(cost.unpriced),
        }
    return out


def finish(
    context: ServiceContext,
    kb_id: str,
    probe: Probe,
    payload: dict[str, Any],
    cost: Any = None,
    *,
    retain: bool = True,
) -> None:
    """Attach the receipt and keep a fresh answer for reuse."""

    # When the newest cited document became searchable: the trust line's
    # freshness chip (`services/indexing_timings.py`).
    from pheasant.services.indexing_timings import freshness

    payload["freshness"] = freshness(context, payload.get("citations") or [])
    # The entities it names, as chips that open their card (`answer_entities`).
    from pheasant.services.answer_entities import named

    payload["entities"] = named(context, payload) if retain else []
    payload["receipt"] = receipt(context.config, payload, cost)
    if retain:
        try:
            import uuid

            from pheasant.security.identity import current_identity
            from pheasant.services import evidence_index

            ident = current_identity()
            owner = ident.principal.lower() if ident and ident.principal else "shared-token"
            run_id = str(payload.get("run_id") or payload.get("answer_id") or uuid.uuid4().hex)
            cites = payload.get("citations") or []
            occs = [
                {
                    "origin": kb_id,
                    "document_id": c.get("artifact_id") or c.get("node_id") or "",
                    "chunk_id": c.get("chunk_id") or c.get("node_id") or "",
                    "source": c.get("source_id") or c.get("source") or "",
                    "path": c.get("relative_path") or c.get("path") or "",
                    "sha256": c.get("sha256") or "",
                    "chunk_sha256": c.get("chunk_sha256") or "",
                    "stages": ["returned", "supplied", "cited"],
                }
                for c in cites
            ]
            evidence_index.record_compact(
                context.state,
                owner,
                run_id,
                kind="ask",
                query=str(payload.get("question") or probe.asked),
                occurrences=occs,
            )
            payload["receipt"]["run_id"] = run_id
            payload["receipt"]["codec"] = "zlib-dict-v1"
        except Exception:
            from pheasant.services import evidence_index

            if evidence_index.strict_mode():
                raise
    if probe.hit is None and retain:
        answer_reuse.keep(context, kb_id, probe, payload)
    elif probe.hit is not None and probe.why is None:
        payload["reuse"]["reason"] = "same question, same evidence"
