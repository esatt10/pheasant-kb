from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.security.identity import (
    ENTRA_SSO,
    ENTRA_TOKEN,
    LOCAL_SESSION,
    current_identity,
)
from pheasant.services import (
    ServiceContext,
    audit,
    kb_dependencies,
    kb_scope,
    pack_approvals,
    pack_scope,
    portability,
    served_links,
    workspaces,
)
from pheasant.services import served_gate as gate
from pheasant.services import served_limits as limits
from pheasant.services.errors import (
    InvalidRequest,
    InvitationClosed,
    KnowledgeBaseExists,
    OriginNotShareable,
    PersonRequired,
    UnknownGrant,
)

INVITE_DAYS = 7
PREFIX = "pheasant-invite:"
MODES = ("passages", "answers")
OPEN = ("draft", "invited", "accepted", "active")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SIGNED_IN = (ENTRA_SSO, ENTRA_TOKEN, LOCAL_SESSION)


@dataclass(frozen=True)
class GrantRequest:
    sources: tuple[str, ...] | None = None
    mode: str | None = None
    per_minute: int | None = None
    share: float | None = None
    ends_at: str | None = None
    person: str | None = None
    keep_words: bool | None = None


def signed_in() -> bool:
    from pheasant.telemetry.usage import current_channel

    if current_channel() in ("mcp", "a2a"):
        return False
    identity = current_identity()
    return identity is None or identity.method in _SIGNED_IN


def _require_person(what: str) -> None:
    if not signed_in():
        raise PersonRequired(what)


def _ends(value: str | None) -> str | None:
    if not value:
        return None
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise InvalidRequest("ends_at is a date such as 2027-03-31") from None
    if len(str(value)) == 10:
        when = when + timedelta(days=1)
    when = when if when.tzinfo else when.replace(tzinfo=UTC)
    if when <= datetime.now(UTC):
        raise InvalidRequest("ends_at is in the past")
    return limits.stamp(when)


def _scope(context: ServiceContext, kb_id: str, audience: str) -> pack_scope.Scope:
    served_links.refuse_keeping(context, kb_id)
    row = kb_scope.lifecycle_row(context.state, kb_id)
    if row is not None and not kb_scope.is_storage(row):
        if row.get("visibility") in ("private", "owner"):
            context.knowledge_base(kb_id)
            raise OriginNotShareable(
                "A private knowledge base cannot be served. Its owner can share it first"
            )
    return pack_scope.resolve(
        context, kb_id, audience=[audience], sealed=False, way=portability.SERVE
    )


def _choices(scope: pack_scope.Scope) -> list[dict[str, Any]]:
    held = {str(e.get("source")): e for e in scope.left_out if e.get("source")}
    found = []
    for name, part in sorted(scope.parts.items()):
        reason = held.get(name) if not part.allowed else None
        found.append(
            {
                "source": name,
                "type": part.type,
                "part": part.label,
                "allowed": part.allowed,
                "waiting": bool(reason and reason["code"] == pack_scope.NEEDS_APPROVAL),
                **(
                    {k: reason[k] for k in ("code", "reason", "owner") if k in reason}
                    if reason
                    else {}
                ),
            }
        )
    return found


def _askable(choice: dict[str, Any], composed: bool) -> bool:
    return choice["allowed"] or (composed and choice["waiting"] and bool(choice.get("owner")))


def preview(context: ServiceContext, knowledge_base: str) -> dict[str, Any]:
    kb_id = _named(context, knowledge_base)
    scope = _scope(context, kb_id, "served:preview")
    return {
        "knowledge_base": kb_id,
        "name": scope.name,
        "sources": _choices(scope),
        "left_out": [e for e in scope.left_out if not e.get("source") or e.get("documents")],
        "limits": limits.parse(),
        "modes": list(MODES),
        "answers_available": gate.answers_here(context) is not None,
        "stops_with_this_computer": _on_a_laptop(context),
        "you_can_confirm": signed_in(),
    }


def _on_a_laptop(context: ServiceContext) -> bool:
    from pheasant.services.local_account import TENANT

    identity = current_identity()
    host = str(getattr(context.config.server, "host", "") or "")
    return host in ("127.0.0.1", "localhost") or bool(identity and identity.tenant_id == TENANT)


