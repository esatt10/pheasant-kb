from __future__ import annotations

import logging
from typing import Any

from pheasant.persistence import access_grants, auth_tokens, fleet_store
from pheasant.security import entra
from pheasant.security.identity import Identity
from pheasant.services.errors import SignInFailed

logger = logging.getLogger("pheasant.services.identity")

_RANK = {"Reader": 1, "Contributor": 2, "Admin": 3}


def higher_role(first: str | None, second: str | None) -> str | None:
    return max((first, second), key=lambda role: _RANK.get(role or "", 0)) or None


def sign_in_options(settings: Any) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    labels = {one.tenant_id: one.label for one in settings.other_providers}
    for tenant in settings.home_tenants():
        name = labels.get(tenant) or entra.provider_name(tenant)
        slug = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-") or "provider"
        taken = {one["id"] for one in found}
        key = slug if slug not in taken else f"{slug}-{len(found) + 1}"
        found.append({"id": key, "name": name, "tenant_id": tenant})
    return found


class DelegatedAccess:
    config: Any
    settings: Any
    state: Any
    kb_id: str
    verifier: Any
    _verifiers: dict[tuple[str, bool], Any]
    _lock: Any
    entra_enabled: bool

    @property
    def delegated(self) -> bool:
        return bool(self.entra_enabled and self.settings.delegated_access)

    def grants(self) -> access_grants.Snapshot:
        return access_grants.snapshot(self.state, self.kb_id)

    def _withdrawn(self, identity: Identity, names: Any = ()) -> bool:
        if not identity.is_person:
            return False
        return self.grants().is_disabled(identity.subject, (identity.principal, *tuple(names)))

    def _session_hours(self) -> int:
        from pheasant.services.offboarding import session_limits

        return session_limits(self.state, self.kb_id, self.settings)["hours"]

    def _session_live(self, record: dict[str, Any]) -> bool:
        if str(record.get("kind")) != "session":
            return True
        from datetime import UTC, datetime, timedelta

        from pheasant.services.offboarding import session_limits

        limits = session_limits(self.state, self.kb_id, self.settings)
        now = datetime.now(UTC)

        def _at(value: Any) -> datetime | None:
            if not value:
                return None
            try:
                stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                return None
            return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)

        created = _at(record.get("created_at"))
        if created is not None and created + timedelta(hours=limits["hours"]) < now:
            return False
        idle = limits["idle_minutes"]
        last = _at(record.get("last_used_at")) or created
        return not (idle and last is not None and last + timedelta(minutes=idle) < now)

    def _granted_role(self, identity: Identity) -> str | None:
        snapshot = self.grants()
        tenant = identity.tenant_id
        org = snapshot.orgs.get(tenant)
        if tenant not in self.settings.home_tenants() and tenant not in self.admitted_tenants():
            return None
        grant = snapshot.user(tenant, identity.subject, identity.principal)
        role = higher_role(grant.get("role") if grant else None, org.get("role") if org else None)
        return higher_role(role, self._fleet_role(identity))

    def providers(self) -> list[dict[str, str]]:
        return sign_in_options(self.settings)

    def _client_id(self, tenant_id: str) -> str:
        other = self.settings.other_provider(tenant_id)
        return other.client_id if other is not None else self.settings.client_id

    def admitted_tenants(self) -> set[str]:
        if not self.delegated:
            return set()
        return set(self.grants().orgs) | fleet_store.admin_tenants(self.config)

    def _fleet_role(self, identity: Identity) -> str | None:
        for admin in fleet_store.slot_admins(self.config):
            if admin.get("tenant_id") != identity.tenant_id:
                continue
            if admin.get("subject") and admin["subject"] == identity.subject:
                return "Admin"
            if not admin.get("subject") and admin.get("email") == identity.principal:
                return "Admin"
        return None

    def _bind_grant(self, identity: Identity, names: tuple[str, ...] = ()) -> None:
        if not self.delegated or not identity.subject:
            return
        grants = self.grants()
        grant = None
        for name in (identity.principal, *names):
            grant = grants.user(identity.tenant_id, identity.subject, name)
            if grant is not None:
                break
        if grant is None or grant.get("subject"):
            return
        try:
            access_grants.bind_subject(
                self.state, self.kb_id, grant["id"], identity.subject, identity.display_name
            )
        except Exception:  # noqa: BLE001 - bookkeeping must never fail a sign-in
            logger.debug("could not bind grant %s", grant["id"], exc_info=True)

    def _verifier_for(self, tenant_id: str, *, id_token: bool = False) -> Any:
        tenant_id = str(tenant_id or "")
        home = tenant_id == self.settings.tenant_id
        if home and not id_token:
            return self.verifier
        other = self.settings.other_provider(tenant_id)
        if not home and other is None and tenant_id not in self.admitted_tenants():
            return None
        with self._lock:
            verifier = self._verifiers.get((tenant_id, id_token))
            if verifier is None:
                audiences = (
                    [self._client_id(tenant_id)]
                    if id_token or other is not None
                    else [self.settings.client_id, *self.settings.audiences]
                )
                verifier = entra.EntraVerifier(tenant_id, audiences)
                self._verifiers[(tenant_id, id_token)] = verifier
        return verifier

    def organization_tenant(self, org: str) -> str:
        named = str(org or "").strip().lower()
        if named in {self.settings.tenant_id.lower(), "home"}:
            return self.settings.tenant_id
        for one in self.providers():
            if named in {one["id"], one["tenant_id"].lower()}:
                return one["tenant_id"]
        for tenant in self.admitted_tenants():
            if tenant.lower() == named:
                return tenant
        if self.delegated and named in self.grants().domains:
            return self.grants().domains[named]
        raise SignInFailed("that organization is not connected to this knowledge base")

    def choice_request(self, credential: str) -> dict[str, Any] | None:
        return auth_tokens.lookup(self.state, credential, kinds=("login_choice",))

    def choose_organization(self, credential: str, org: str, *, base_url: str) -> str:
        record = auth_tokens.consume(self.state, credential, kind="login_choice")
        if record is None:
            raise SignInFailed("the sign-in expired or was already used; start again")
        data = dict(record["data"])
        return self.begin_login(
            flow=str(data.pop("flow", "ui")), base_url=base_url, data=data, org=org or "home"
        )
