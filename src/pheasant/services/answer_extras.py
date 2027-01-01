from __future__ import annotations

from typing import Any

from pheasant.services import ServiceContext, answer_late, answer_reuse
from pheasant.services.answer_reuse import Probe

_NOT_DOCUMENTS = frozenset({"served", "correction"})


def begin(
    context: ServiceContext,
    request: Any,
    kb_id: str,
    asked: str,
    scope: tuple,
    live: Any,
    model: Any,
) -> Probe:
    try:
        return answer_reuse.lookup(context, request, kb_id, asked, scope, live, model)
    except Exception:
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
    from pheasant.services import conflicts

    if probe.hit is not None:
        conflicts.recheck(context, request, payload, config)
        return
    conflicts.check(context, request, payload, config, env, credential, routed, on_step)


def receipt(config: Any, payload: dict[str, Any], cost: Any = None) -> dict[str, Any]:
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
    request: Any,
    retain: bool = True,
) -> None:
    from pheasant.services.indexing_timings import freshness

    payload["freshness"] = freshness(context, payload.get("citations") or [])
    from pheasant.services.answer_entities import named

    held = (payload.get("reuse") or {}).get("checked") == "state" and "entities" in payload
    if not (retain and held):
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
            cites = [
                c for c in payload.get("citations") or [] if c.get("origin") not in _NOT_DOCUMENTS
            ]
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
    answer_late.start(context, kb_id, payload)
    if probe.hit is None and retain:
        answer_reuse.keep(context, kb_id, probe, payload, request)
    elif probe.hit is not None and probe.why is None:
        payload["reuse"]["reason"] = "same question, same evidence"
        if retain:
            answer_reuse.renew(context, kb_id, probe, payload, request.principal)