def _named(context: ServiceContext, knowledge_base: str) -> str:
    from pheasant.services import fluid_cut

    name = (knowledge_base or "").strip()
    served_links.refuse_keeping(context, name)
    if fluid_cut.is_virtual(context, name):
        return fluid_cut.resolve(context, name).kb_id
    return context.knowledge_base(name)


def _manage(context: ServiceContext, knowledge_base: str) -> str:
    from pheasant.services.knowledge_bases import _require_manager

    kb_id = _named(context, knowledge_base)
    row = kb_scope.lifecycle_row(context.state, kb_id)
    if row is not None and not kb_scope.is_storage(row):
        _require_manager(row)
    elif kb_id == context.config.knowledge_base_id:
        require_permission("sources.manage")
    return kb_id


def _grant(context: ServiceContext, kb_id: str, grant_id: str) -> dict[str, Any]:
    grant = gate.load(context.state, grant_id)
    if grant is None or grant["kb_id"] != kb_id:
        raise UnknownGrant(grant_id)
    if grant["composed"] and not _same_maker(context, grant):
        raise UnknownGrant(grant_id)
    return grant


def _same_maker(context: ServiceContext, grant: dict[str, Any]) -> bool:
    return grant["maker"].get("actor") == _actor(context)


def _actor(context: ServiceContext) -> str:
    from pheasant.services import fluid_cut

    return fluid_cut.builder(context)[1]


def _maker(context: ServiceContext, scope: pack_scope.Scope) -> dict[str, Any]:
    identity = current_identity()
    return {
        "principal": identity.principal if identity is not None else None,
        "method": identity.method if identity is not None else None,
        "tenant_id": identity.tenant_id if identity is not None else "",
        "actor": _actor(context) if scope.composed else None,
        "labels": {p.knowledge_base: p.label for p in scope.parts.values() if p.label},
    }


def _workspace_of(context: ServiceContext, kb_id: str, composed: bool) -> str:
    if not composed:
        return workspaces.workspace_of_kb(context, kb_id)
    return workspaces.caller_workspace_or(context, workspaces.default_workspace(context))


def create(context: ServiceContext, knowledge_base: str, request: GrantRequest) -> dict[str, Any]:
    kb_id = _named(context, knowledge_base)
    grant_id = secrets.token_hex(8)
    scope = _scope(context, kb_id, f"served:{grant_id}")
    if not scope.composed:
        _manage(context, kb_id)
    mode = request.mode or MODES[0]
    if mode not in MODES:
        raise InvalidRequest(f"mode is one of {', '.join(MODES)}")
    if mode == "answers" and gate.answers_here(context) is None:
        raise InvalidRequest("answers only needs a chat model here. Connect one, or serve passages")
    chosen = _pick(scope, request.sources)
    person = (request.person or "").strip().lower() or None
    if person and not _EMAIL.match(person):
        raise InvalidRequest("person is a colleague's sign-in address")
    workspace = _workspace_of(context, kb_id, scope.composed)
    identity, stamp = current_identity(), limits.now()
    status = "draft" if not signed_in() else ("active" if person else "invited")
    owner = _owner(kb_scope.lifecycle_row(context.state, kb_id)) if not scope.composed else None
    if owner is None and identity is not None and identity.is_person:
        owner = identity.principal.lower()
    row = {
        "grant_id": grant_id,
        "kb_id": kb_id,
        "workspace_id": workspace,
        "composed": int(scope.composed),
        "name": scope.name,
        "sources_json": json.dumps(chosen),
        "mode": mode,
        "limits_json": json.dumps(limits.parse(request.per_minute, request.share)),
        "status": status,
        "ends_at": _ends(request.ends_at),
        "owner": owner,
        "owner_json": json.dumps(_maker(context, scope)),
        "person": person,
        "company": f"{workspace}/{person}" if person else None,
        "company_name": person,
        "salt": secrets.token_hex(16),
        "keep_words": int(bool(request.keep_words)),
        "created_by": pack_approvals.me(),
        "created_at": stamp,
        "updated_at": stamp,
    }
    link = _link_name(context, kb_id) if person and status == "active" else None
    columns = ", ".join(row)
    marks = ",".join("?" for _ in row)
    context.state.execute(
        f"INSERT INTO served_grants({columns}) VALUES({marks})", tuple(row.values())
    )
    _audit(context, "grant.created", row, {"mode": mode, "sources": len(chosen)})
    _settle_parts(context, scope, grant_id, chosen)
    grant = _grant(context, kb_id, grant_id)
    if status == "active":
        _add_link(context, str(link), grant, workspace, person)
        _audit(context, "grant.confirmed", row, {"person": person})
    invitation = _invite(context, grant) if status == "invited" else None
    return _told(context, _grant(context, kb_id, grant_id), invitation)


