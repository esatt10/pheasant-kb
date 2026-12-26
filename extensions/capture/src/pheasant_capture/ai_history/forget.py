from __future__ import annotations

import time
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import marks, model, removal, settings, store
from pheasant_capture.ai_history.errors import HistoryOff
from pheasant_capture.ai_history.matching import said_digest
from pheasant_capture.ai_history.store import rows
from pheasant_capture.ai_history.views import JOINED, Filters, Scope
from pheasant_capture.service import _principal

OF_TALK = (
    "ai_turns",
    "ai_tool_calls",
    "ai_refs",
    "ai_sessions",
    "ai_topic_spans",
    "ai_changes",
    "ai_conversations",
)


def forget(
    context: ServiceContext, given: Filters, *, everything: bool = False, preview: bool = False
) -> dict[str, Any]:
    require_permission("knowledge.use")
    named = {k: v for k, v in vars(given).items() if v not in (None, "")}
    if not named and not everything:
        raise InvalidRequest(
            "say what to forget: a product, channel, topic, conversation, a time, or all"
        )
    principal = _principal()
    chosen = settings.load(context.state, principal)
    if not chosen.get("source"):
        raise HistoryOff()
    started = time.monotonic()
    state = context.state
    whole = not (given.topic or given.session or given.voice or given.since or given.until)
    with store.writing(state, principal) as conn:
        scope = Scope(state, principal, given)
        if whole:
            clauses, params = scope.conversations()
            clauses = [c for c in clauses if c != "c.held_until IS NULL"]
            talks = [
                str(r["conversation_id"])
                for r in rows(
                    state,
                    "SELECT c.conversation_id FROM ai_conversations c"
                    " JOIN ai_groups g ON g.group_id=c.group_id"
                    f" WHERE {' AND '.join(clauses)}",
                    params,
                )
            ]
            clause, wanted = state.dialect.in_clause("conversation_id", talks)
            turns = rows(
                state,
                "SELECT turn_id, conversation_id, product, exchange, match_hash FROM ai_turns"
                f" WHERE {clause}",
                wanted,
            )
        else:
            clauses, params = scope.turns()
            turns = rows(
                state,
                "SELECT t.turn_id, t.conversation_id, t.product, t.exchange, t.exchange_key,"
                f" t.match_hash, t.at{JOINED} WHERE {' AND '.join(clauses)}",
                params,
            )
            talks = sorted({str(t["conversation_id"]) for t in turns})
        counts = _counts(turns, talks)
        if preview:
            return {"would_remove": counts, "filters": named, "all": everything}
        confirmed = marks.records_of(state, [str(t["turn_id"]) for t in turns])
        batch = model.make_id("fg", principal, time.time())
        if whole:
            _remember(conn, principal, chosen, batch, "conversation", map(model.digest, talks))
            _remember(
                conn,
                principal,
                chosen,
                batch,
                "said",
                {said_digest(str(t["match_hash"])) for t in turns},
            )
            _drop_talks(state, conn, talks)
            if scope.channel or everything or given.product:
                _drop_empty(conn, principal)
            if everything or (given.product and len(named) == 1):
                conn.execute(
                    "DELETE FROM ai_products WHERE principal=? AND (?::text IS NULL OR product=?)",
                    (principal, given.product, given.product),
                )
        else:
            _remember(
                conn,
                principal,
                chosen,
                batch,
                "turn",
                (
                    d
                    for t in turns
                    for d in (
                        model.digest(t["turn_id"]),
                        model.said_digests(t["conversation_id"], t["match_hash"], float(t["at"]))[
                            0
                        ],
                    )
                ),
            )
            _drop_turns(state, conn, principal, turns, talks)
        if turns:
            store.change(
                state,
                principal,
                str(chosen["source"]),
                action="forgot",
                kind="history",
                object_id=batch,
                made_by=principal,
                after={"exchanges": counts["exchanges"], "conversations": counts["conversations"]},
            )
    removed = removal.take_out(
        context, principal, chosen, [(t["conversation_id"], t["turn_id"]) for t in turns]
    )
    marks.erase_records(context, principal, confirmed)
    from pheasant.services import audit
    from pheasant_capture.ai_history import agent_address, bundle

    bundle.drop_folder(context.config, principal)
    agent_address.close(context, settings.load(state, principal))
    audit.record(
        state,
        "ai_history.forgot",
        "ai_history",
        principal,
        details={k: counts[k] for k in ("exchanges", "conversations", "turns")},
        actor=principal,
    )
    return {
        "removed": counts,
        "filters": {k: str(v) for k, v in named.items()},
        "all": everything,
        "search": (removed or {}).get("status", "removed"),
        "seconds": round(time.monotonic() - started, 3),
    }


def _counts(turns: list[dict[str, Any]], talks: list[str]) -> dict[str, Any]:
    products: dict[str, set[tuple[str, int]]] = {}
    for t in turns:
        products.setdefault(str(t["product"]), set()).add((t["conversation_id"], t["exchange"]))
    return {
        "turns": len(turns),
        "exchanges": sum(len(v) for v in products.values()),
        "conversations": len(talks),
        "products": {k: len(v) for k, v in sorted(products.items())},
    }


