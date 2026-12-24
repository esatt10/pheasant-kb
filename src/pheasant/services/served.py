from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field, replace
from typing import Any

from pheasant.persistence import cache_key, workspace_scope
from pheasant.security import egress
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, kb_scope, served_gate, served_links
from pheasant.services.errors import (
    InvalidRequest,
    ServedNotKeepable,
    ServedUnreachable,
    ServiceError,
    UnknownKnowledgeBase,
)

ALL = "*"
TIMEOUT = 2.5
ANSWER_TIMEOUT = 40.0
FAILURES = 3
SKIP_SECONDS = 30.0
RRF = 60
ARTIFACT = "served"
logger = logging.getLogger(__name__)
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="served")
_FAILED: dict[tuple[int, str], tuple[int, float]] = {}
_LOCK = threading.Lock()


@dataclass
class Reply:
    name: str
    by: str | None
    passages: list[dict[str, Any]] = field(default_factory=list)
    answer: str | None = None
    code: str | None = None
    detail: str | None = None
    retry: bool = False
    resets_at: str | None = None
    error: ServiceError | None = None
    coverage: dict[str, Any] | None = None

    def origin(self) -> dict[str, Any]:
        found: dict[str, Any] = {
            "knowledge_base": self.name,
            "origin": "served",
            "by": self.by,
            "answered": self.code is None,
            "passages": len(self.passages),
        }
        for key in ("code", "detail", "resets_at", "coverage"):
            if value := getattr(self, key):
                found[key] = value
        return found


@dataclass
class Turn:
    names: tuple[str, ...]
    replies: list[Reply]
    alone: bool
    asked: str

    @property
    def hits(self) -> list[dict[str, Any]]:
        ranked = [
            (rank, position, hit)
            for position, reply in enumerate(self.replies)
            for rank, hit in enumerate(hits_of(reply), 1)
        ]
        return [hit for _r, _p, hit in sorted(ranked, key=lambda item: item[:2])]

    def origins(self, own: Iterable[str] = ()) -> list[dict[str, Any]]:
        return [
            *({"knowledge_base": kb, "origin": "own", "answered": True} for kb in own),
            *(reply.origin() for reply in self.replies),
        ]


def hits_of(reply: Reply) -> list[dict[str, Any]]:
    if reply.answer is not None:
        if not reply.passages:
            return []
        titles = ", ".join(dict.fromkeys(str(p["title"]) for p in reply.passages))
        return [_hit(reply, {"title": titles, "cite": None, "as_of": None}, reply.answer, 1)]
    return [_hit(reply, p, str(p["text"]), n) for n, p in enumerate(reply.passages, 1)]


def _hit(reply: Reply, passage: dict[str, Any], text: str, rank: int) -> dict[str, Any]:
    found = {
        "node_id": f"served:{reply.name}:{passage['cite'] or 'answer'}",
        "chunk_id": None,
        "type": ARTIFACT,
        "origin": "served",
        "trust": "external",
        "stored": False,
        "knowledge_base": reply.name,
        "served_by": reply.by,
        "title": passage["title"],
        "heading_path": passage.get("heading"),
        "summary": text,
        "chunks": [{"text_preview": text}],
        "as_of": passage.get("as_of"),
        "cite": passage["cite"],
        "score": round(1.0 / (RRF + rank), 6),
    }
    if passage.get("part"):
        found["part"] = passage["part"]
    return found


def split(
    context: Any, single: str | None, many: Iterable[str] | None
) -> tuple[list[str], list[str] | None]:
    if many is not None:
        given = [str(n or "").strip() for n in many if str(n or "").strip()]
    else:
        named = (single or "").strip()
        if not named:
            across = kb_scope.across()
            if across is not None:
                given = list(across) or [ALL]
                links = [n for n in given if served_links.find(context, n)]
                return _with_opted(context, links, given), given
            named = kb_scope.requested() or ""
        if not named or served_links.find(context, named) is None:
            return [], None
        return [named], []
    links = [n for n in given if served_links.find(context, n)]
    rest = [n for n in given if n not in links]
    return _with_opted(context, links, given or [ALL]), rest


def _with_opted(context: Any, links: list[str], given: list[str]) -> list[str]:
    if ALL not in given:
        return links
    return list(dict.fromkeys([*links, *served_links.opted_in(context)]))


def _in_compositions(context: Any, single: str | None, many: Iterable[str] | None) -> list[str]:
    from pheasant.services import fluid_cut

    if not fluid_cut.involves_virtual(context, single, many):
        return []
    names = list(many or [(single or "").strip() or kb_scope.requested() or ""])
    found: list[str] = []
    for name in names:
        if fluid_cut.is_virtual(context, name):
            found.extend(fluid_cut.resolve(context, name, composition_v1=True).links)
    return found