def _owner(row: dict[str, Any] | None) -> str | None:
    owner = str((row or {}).get("owner") or "").lower()
    return owner if "@" in owner else None


def _pick(scope: pack_scope.Scope, wanted: tuple[str, ...] | None) -> list[str]:
    choices = {c["source"]: c for c in _choices(scope)}
    if wanted is None:
        chosen = [n for n, c in choices.items() if c["allowed"]]
    else:
        chosen = []
        for name in dict.fromkeys(str(n).strip() for n in wanted if str(n).strip()):
            choice = choices.get(name) or choices.get(f"{scope.kb_id}~{name}")
            if choice is None:
                raise InvalidRequest(f"{name} is not a source of this knowledge base")
            if not _askable(choice, scope.composed):
                raise OriginNotShareable(f"{name} cannot be served: {choice.get('reason')}")
            chosen.append(choice["source"])
    if not chosen:
        raise OriginNotShareable("Nothing here can be served. Each source says why")
    return sorted(chosen)


def _settle_parts(
    context: ServiceContext, scope: pack_scope.Scope, grant_id: str, chosen: list[str]
) -> None:
    if not scope.composed:
        return
    parts = [
        scope.parts[name] for name in chosen if scope.parts[name].knowledge_base != scope.kb_id
    ]
    asked = [{"source": p.source, "knowledge_base": p.knowledge_base} for p in parts]
    audience = f"served:{grant_id}"
    pack_approvals.request(context, scope.kb_id, asked, [audience])
    for part in parts:
        owner = pack_approvals.part_owner(context, part.source, part.knowledge_base)
        if pack_approvals.owns_part(owner):
            context.state.execute(
                "UPDATE pack_approvals SET status='agreed', decided_by=?, decided_at=? "
                "WHERE kb_id=? AND source_id=? AND audience=? AND status='waiting'",
                (pack_approvals.me(), limits.now(), scope.kb_id, part.source, audience),
            )


def _invite(context: ServiceContext, grant: dict[str, Any]) -> str:
    token = secrets.token_urlsafe(32)
    expires = limits.stamp(datetime.now(UTC) + timedelta(days=INVITE_DAYS))
    context.state.execute(
        "UPDATE served_grants SET status='invited', invite_hash=?, invite_expires=?, updated_at=? "
        "WHERE grant_id=? AND status IN ('draft','invited')",
        (_hash(token), expires, limits.now(), grant["grant_id"]),
    )
    _audit(context, "grant.invited", grant, {"expires": expires})
    return f"{PREFIX}{token}"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _audit(
    context: ServiceContext, action: str, grant: dict[str, Any], details: dict[str, Any]
) -> None:
    audit.record(
        context.state,
        action,
        "grant",
        str(grant["grant_id"]),
        knowledge_base=str(grant["kb_id"]),
        details={k: v for k, v in details.items() if v is not None},
    )


def invited(token: str | None) -> bool:
    return str(token or "").strip().startswith(PREFIX)


def _by_invitation(context: ServiceContext, token: str) -> dict[str, Any]:
    digest = _hash(str(token).strip().removeprefix(PREFIX))
    rows = context.state.rows("SELECT grant_id FROM served_grants WHERE invite_hash=?", (digest,))
    grant = gate.load(context.state, str(rows[0]["grant_id"])) if rows else None
    if (
        grant is None
        or grant["status"] != "invited"
        or gate.expired(grant)
        or str(grant["invite_expires"]) <= limits.now()
    ):
        raise InvitationClosed()
    return grant


def _company(context: ServiceContext, workspace: str) -> dict[str, Any]:
    row = next(
        (r for r in workspaces.directory(context, fresh=True) if r["workspace_id"] == workspace), {}
    )
    return {
        "name": str(row.get("name") or workspace),
        "tenant": workspaces.tenant_of(context, workspace),
    }


