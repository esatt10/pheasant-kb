"""Atomic durable quota reservations for question companion enrichment."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any


def reserve_budget(state: Any, scope: str, request_id: str, limit: int, units: int) -> bool:
    """Atomically reserve operator-defined units once across all workers.

    Reservations are deliberately not refunded after a crash: whether an
    external provider was called cannot be established reliably afterward.
    Scope must include the operator's budget window.
    """
    if not scope or not request_id or units <= 0 or limit < 0:
        raise ValueError("Invalid budget reservation")
    with state.conn:
        state.conn.execute(
            """INSERT INTO question_companion_budgets(scope, used) VALUES (?, 0)
               ON CONFLICT (scope) DO NOTHING""",
            (scope,),
        )
        balance = state.conn.execute(
            "SELECT used FROM question_companion_budgets WHERE scope=? FOR UPDATE",
            (scope,),
        ).fetchall()[0]["used"]
        existing = state.conn.execute(
            "SELECT scope, units FROM question_companion_budget_reservations WHERE request_id=?",
            (request_id,),
        ).fetchall()
        if existing:
            return existing[0]["scope"] == scope and existing[0]["units"] == units
        if balance + units > limit:
            return False
        state.conn.execute(
            """INSERT INTO question_companion_budget_reservations
               (request_id, scope, units, created_at) VALUES (?, ?, ?, ?)""",
            (request_id, scope, units, datetime.now(UTC).isoformat()),
        )
        state.conn.execute(
            "UPDATE question_companion_budgets SET used=used+? WHERE scope=?", (units, scope)
        )
        return True


def reserve_budgets(state: Any, request_id: str, dimensions: list[tuple[str, int, int]]) -> bool:
    """Reserve every budget dimension atomically or reserve none."""
    if (
        not request_id
        or not dimensions
        or any(not scope or cap < 0 or amount <= 0 for scope, cap, amount in dimensions)
    ):
        raise ValueError("Invalid budget reservation")
    dimensions = sorted(dimensions)
    if len({scope for scope, _, _ in dimensions}) != len(dimensions):
        raise ValueError("Duplicate budget scope")
    signature = hashlib.sha256(json.dumps(dimensions).encode()).hexdigest()
    with state.conn:
        state.conn.execute(
            """INSERT INTO question_companion_budget_batches(request_id, dimensions_hash, status)
               VALUES (?, ?, 'pending') ON CONFLICT (request_id) DO NOTHING""",
            (request_id, signature),
        )
        batch = state.conn.execute(
            "SELECT dimensions_hash, status FROM question_companion_budget_batches "
            "WHERE request_id=? FOR UPDATE",
            (request_id,),
        ).fetchall()[0]
        if batch["dimensions_hash"] != signature:
            raise ValueError("Budget request ID reused with different dimensions")
        if batch["status"] == "reserved":
            return True
        for scope, _, _ in dimensions:
            state.conn.execute(
                """INSERT INTO question_companion_budgets(scope, used) VALUES (?, 0)
                   ON CONFLICT (scope) DO NOTHING""",
                (scope,),
            )
        for scope, cap, amount in dimensions:
            row = state.conn.execute(
                "SELECT used FROM question_companion_budgets WHERE scope=? FOR UPDATE",
                (scope,),
            ).fetchall()[0]
            if row["used"] + amount > cap:
                return False
        now = datetime.now(UTC).isoformat()
        for scope, _, amount in dimensions:
            reservation = request_id + ":" + hashlib.sha256(scope.encode()).hexdigest()
            state.conn.execute(
                """INSERT INTO question_companion_budget_reservations
                   (request_id, scope, units, created_at) VALUES (?, ?, ?, ?)""",
                (reservation, scope, amount, now),
            )
            state.conn.execute(
                "UPDATE question_companion_budgets SET used=used+? WHERE scope=?", (amount, scope)
            )
        state.conn.execute(
            "UPDATE question_companion_budget_batches SET status='reserved' WHERE request_id=?",
            (request_id,),
        )
        return True