def begin(
    context: ServiceContext, request: Any, question: str, operation: str
) -> tuple[Turn | None, Any]:
    if not any_links(context):
        return None, request
    links, rest = split(context, request.knowledge_base, request.knowledge_bases)
    left = [n for n in rest or [] if n != ALL] if links else request.knowledge_bases
    inside = _in_compositions(context, None if links else request.knowledge_base, left)
    names = tuple(dict.fromkeys([*links, *inside]))
    if not names:
        return None, request
    require_permission("knowledge.use")
    refuse_past(request)
    alone = bool(links) and not rest
    if links and not alone:
        request = replace(request, knowledge_base=None, knowledge_bases=tuple(rest or ()))
        if ALL in (rest or ()) and operation == "ask":
            from pheasant.services import workspace_search

            request = replace(
                request, knowledge_bases=tuple(workspace_search.knowledge_bases(context, rest))
            )
    asked = outbound(question)
    return Turn(names, ask_all(context, names, asked, operation, request), alone, asked), request


def any_links(context: Any) -> bool:
    def load() -> bool:
        return bool(context.state.rows("SELECT 1 AS ok FROM served_links LIMIT 1"))

    return bool(kb_scope._cached(context.state, "served:any", load))


def refuse_past(request: Any) -> None:
    if getattr(request, "as_of", None):
        raise InvalidRequest(
            "A knowledge base served by someone else answers as it is today. Leave out as_of"
        )


def outbound(question: str) -> str:
    decision = egress.check(
        question,
        destination="served",
        public=True,
        allowed_terms=egress.words(question),
    )
    return decision.query if decision.allowed else ""


def turn_question(question: str, history: Any) -> str:
    from pheasant.assistant.conversation import follow_up_reason, normalize_history

    turns = normalize_history(history)
    if follow_up_reason(question, turns) is None:
        return question
    return f"{turns[-1].question} {question}"


def ask_all(
    context: ServiceContext, names: tuple[str, ...], asked: str, operation: str, request: Any
) -> list[Reply]:
    wanted = int(getattr(request, "max_results", None) or 8)
    calls = [
        (name, _submit(context, name, operation, asked, limit=min(8, max(1, wanted))))
        for name in names
    ]
    return [_collect(context, name, given) for name, given in calls]


def _person() -> str:
    identity = current_identity()
    if identity is None:
        return "local"
    return f"{identity.tenant_id}/{identity.principal}".lower()


def _submit(
    context: ServiceContext,
    name: str,
    operation: str,
    asked: str = "",
    *,
    limit: int = 8,
    cite: str = "",
) -> dict[str, Any]:
    link = served_links.find(context, name)
    if link is None:
        raise UnknownKnowledgeBase(name)
    grant_id = str(link["grant_id"])
    held = (
        kb_scope._cached(
            context.state,
            f"served-grant:{grant_id}",
            lambda: served_gate.load(context.state, grant_id),
        )
        or {}
    )
    call = served_gate.Call(
        grant_id=grant_id,
        company=str(held.get("company") or link["workspace_id"]),
        person=str(link["person"] or _person()),
        operation=operation,
        crossing_id=uuid.uuid4().hex,
        question=asked,
        limit=limit,
        cite=cite,
        keep_words=bool(link["keep_words"]),
    )
    given: dict[str, Any] = {
        "link": link,
        "call": call,
        "grant": held,
        "by": served_links._company(context, held),
    }
    if not held:
        from pheasant.services.errors import GrantEnded

        given["error"] = GrantEnded(name)
    elif operation in ("search", "ask") and not asked:
        given["error"] = InvalidRequest(
            f"nothing in this question may be sent to {name} once secrets are taken out"
        )
    elif _skipped(context, name):
        given["error"] = ServedUnreachable(name)
    else:
        slow = held.get("mode") == "answers" and operation in ("search", "ask")
        given["until"] = time.monotonic() + (ANSWER_TIMEOUT if slow else TIMEOUT)
        given["future"] = _POOL.submit(_cross, context, call)
    return given


def _cross(context: ServiceContext, call: served_gate.Call) -> dict[str, Any]:
    from pheasant.telemetry import usage as metering

    channel = metering.enter_channel("internal")
    try:
        with workspace_scope.bind(workspace_scope.NONE, None):
            return served_gate.cross(context, call)
    finally:
        metering.leave_channel(channel)