def inspect(context: ServiceContext, token: str) -> dict[str, Any]:
    require_permission("sources.manage")
    grant = _by_invitation(context, token)
    return {
        "kind": "invitation",
        "name": grant["name"],
        "from": _company(context, str(grant["workspace_id"])),
        "mode": grant["mode"],
        "limits": {
            "per_minute": grant["limits"]["per_minute"],
            "passages": "up to 8 short passages a question",
        },
        "ends_at": grant["ends_at"],
        "expires_at": grant["invite_expires"],
        "you_can_accept": signed_in(),
        "next": {"action": "accept", "who": ["an Admin of your workspace"]},
    }


def accept(
    context: ServiceContext, token: str, name: str | None = None, workspace: str | None = None
) -> dict[str, Any]:
    from pheasant.services.pack_open import _workspace

    require_permission("security.manage")
    _require_person("Accepting an invitation")
    grant = _by_invitation(context, token)
    here = _workspace(context, workspace)
    if here == grant["workspace_id"]:
        raise InvalidRequest(
            "this invitation is for another company. Invite a colleague by their sign-in address"
        )
    link = _link_name(context, name or str(grant["name"]), exact=bool(name))
    company = _company(context, here)
    taken = context.state.execute_returning(
        "UPDATE served_grants SET status='accepted', invite_hash=NULL, company=?, company_name=?, "
        "company_tenant=?, accepted_by=?, accepted_at=?, updated_at=? "
        "WHERE grant_id=? AND status='invited' AND invite_hash=? RETURNING grant_id",
        (
            here,
            company["name"],
            company["tenant"],
            pack_approvals.me(),
            limits.now(),
            limits.now(),
            grant["grant_id"],
            grant["invite_hash"],
        ),
    )
    if not taken:
        raise InvitationClosed()
    held = _add_link(context, link, grant, here, None)
    audit.record(
        context.state,
        "grant.accepted",
        "grant",
        str(grant["grant_id"]),
        details={"company": company["name"], "name": link},
    )
    return served_links.entry(context, held)


def _link_name(context: ServiceContext, wanted: str, exact: bool = False) -> str:
    from pheasant.services.knowledge_bases import slug

    base = slug(wanted)
    if not kb_scope.KB_ID.match(base):
        raise InvalidRequest("that name needs letters or digits")
    if not kb_dependencies.name_taken(context, base):
        return base
    if exact:
        raise KnowledgeBaseExists(base)
    for number in range(2, 100):
        if not kb_dependencies.name_taken(context, f"{base}-{number}"):
            return f"{base}-{number}"
    raise KnowledgeBaseExists(base)


def _add_link(
    context: ServiceContext, name: str, grant: dict[str, Any], workspace: str, person: str | None
) -> dict[str, Any]:
    stamp = limits.now()
    row = {
        "name": name,
        "workspace_id": workspace,
        "grant_id": grant["grant_id"],
        "person": person,
        "in_workspace_search": 0,
        "keep_words": 0,
        "accepted_by": pack_approvals.me(),
        "created_at": stamp,
        "updated_at": stamp,
    }
    context.state.execute(
        f"INSERT INTO served_links({', '.join(row)}) VALUES({','.join('?' for _ in row)})",
        tuple(row.values()),
    )
    kb_scope.invalidate()
    return row


def confirm(context: ServiceContext, knowledge_base: str, grant_id: str) -> dict[str, Any]:
    kb_id = _manage(context, knowledge_base)
    _require_person("Confirming who may ask")
    grant = _grant(context, kb_id, grant_id)
    invitation = None
    if gate.ended(grant):
        raise UnknownGrant(grant_id)
    if grant["status"] == "draft" and grant["person"]:
        link = _link_name(context, kb_id)
        _activate(context, grant, "draft")
        _add_link(context, link, grant, str(grant["workspace_id"]), str(grant["person"]))
    elif grant["status"] in ("draft", "invited"):
        invitation = _invite(context, grant)
    elif grant["status"] == "accepted":
        _activate(context, grant, "accepted")
    elif gate.paused(context, grant):
        _take_over(context, grant)
    else:
        raise InvalidRequest("this grant is already active")
    return _told(context, _grant(context, kb_id, grant_id), invitation)


def _told(context: ServiceContext, grant: dict[str, Any], invitation: str | None) -> dict[str, Any]:
    found = shape(context, grant)
    if invitation:
        found["invitation"], found["invitation_expires"] = invitation, grant["invite_expires"]
    return found