def _remember(conn: Any, principal: str, chosen: Any, batch: str, kind: str, digests: Any) -> None:
    now = time.time()
    store.insert(
        conn,
        "ai_forgotten",
        [
            {
                **store.owned(principal, str(chosen["source"])),
                "kind": kind,
                "digest": d,
                "batch": batch,
                "at": now,
            }
            for d in digests
        ],
    )


def _drop_talks(state: Any, conn: Any, talks: list[str]) -> None:
    clause, params = state.dialect.in_clause("conversation_id", talks)
    conn.execute(
        f"DELETE FROM ai_turn_marks WHERE turn_id IN (SELECT turn_id FROM ai_turns WHERE {clause})",
        tuple(params),
    )
    for table in OF_TALK:
        conn.execute(f"DELETE FROM {table} WHERE {clause}", tuple(params))


def _drop_empty(conn: Any, principal: str) -> None:
    conn.execute(
        "DELETE FROM ai_groups g WHERE principal=? AND NOT EXISTS"
        " (SELECT 1 FROM ai_conversations c WHERE c.group_id=g.group_id)",
        (principal,),
    )
    conn.execute(
        "DELETE FROM ai_changes WHERE principal=? AND object='channel' AND object_id IN"
        " (SELECT ch.channel_id FROM ai_channels ch WHERE ch.principal=?"
        " AND NOT EXISTS (SELECT 1 FROM ai_groups g WHERE g.channel_id=ch.channel_id)"
        " AND NOT EXISTS (SELECT 1 FROM ai_conversations c WHERE c.channel_id=ch.channel_id))",
        (principal, principal),
    )
    conn.execute(
        "DELETE FROM ai_channels ch WHERE principal=?"
        " AND NOT EXISTS (SELECT 1 FROM ai_groups g WHERE g.channel_id=ch.channel_id)"
        " AND NOT EXISTS (SELECT 1 FROM ai_conversations c WHERE c.channel_id=ch.channel_id)"
        " AND NOT EXISTS (SELECT 1 FROM ai_channels j WHERE j.joined_into=ch.channel_id"
        " AND EXISTS (SELECT 1 FROM ai_groups g WHERE g.channel_id=j.channel_id))",
        (principal,),
    )
    drop_topics(conn, principal)


def drop_topics(conn: Any, principal: str) -> None:
    empty = (
        "SELECT tp.topic_id FROM ai_topics tp WHERE tp.principal=? AND NOT EXISTS"
        " (SELECT 1 FROM ai_topic_spans s WHERE s.topic_id=tp.topic_id AND s.last_exchange>0)"
    )
    conn.execute(
        f"DELETE FROM ai_changes WHERE principal=? AND object='topic' AND object_id IN ({empty})",
        (principal, principal),
    )
    conn.execute(f"DELETE FROM ai_topics WHERE topic_id IN ({empty})", (principal,))


def _drop_turns(
    state: Any, conn: Any, principal: str, turns: list[dict[str, Any]], talks: list[str]
) -> None:
    ids = [str(t["turn_id"]) for t in turns]
    clause, params = state.dialect.in_clause("turn_id", ids)
    conn.execute(f"DELETE FROM ai_turn_marks WHERE {clause}", tuple(params))
    conn.execute(f"DELETE FROM ai_turns WHERE {clause}", tuple(params))
    clause, params = state.dialect.in_clause("conversation_id", talks)
    conn.execute(
        f"DELETE FROM ai_tool_calls tc WHERE {clause} AND NOT EXISTS (SELECT 1 FROM ai_turns t"
        " WHERE t.conversation_id=tc.conversation_id AND t.exchange_key=tc.exchange_key)",
        tuple(params),
    )
    conn.execute(f"DELETE FROM ai_refs WHERE {clause}", tuple(params))
    conn.execute(
        f"DELETE FROM ai_topic_spans s WHERE {clause} AND NOT EXISTS (SELECT 1 FROM ai_turns t"
        " WHERE t.conversation_id=s.conversation_id"
        " AND t.exchange BETWEEN s.first_exchange AND s.last_exchange)",
        tuple(params),
    )
    conn.execute(
        f"DELETE FROM ai_sessions s WHERE {clause} AND NOT EXISTS"
        " (SELECT 1 FROM ai_turns t WHERE t.session_id=s.session_id)",
        tuple(params),
    )
    left = {
        str(r["conversation_id"]): r
        for r in rows(
            state,
            "SELECT conversation_id, COUNT(*) AS n, MIN(at) AS first, MAX(at) AS last"
            f" FROM ai_turns WHERE {clause} GROUP BY 1",
            params,
        )
    }
    _drop_talks(state, conn, [t for t in talks if t not in left])
    for talk, row in left.items():
        first = store.one(
            state,
            "SELECT text FROM ai_turns WHERE conversation_id=? AND voice='you'"
            " ORDER BY exchange, at LIMIT 1",
            (talk,),
        )
        conn.execute(
            "UPDATE ai_conversations SET turns=?, started_at=?, last_at=?, revision=revision+1,"
            " title=CASE WHEN title_set_by='words' THEN ? ELSE title END WHERE conversation_id=?",
            (
                int(row["n"]),
                row["first"],
                row["last"],
                model.first_words(first["text"]) if first else "Conversation",
                talk,
            ),
        )
    _drop_empty(conn, principal)