def _result(context: ServiceContext, name: str, given: dict[str, Any]) -> dict[str, Any]:
    call, error, found = given["call"], given.get("error"), {}
    try:
        if error is not None:
            raise error
        try:
            found = given["future"].result(timeout=max(0.05, given["until"] - time.monotonic()))
        except ServiceError as raised:
            _heard(context, name, isinstance(raised, ServedUnreachable))
            error = _renamed(raised, name)
            raise error from None
        except FutureTimeout:
            _heard(context, name, True)
            error = ServedUnreachable(name)
            raise error from None
        except Exception:
            logger.warning("served knowledge base %s failed", name, exc_info=True)
            _heard(context, name, True)
            error = ServedUnreachable(name)
            raise error from None
        _heard(context, name, False)
        return found
    finally:
        _record(context, given, call, error, found)


def _renamed(error: ServiceError, name: str) -> ServiceError:
    from pheasant.services import errors

    if isinstance(error, UnknownKnowledgeBase):
        return UnknownKnowledgeBase(name)
    for kind in ("GrantEnded", "GrantPaused", "GrantWaiting"):
        if isinstance(error, getattr(errors, kind)):
            return getattr(errors, kind)(name)
    return error


def _record(
    context: ServiceContext,
    given: dict[str, Any],
    call: served_gate.Call,
    error: Exception | None,
    found: dict[str, Any],
) -> None:
    passages = found.get("passages") or ([found["passage"]] if found.get("passage") else [])
    served_gate.record(
        context.state,
        call,
        side="asking",
        workspace=str(given["link"]["workspace_id"]),
        who=call.person,
        outcome=str(getattr(error, "code", "failed")) if error else "answered",
        passages=len(passages),
        size=sum(len(str(p.get("text") or "")) for p in passages),
        words=call.keep_words and bool(given["grant"].get("keep_words")),
    )


def _collect(context: ServiceContext, name: str, given: dict[str, Any]) -> Reply:
    reply = Reply(name, given["by"])
    try:
        found = _result(context, name, given)
    except ServiceError as error:
        reply.code, reply.detail = error.code, str(error)
        reply.retry, reply.error = bool(error.retryable), error
        reply.resets_at = getattr(error, "resets_at", None)
        return reply
    reply.passages = list(found.get("passages") or [])
    reply.answer = found.get("answer")
    reply.coverage = found.get("coverage")
    return reply


def _skipped(context: Any, name: str) -> bool:
    with _LOCK:
        held = _FAILED.get((cache_key.of(context.state), name))
        return bool(held and held[0] >= FAILURES and held[1] > time.monotonic())


def _heard(context: Any, name: str, failed: bool) -> None:
    key = (cache_key.of(context.state), name)
    with _LOCK:
        if not failed:
            _FAILED.pop(key, None)
            return
        count = _FAILED.get(key, (0, 0.0))[0]
        _FAILED[key] = (count + 1, time.monotonic() + SKIP_SECONDS)