def _activate(context: ServiceContext, grant: dict[str, Any], before: str) -> None:
    done = context.state.execute_returning(
        "UPDATE served_grants SET status='active', confirmed_by=?, confirmed_at=?, updated_at=? "
        "WHERE grant_id=? AND status=? RETURNING grant_id",
        (pack_approvals.me(), limits.now(), limits.now(), grant["grant_id"], before),
    )
    if not done:
        raise UnknownGrant(str(grant["grant_id"]))
    details = {"company": grant["company_name"], "tenant": grant["company_tenant"]}
    _audit(context, "grant.confirmed", grant, details)


def _take_over(context: ServiceContext, grant: dict[str, Any]) -> None:
    if grant["composed"]:
        raise InvalidRequest("its owner left, so make the knowledge base again and serve that one")
    context.state.execute(
        "UPDATE served_grants SET owner=?, updated_at=? WHERE grant_id=?",
        (pack_approvals.me(), limits.now(), grant["grant_id"]),
    )
    _audit(context, "grant.taken_over", grant, {"was": grant["owner"]})


def change(
    context: ServiceContext, knowledge_base: str, grant_id: str, request: GrantRequest
) -> dict[str, Any]:
    kb_id = _manage(context, knowledge_base)
    grant = _grant(context, kb_id, grant_id)
    if gate.ended(grant):
        raise UnknownGrant(grant_id)
    before = grant["limits"]
    after = limits.parse(
        before["per_minute"] if request.per_minute is None else request.per_minute,
        before["share"] if request.share is None else request.share,
    )
    mode = request.mode or grant["mode"]
    if mode not in MODES:
        raise InvalidRequest(f"mode is one of {', '.join(MODES)}")
    ends = grant["ends_at"]
    if request.ends_at is not None:
        ends = _ends(request.ends_at)
    sources, scope = list(grant["sources"]), None
    if request.sources is not None:
        scope = _scope(context, kb_id, gate.audience(grant))
        sources = _pick(scope, request.sources)
    words = bool(grant["keep_words"]) if request.keep_words is None else request.keep_words
    wider = (
        limits.wider(before, after)
        or bool(set(sources) - set(grant["sources"]))
        or (mode == "passages" and grant["mode"] == "answers")
        or (grant["ends_at"] is not None and (ends is None or ends > grant["ends_at"]))
    )
    if wider and grant["status"] != "draft":
        _require_person("Widening what is served")
    context.state.execute(
        "UPDATE served_grants SET sources_json=?, mode=?, limits_json=?, ends_at=?, keep_words=?, "
        "updated_at=? WHERE grant_id=?",
        (
            json.dumps(sources),
            mode,
            json.dumps(after),
            ends,
            int(bool(words)),
            datetime.now(UTC).isoformat(),
            grant_id,
        ),
    )
    if scope is not None:
        _settle_parts(context, scope, grant_id, sources)
    details = {"wider": wider, "mode": mode, "sources": len(sources), "ends_at": ends, **after}
    _audit(context, "grant.changed", grant, details)
    return shape(context, _grant(context, kb_id, grant_id))


def end(context: ServiceContext, knowledge_base: str, grant_id: str) -> dict[str, Any]:
    kb_id = _manage(context, knowledge_base)
    grant = _grant(context, kb_id, grant_id)
    context.state.execute(
        "UPDATE served_grants SET status='ended', invite_hash=NULL, ended_by=?, ended_at=?, "
        "updated_at=? WHERE grant_id=? AND status<>'ended'",
        (pack_approvals.me(), limits.now(), limits.now(), grant_id),
    )
    _audit(context, "grant.ended", grant, {"company": grant["company_name"]})
    return shape(context, _grant(context, kb_id, grant_id))


def listing(context: ServiceContext, knowledge_base: str) -> dict[str, Any]:
    limits.prune(context.state)
    kb_id = _manage(context, knowledge_base)
    rows = context.state.rows(
        "SELECT grant_id FROM served_grants WHERE kb_id=? ORDER BY created_at DESC", (kb_id,)
    )
    grants = [gate.load(context.state, str(r["grant_id"])) for r in rows]
    return {
        "knowledge_base": kb_id,
        "grants": [
            shape(context, grant)
            for grant in grants
            if grant and (not grant["composed"] or _same_maker(context, grant))
        ],
    }


