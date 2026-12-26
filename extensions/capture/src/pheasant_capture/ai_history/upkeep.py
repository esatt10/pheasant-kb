from __future__ import annotations

import time
from typing import Any

from pheasant_capture.ai_history import forget, settings, store

IMPORT_SECONDS = 86400.0


def sweep(state: Any) -> dict[str, int]:
    now = time.time()
    done = {"held": 0, "aged": 0, "imports": 0, "paths": 0}
    with state.conn as conn:
        done["imports"] = conn.execute(
            "DELETE FROM ai_imports WHERE state<>'stored' AND created_at<?", (now - IMPORT_SECONDS,)
        ).rowcount
        conn.execute("UPDATE ai_imports SET payload=NULL WHERE state='stored'")
    for row in store.rows(
        state,
        "SELECT principal, conversation_id FROM ai_conversations WHERE held_until<? LIMIT 1000",
        (now,),
    ):
        with store.writing(state, row["principal"]) as conn:
            forget._drop_talks(state, conn, [row["conversation_id"]])
            forget._drop_empty(conn, row["principal"])
        done["held"] += 1
    for row in store.rows(state, "SELECT DISTINCT principal FROM ai_conversations"):
        done["aged"] += _aged(state, str(row["principal"]), now)
    with state.conn as conn:
        done["paths"] = conn.execute(
            "DELETE FROM archived_documents d WHERE kind='removed'"
            " AND d.source_id IN (SELECT name FROM sources WHERE type='ai_history')"
            " AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.source_id=d.source_id"
            " AND a.relative_path=d.relative_path)"
            " AND NOT EXISTS (SELECT 1 FROM ai_turns t WHERE t.artifact_id=d.artifact_id)"
            " AND d.archived_at::timestamptz < now() - interval '1 day'"
        ).rowcount
    return done


def _aged(state: Any, principal: str, now: float) -> int:
    chosen = settings.load(state, principal)
    days = chosen["retention_days"]
    if not days or not chosen.get("source"):
        return 0
    old = store.rows(
        state,
        "SELECT conversation_id, turn_id, artifact_id FROM ai_turns WHERE principal=? AND at<?"
        " LIMIT 5000",
        (principal, now - float(days) * 86400.0),
    )
    if not old:
        return 0
    with store.writing(state, principal) as conn:
        store.insert(
            conn,
            "archived_documents",
            [
                {
                    "source_id": chosen["source"],
                    "relative_path": f"{r['conversation_id']}/{r['turn_id']}.md",
                    "artifact_id": r["artifact_id"],
                    "kind": "removed",
                    "archived_at": _text(now),
                    "archived_by": "upkeep",
                }
                for r in old
            ],
        )
        forget._drop_turns(
            state, conn, principal, old, sorted({str(r["conversation_id"]) for r in old})
        )
    return len(old)


def _text(now: float) -> str:
    from pheasant_capture.ai_history.model import iso

    return str(iso(now))