class ServedSearcher:
    def __init__(self, inner: Any, turn: Turn) -> None:
        self._inner = inner
        self._turn = turn

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def vector(self) -> Any:
        return None if self._turn.alone else getattr(self._inner, "vector", None)

    def search_context(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if self._turn.alone:
            return {"results": list(self._turn.hits)}
        payload = self._inner.search_context(*args, **kwargs)
        return {**payload, "results": merge(payload.get("results") or [], self._turn.hits)}


def merge(own: list[dict[str, Any]], served: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not own:
        return list(served)
    best = float(own[0].get("score") or 0.0) or 1.0
    ranked = [(rank, 0, hit) for rank, hit in enumerate(own)]
    ranked += [
        (rank, 1, {**hit, "score": round(best * (RRF + 1) / (RRF + rank + 2), 6)})
        for rank, hit in enumerate(served)
    ]
    return [hit for _rank, _side, hit in sorted(ranked, key=lambda item: item[:2])]


def search(context: ServiceContext, request: Any, run: Any) -> dict[str, Any] | None:
    turn, rest = begin(context, request, request.query, "search")
    if turn is None:
        return None
    limit = max(1, int(request.max_results or 10))
    if turn.alone:
        if len(turn.replies) == 1 and turn.replies[0].error is not None:
            raise turn.replies[0].error
        return {
            "knowledge_base": turn.names[0] if len(turn.names) == 1 else None,
            "query": request.query,
            "mode": request.mode,
            "results": turn.hits[:limit],
            "origins": turn.origins(),
        }
    payload = run(context, rest)
    own = (payload.get("workspace") or {}).get("knowledge_bases") or [payload.get("knowledge_base")]
    payload["results"] = merge(payload.get("results") or [], turn.hits)[:limit]
    payload["origins"] = turn.origins(kb for kb in own if kb)
    return payload


def search_batch(
    context: ServiceContext, request: Any, queries: tuple[str, ...]
) -> dict[str, Any] | None:
    from pheasant.services import retrieval

    if not any_links(context):
        return None
    links, _rest = split(context, request.criteria.knowledge_base, request.criteria.knowledge_bases)
    inside = _in_compositions(
        context,
        None if links else request.criteria.knowledge_base,
        [n for n in request.criteria.knowledge_bases or () if n not in links and n != ALL] or None,
    )
    if not links and not inside:
        return None
    refuse_past(request.criteria)
    started = time.perf_counter()
    answered = {
        query: retrieval.search(context, replace(request.criteria, query=query, expand=None))
        for query in dict.fromkeys(queries)
    }
    searches = [answered[query] for query in queries]
    merged = retrieval._merge_batch(searches)
    payload = {
        "knowledge_base": searches[0].get("knowledge_base"),
        "queries": list(queries),
        "results": merged,
        "counts": {
            "queries": len(queries),
            "distinct_queries": len(answered),
            "results": len(merged),
        },
        "origins": searches[0].get("origins"),
        "elapsed_ms": (time.perf_counter() - started) * 1000.0,
    }
    if request.per_query:
        payload["searches"] = [{"query": q, **searches[i]} for i, q in enumerate(queries)]
    return payload


def begin_answer(context: ServiceContext, request: Any) -> tuple[Turn | None, Any]:
    if not any_links(context):
        return None, request
    links, _rest = split(context, request.knowledge_base, request.knowledge_bases)
    from pheasant.assistant import keywords

    question = keywords.read(request.question or "").text or request.question
    turn, asked = begin(context, request, turn_question(question, request.history), "ask")
    if turn is None:
        return None, request
    if request.save is True:
        raise ServedNotKeepable(turn.names[0])
    if links and turn.alone and len(turn.replies) == 1 and turn.replies[0].error is not None:
        raise turn.replies[0].error
    return turn, replace(
        asked, live="exclude", web="off", save=False, artifacts=None, attachments=None
    )


def _names_nothing(single: str | None, many: Iterable[str] | None) -> bool:
    if many is not None or (single or "").strip():
        return False
    return kb_scope.across() is None and not kb_scope.requested()


def own_part(context: ServiceContext, request: Any) -> tuple[Any, bool]:
    if _names_nothing(request.knowledge_base, request.knowledge_bases) or not any_links(context):
        return request, False
    links, rest = split(context, request.knowledge_base, request.knowledge_bases)
    if not links:
        return request, False
    kept = tuple(rest or ())
    asked = replace(
        request, knowledge_base=None, knowledge_bases=kept or None, attachments=None, save=False
    )
    return asked, not kept


def finish_answer(payload: dict[str, Any], turn: Turn, own: Iterable[str]) -> None:
    payload["origins"] = turn.origins(own)
    missing = [r for r in turn.replies if r.code is not None]
    if missing:
        said = "; ".join(f"{r.name}: {r.detail}" for r in missing)
        payload["incomplete"] = f"Answered without {said}"


def describe(context: ServiceContext, name: str) -> dict[str, Any] | None:
    link = served_links.find(context, name)
    if link is None:
        return None
    require_permission("knowledge.use")
    found = served_links.entry(context, link)
    if found["served"]["status"] == served_links.ACTIVE:
        told = _result(context, name, _submit(context, name, "describe"))
        found["served"].update(told)
        found["last_indexed_at"] = told.get("as_of")
    return found


def open_passage(context: ServiceContext, name: str | None, cite: str) -> dict[str, Any] | None:
    from pheasant.services.errors import CitationGone
    from pheasant.services.served_projection import TICKET

    name = (name or "").strip() or kb_scope.requested() or ""
    if served_links.find(context, name) is None:
        return None
    require_permission("knowledge.use")
    if not TICKET.match(cite or ""):
        raise CitationGone()
    found = _result(context, name, _submit(context, name, "open", cite=cite))
    passage = {**found["passage"], "knowledge_base": name}
    return {
        "knowledge_base": name,
        "origin": "served",
        "trust": "external",
        "document": {
            "id": cite,
            "source": None,
            "path": cite,
            "name": passage["title"],
            "type": ARTIFACT,
            "extension": "",
            "size_bytes": None,
            "last_indexed_at": passage["as_of"],
            "sha256": None,
            "mime_type": "text/plain",
        },
        "breadcrumbs": [],
        "viewer": "text",
        "language": None,
        "content": passage["text"],
        "content_origin": "served",
        "truncated": False,
        "outline": [],
        "focus": None,
        "raw": {"available": False, "mime_type": None},
        "page": None,
        "passage": passage,
    }


def names_served(citations: Iterable[Any]) -> bool:
    return any(isinstance(c, dict) and c.get("origin") == "served" for c in citations or ())
