"""Per-viewer Activity dismissal, not a change to a run or its outputs."""

from typing import Any

from pheasant_harness.common import NotFound
from pheasant_harness.context import harness_for
from pheasant_harness.store import TERMINAL_STATES


def dismiss(
    services: Any,
    knowledge_base: str | None,
    run_id: str | None,
    *,
    viewer: str,
    operator: bool,
) -> int:
    """Persist a dismissal for finished runs the viewer is allowed to see."""

    services.knowledge_base(knowledge_base)
    harness = harness_for(services)
    where = ["kb_id=?", f"state IN ({','.join('?' for _ in TERMINAL_STATES)})"]
    args: list[str] = [viewer, harness.kb_id, *TERMINAL_STATES]
    if not operator:
        where.append("actor=?")
        args.append(viewer)
    if run_id is not None:
        where.append("id=?")
        args.append(run_id)
    dismissed = harness.state.execute_returning(
        "INSERT INTO harness_activity_dismissals(kb_id,run_id,viewer) "
        f"SELECT kb_id,id,? FROM harness_runs WHERE {' AND '.join(where)} "
        "ON CONFLICT (kb_id,run_id,viewer) DO NOTHING RETURNING run_id",
        tuple(args),
    )
    if run_id is not None and not dismissed:
        # Unknown, inaccessible and still-running work are all out of scope.
        # A duplicate dismissal of an accessible finished run is a safe no-op.
        found = harness.state.rows(
            "SELECT 1 FROM harness_runs WHERE " + " AND ".join(where), tuple(args[1:])
        )
        if not found:
            raise NotFound(f"No finished harness activity can be cleared for {run_id}")
    return len(dismissed)