def _asked(context: ServiceContext, grant_id: str) -> dict[str, Any]:
    row = context.state.rows(
        "SELECT COUNT(*) AS n, COALESCE(SUM(passages),0) AS passages, MAX(created_at) AS last "
        "FROM served_crossings WHERE grant_id=? AND side='serving' AND operation IN "
        "('search','ask')",
        (grant_id,),
    )[0]
    return {"questions": int(row["n"]), "passages": int(row["passages"]), "last_at": row["last"]}


def _next(status: str, grant: dict[str, Any]) -> dict[str, Any] | None:
    owner = [str(grant["owner"] or "whoever manages this knowledge base")]
    if status == "draft":
        return {"action": "confirm", "who": owner}
    if status == "invited":
        return {"action": "accept the invitation", "who": ["an Admin at the other company"]}
    if status == "accepted":
        return {"action": "confirm", "who": owner}
    if status == "paused":
        return {"action": "take it over", "who": ["whoever manages this knowledge base"]}
    return None


def shape(context: ServiceContext, grant: dict[str, Any]) -> dict[str, Any]:
    status, why = str(grant["status"]), None
    if gate.ended(grant):
        status = "ended"
    elif status == "active" and (why := gate.paused(context, grant)):
        status = "paused"
    elif status == "invited" and str(grant["invite_expires"] or "") <= limits.now():
        status = "expired"
    reached = None
    if status in OPEN:
        with gate.serving(context, grant):
            reached = gate.reach(context, grant, fresh=True)
    parts = []
    if reached is not None:
        for part, sources in sorted(reached.by_part.items()):
            size = limits.part_size(context.state, part, sources)
            allowance = limits.ceiling(size, grant["limits"])
            used = limits.usage(context.state, grant["company"], part)
            near = used["passages"] >= limits.WARN_AT * allowance
            parts.append(
                {
                    "knowledge_base": part,
                    "sources": sources,
                    "limit": allowance,
                    **used,
                    "near": near,
                }
            )
    return {
        "grant": grant["grant_id"],
        "knowledge_base": grant["kb_id"],
        "name": grant["name"],
        "status": status,
        **({"why": why} if why else {}),
        "who": {
            "kind": "colleague" if grant["person"] else "company",
            "name": grant["company_name"],
            "tenant": grant["company_tenant"],
            "accepted_by": grant["accepted_by"],
            "confirmed_by": grant["confirmed_by"],
        },
        "mode": grant["mode"],
        "limits": grant["limits"],
        "ends_at": grant["ends_at"],
        "sources": grant["sources"],
        "not_served_now": list(reached.left_out) if reached is not None else [],
        "parts": parts,
        "asked": _asked(context, str(grant["grant_id"])),
        "keep_words": bool(grant["keep_words"]),
        "created_by": grant["created_by"],
        "created_at": grant["created_at"],
        "next": _next(status, grant),
    }


def requests(context: ServiceContext) -> dict[str, Any]:
    found = pack_approvals.listing(context, served=True)
    grants: dict[str, Any] = {}
    out: dict[str, Any] = {}
    for side, entries in found.items():
        out[side] = []
        for held in entries:
            grant_id = str(held["audience"]).removeprefix("served:")
            grant = grants.setdefault(grant_id, gate.load(context.state, grant_id))
            if grant is None or gate.ended(grant):
                continue
            out[side].append(
                {
                    **{k: v for k, v in held.items() if k != "audience"},
                    "grant": grant_id,
                    "company": grant["company_name"] or "a company that has not accepted yet",
                    "mode": grant["mode"],
                    "limits": grant["limits"],
                    "ends_at": grant["ends_at"],
                }
            )
    return out


def decide(context: ServiceContext, grant_id: str, source: str, agree: bool) -> dict[str, Any]:
    _require_person("Agreeing to serve a part")
    if gate.load(context.state, grant_id) is None:
        raise UnknownGrant(grant_id)
    found = pack_approvals.decide(context, source, f"served:{grant_id}", agree)
    return {"grant": grant_id, "source": source, "status": found["status"]}


def served_elsewhere(state: Any, kb_id: str) -> int:
    now = limits.now()
    rows = state.rows(
        "SELECT g.kb_id, g.composed, g.sources_json FROM served_grants g "
        "WHERE g.status='active' AND (g.ends_at IS NULL OR g.ends_at > ?)",
        (now,),
    )
    return sum(
        1
        for r in rows
        if str(r["kb_id"]) == kb_id
        or (
            r["composed"]
            and any(str(name).startswith(f"{kb_id}~") for name in json.loads(r["sources_json"]))
        )
    )
