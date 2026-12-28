from __future__ import annotations

from typing import Any

from pheasant.packs import keys
from pheasant.registry import source_owners
from pheasant.security import workers
from pheasant.security.authorization import PermissionDenied, allowed
from pheasant.security.identity import SHARED_TOKEN_PRINCIPAL, current_identity
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import InvalidRequest

ANYONE = "anyone with the file"
SERVED = "served:"


def me() -> str | None:
    identity = current_identity()
    return identity.principal.lower() if identity is not None and identity.principal else None


def audiences(recipients: list[tuple[str | None, bytes]]) -> list[str]:
    return sorted({keys.fingerprint(public) for _, public in recipients}) or [ANYONE]


def part_owner(context: ServiceContext, source: str, kb_id: str) -> str | None:
    held = source_owners.get(context.state, source)
    if held:
        return str(held["owner"]).lower()
    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    owner = str(row.get("owner") or "").lower()
    return owner if owner and owner != SHARED_TOKEN_PRINCIPAL else None


def is_owner(owner: str | None) -> bool:
    if current_identity() is None:
        return workers.unattended()
    return owner is None or owner == me()


def owns_part(owner: str | None) -> bool:
    identity = current_identity()
    if identity is None:
        return workers.unattended()
    if owner and owner == me():
        return True
    return owner is None and allowed("security.manage")


def decided(context: ServiceContext, kb_id: str, source: str, audience: list[str]) -> str:
    rows = context.state.rows(
        "SELECT audience, status FROM pack_approvals WHERE kb_id=? AND source_id=?",
        (kb_id, source),
    )
    held = {str(row["audience"]): str(row["status"]) for row in rows}
    found = [held.get(name, "") for name in audience]
    if all(status == "agreed" for status in found):
        return "agreed"
    if any(status == "declined" for status in found):
        return "declined"
    return "waiting" if all(status in ("waiting", "agreed") for status in found) else "none"


def request(
    context: ServiceContext, kb_id: str, parts: list[dict[str, Any]], audience: list[str]
) -> int:
    from pheasant.services.packs import now

    asked = 0
    for part in parts:
        for name in audience:
            asked += len(
                context.state.execute_returning(
                    "INSERT INTO pack_approvals(kb_id, origin_kb, source_id, audience, status, "
                    "requested_by, requested_at) VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(kb_id, source_id, audience) DO NOTHING RETURNING source_id",
                    (
                        kb_id,
                        part["knowledge_base"],
                        part["source"],
                        name,
                        "waiting",
                        me(),
                        now(),
                    ),
                )
            )
    return asked


def listing(context: ServiceContext, served: bool = False) -> dict[str, Any]:
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT * FROM pack_approvals ORDER BY requested_at, source_id"
        )
    ]
    mine, asked = [], []
    for row in rows:
        if str(row["audience"]).startswith(SERVED) != served:
            continue
        entry = {
            "source": row["source_id"],
            "knowledge_base": row["origin_kb"],
            "audience": row["audience"],
            "status": row["status"],
            "requested_by": row["requested_by"],
            "requested_at": row["requested_at"],
        }
        if owns_part(part_owner(context, str(row["source_id"]), str(row["origin_kb"]))):
            mine.append(entry)
        if row["requested_by"] == me():
            asked.append({**entry, "for": row["kb_id"]})
    return {"to_decide": mine, "asked": asked}


def decide(context: ServiceContext, source: str, audience: str, agree: bool) -> dict[str, Any]:
    identity = current_identity()
    if identity is not None and not identity.is_person:
        raise PermissionDenied("sources.manage")
    if audience.startswith(SERVED):
        from pheasant.services.errors import PersonRequired
        from pheasant.services.served_grants import signed_in

        if not signed_in():
            raise PersonRequired("Agreeing to serve a part")
    rows = context.state.rows(
        "SELECT kb_id, origin_kb FROM pack_approvals WHERE source_id=? AND audience=?",
        (source, audience),
    )
    if not rows:
        raise InvalidRequest("nobody has asked to share that source with that audience")
    origin = str(rows[0]["origin_kb"])
    if not owns_part(part_owner(context, source, origin)):
        raise PermissionDenied("security.manage")
    from pheasant.services.packs import now

    status = "agreed" if agree else "declined"
    context.state.execute(
        "UPDATE pack_approvals SET status=?, decided_by=?, decided_at=? "
        "WHERE source_id=? AND audience=?",
        (status, me(), now(), source, audience),
    )
    audit.record(
        context.state,
        f"pack.part_{status}",
        "source",
        source,
        knowledge_base=origin,
        details={"audience": audience},
    )
    return {"source": source, "audience": audience, "status": status}
