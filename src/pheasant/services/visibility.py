from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pheasant.persistence import commit_fence, reconcile_outbox
from pheasant.services import ServiceContext, coverage, kb_scope
from pheasant.services.errors import InvalidRequest, ServiceError, SourceNotFound

MAX_WAIT_SECONDS = 55.0
DEFAULT_WAIT_SECONDS = 30.0
POLL_SECONDS = 0.5


class PublicationPending(ServiceError):
    status = 409
    code = "PUBLICATION_PENDING"
    retryable = True


@dataclass(frozen=True)
class Token:
    source_id: str
    seq: int
    operation: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "seq": self.seq,
            "token": f"{self.source_id}:{self.seq}"
            + (f"!{self.operation}" if self.operation else ""),
        }


def issue(state: Any, source_id: str) -> dict[str, Any]:
    try:
        return Token(str(source_id), commit_fence.issue(state)).as_dict()
    except Exception:  # noqa: BLE001 - the write stands without its token
        return {"source_id": str(source_id), "seq": None, "token": None}


def started(token: dict[str, Any] | None, job_id: Any, queued: Any) -> dict[str, Any] | None:
    return token if (job_id or queued) else None


def parse(token: Any) -> Token:
    if isinstance(token, Token):
        return token
    source: Any
    seq: Any
    operation = None
    if isinstance(token, dict):
        if token.get("token") and (not token.get("seq") or "!" in str(token["token"])):
            return parse(token["token"])
        source, seq = token.get("source_id"), token.get("seq")
    elif isinstance(token, str) and ":" in token:
        source, _, seq = token.strip().rpartition(":")
        if "!" in seq:
            seq, _, operation = seq.partition("!")
            if len(operation) != 32 or not all(c in "0123456789abcdef" for c in operation):
                raise InvalidRequest("Invalid operation token")
    else:
        raise InvalidRequest("token must be {source_id, seq} or '<source>:<seq>'")
    try:
        number = int(seq)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("token seq must be a whole number") from exc
    if not source or number < 1:
        raise InvalidRequest("token must name a source and a positive seq")
    return Token(str(source), number, operation)


def _vector_store(context: ServiceContext) -> Any:
    vector = getattr(context.searcher, "vector", None)
    for candidate in (vector, getattr(vector, "store", None)):
        if candidate is not None and hasattr(candidate, "covers"):
            return candidate
    return None


def status(context: ServiceContext, token: Any, knowledge_base: str | None = None) -> dict:
    parsed = parse(token)
    kb_id = context.knowledge_base(knowledge_base)
    if parsed.operation:
        from pheasant.services import artifact_receipts

        return artifact_receipts.status(context, kb_id, parsed)
    _require_source(context, kb_id, parsed.source_id)
    writer_kb = context.config.knowledge_base_id
    mark = commit_fence.watermark(context.state, writer_kb, parsed.source_id)
    rebuilding = context.state.get_fingerprint(
        commit_fence.FULL_RESUME_SCOPE.format(name=parsed.source_id)
    )
    committed = mark is not None and mark["seq"] >= parsed.seq and not rebuilding
    lance = mark.get("lance_version") if mark else None
    store = _vector_store(context) if committed else None
    vectors_ready = True if store is None else bool(store.covers(lance))
    visible = committed and vectors_ready
    return {
        "knowledge_base": kb_id,
        "token": parsed.as_dict(),
        "state": "searchable" if visible else "received",
        **({"reason": "source_rebuilding"} if rebuilding else {}),
        "visible": visible,
        "watermark": mark,
        "vectors": {"lance_version": lance, "ready": vectors_ready},
        "links": links(context, parsed.source_id),
    }


def links(context: ServiceContext, source_id: str) -> dict[str, Any]:
    owed = reconcile_outbox.lag(context.state, context.config.knowledge_base_id)
    catching_up = source_id in owed["sources"]
    return {
        "catching_up": catching_up,
        "oldest_seconds": owed["oldest_seconds"] if catching_up else None,
    }


def catching_up(
    context: ServiceContext, sources: Iterable[str] | None, kb_id: str | None = None
) -> list[str]:
    configured = context.config.knowledge_base_id
    owed = set(reconcile_outbox.lag(context.state, configured)["sources"])
    if sources is None:
        kb = kb_id or configured
        return sorted(s for s in owed if kb_scope.owns(context.state, kb, s, configured))
    return sorted(owed.intersection(sources))


def wait_for_visible(
    context: ServiceContext,
    token: Any,
    *,
    knowledge_base: str | None = None,
    timeout_seconds: float = DEFAULT_WAIT_SECONDS,
    until: str | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    try:
        budget = float(timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("timeout_seconds must be a number of seconds") from exc
    budget = max(0.0, min(budget, MAX_WAIT_SECONDS))
    stage = coverage.until(until)
    started = clock()
    while True:
        answer = status(context, token, knowledge_base)
        waited = clock() - started
        finished = answer["visible"] or answer["state"] in ("removed", "failed", "superseded")
        if stage:
            answer.update(coverage.one(context, parse(token).source_id), until=stage)
            if answer["visible"]:
                finished = coverage.reached(answer["coverage"], stage)
        if finished or waited >= budget:
            break
        sleep(min(POLL_SECONDS, max(0.0, budget - waited)))
    answer["waited_seconds"] = round(clock() - started, 3)
    answer["timed_out"] = not finished
    if answer["timed_out"]:
        answer["sync"] = _sync_state(context, answer)
    return answer


def _sync_state(context: ServiceContext, answer: dict[str, Any]) -> dict[str, Any] | None:
    from pheasant.services import sync_wait

    try:
        found = sync_wait.wait_for_sync(
            context,
            sync_wait.WaitRequest(
                source_name=answer["token"]["source_id"],
                knowledge_base=answer["knowledge_base"],
                since=(answer.get("watermark") or {}).get("committed_at"),
                timeout_seconds=0,
            ),
        )
    except Exception:  # noqa: BLE001 - a hint, never the answer
        return None
    return {key: found.get(key) for key in ("state", "status", "last_sync") if key in found}


def _require_source(context: ServiceContext, kb_id: str, name: str) -> None:
    if context.state.get_source(name) is None:
        raise SourceNotFound(name)
    kb_scope.require_source(context, kb_id, name)


def search_floor(
    context: ServiceContext, token: Any, knowledge_base: str | None = None
) -> int | None:
    if not token:
        return None
    receipt = status(context, token, knowledge_base)
    if not receipt["visible"]:
        raise PublicationPending("Publication pending. Wait for visibility and retry the search.")
    return receipt["vectors"]["lance_version"]
