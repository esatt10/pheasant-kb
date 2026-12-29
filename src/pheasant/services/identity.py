from __future__ import annotations

import base64
import hashlib
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from pheasant.persistence import auth_tokens
from pheasant.security import entra, extension_clients
from pheasant.security.identity import (
    API_TOKEN,
    ENTRA_SSO,
    ENTRA_TOKEN,
    EXTENSION_OAUTH,
    LOCAL_SESSION,
    MCP_OAUTH,
    PERSONAL_KEY,
    SHARED_TOKEN_PRINCIPAL,
    Identity,
)
from pheasant.services.errors import (
    IdentityNotConfigured,
    InvalidRequest,
    PersonIdentityRequired,
    SignInFailed,
)
from pheasant.services.identity_delegation import DelegatedAccess, higher_role

logger = logging.getLogger(__name__)

_BEARER_KINDS = {
    "session": ENTRA_SSO,
    "personal": PERSONAL_KEY,
    "oauth_access": MCP_OAUTH,
    "local_session": LOCAL_SESSION,
}
CACHE_SECONDS = 60.0
TOUCH_SECONDS = 300.0
LOGIN_SCOPE = "openid profile email"
LOGIN_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(minutes=5)
MAX_KEY_NAME = 80


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


@dataclass
class LoginResult:
    identity: Identity
    flow: str
    data: dict[str, Any]


class IdentityService(DelegatedAccess):
    def __init__(self, config: Any, state: Any) -> None:
        self.config = config
        self.state = state
        self.settings = config.security.entra
        from pheasant.security.authorization import ROLE_PERMISSIONS

        for (_tenant, subject), role in self.settings.pinned().items():
            if not subject or role not in ROLE_PERMISSIONS:
                raise ValueError("Entra role_assignments needs an object id and a valid app role")
        token_env = str(getattr(config.security.api_auth, "token_env", "") or "")
        self._shared = os.environ.get(token_env, "").strip() if token_env else ""
        self._role_tokens = []
        for name, role in config.security.api_auth.role_tokens.items():
            if role not in ROLE_PERMISSIONS:
                raise ValueError(f"unknown role for security.api_auth.role_tokens: {role}")
            value = os.environ.get(name, "").strip()
            if value:
                boundary_names = (
                    config.graph.query_service_token_env,
                    config.ingestion.landing_service_token_env,
                    config.sync.concurrency.remote_worker_token_env,
                )
                if any(value == os.environ.get(boundary, "") for boundary in boundary_names):
                    raise ValueError(
                        "role API tokens must differ from internal service credentials"
                    )
                if value == self._shared or any(value == entry[0] for entry in self._role_tokens):
                    raise ValueError(
                        "role API tokens must be distinct from each other and the admin token"
                    )
                self._role_tokens.append((value, name, role))
        audiences = [self.settings.client_id, *self.settings.audiences]
        self.verifier = entra.EntraVerifier(self.settings.tenant_id, audiences)
        self.kb_id = str(getattr(config, "knowledge_base_id", "") or "")
        self._verifiers: dict[tuple[str, bool], entra.EntraVerifier] = {}
        self._cache: dict[str, tuple[Identity, float]] = {}
        self._withdrawals: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())
        self._touched: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def entra_enabled(self) -> bool:
        s = self.settings
        return bool(s.enabled and s.tenant_id and s.client_id)

    @property
    def shared_token_enabled(self) -> bool:
        return bool(self._shared or self._role_tokens)

    @property
    def enforcing(self) -> bool:
        from pheasant.services.local_account import enabled as local_enabled

        return (
            self.shared_token_enabled
            or self.entra_enabled
            or bool(self.config.security.api_auth.role_tokens)
            or local_enabled()
        )

    def public_url(self, fallback: str = "") -> str:
        return (str(self.settings.public_url or "") or fallback).rstrip("/")

    def describe(self) -> dict[str, Any]:
        return {
            "telemetry": {
                "ui_enabled": self.config.observability.ui_events,
                "sample_ratio": self.config.observability.sample_ratio,
            },
            "authorization": {"version": 1, "roles": ["Admin", "Contributor", "Reader"]},
            "shared_token": self.shared_token_enabled,
            "entra": self.entra_enabled,
            "login_url": "/auth/login" if self.entra_enabled else None,
            "provider": self.provider(),
            "providers": self.providers() if self.entra_enabled else [],
            "tenant_id": self.settings.tenant_id if self.entra_enabled else None,
            "client_id": self.settings.client_id if self.entra_enabled else None,
            "scope": self.api_scope() if self.entra_enabled else None,
            "delegated_access": self.delegated,
            "organizations": bool(self.admitted_tenants()),
        }

    def provider(self) -> str | None:
        if not self.entra_enabled or self.settings.other_providers:
            return None
        name = entra.provider_name(self.settings.tenant_id)
        return None if name != "Microsoft" and self.admitted_tenants() else name

    def api_scope(self) -> str:
        return f"api://{self.settings.client_id}/access"

    def _require_entra(self) -> None:
        if not self.entra_enabled:
            raise IdentityNotConfigured()

    def _roles_admitted(self, roles: list[str]) -> bool:
        allowed = [r for r in self.settings.allowed_roles or [] if r]
        return not allowed or any(role in allowed for role in roles)

    def authenticate(self, bearer: str) -> Identity | None:
        bearer = (bearer or "").strip()
        if not bearer:
            return None
        if self._shared and secrets.compare_digest(
            bearer.encode("utf-8", "surrogateescape"), self._shared.encode("utf-8")
        ):
            return Identity(SHARED_TOKEN_PRINCIPAL, API_TOKEN, roles=("Admin",))
        for value, name, role in self._role_tokens:
            if secrets.compare_digest(bearer.encode(), value.encode()):
                return Identity(f"api-token:{name}", API_TOKEN, roles=(role,))
        key = hashlib.sha256(bearer.encode("utf-8", "surrogateescape")).hexdigest()
        now = time.monotonic()
        self._follow_withdrawals()
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached[1] > now:
                from pheasant.services.local_account import TENANT

                if cached[0].tenant_id != TENANT:
                    return self._current_grant(cached[0])
        identity = self._resolve(bearer)
        if identity is not None:
            with self._lock:
                if len(self._cache) > 4096:
                    self._cache.clear()
                lifetime = CACHE_SECONDS
                if identity.expires_at is not None:
                    lifetime = min(lifetime, max(0.0, identity.expires_at - time.time()))
                self._cache[key] = (identity, now + lifetime)
        return self._current_grant(identity) if identity is not None else None

    def _current_grant(self, identity: Identity) -> Identity | None:
        from pheasant.security.authorization import ROLE_PERMISSIONS, permissions
        from pheasant.services import local_account

        if identity.tenant_id == local_account.TENANT:
            return identity if local_account.enabled() else None
        if self._withdrawn(identity):
            return None
        assignments = self.settings.role_assignments
        delegated = self.delegated
        if not identity.is_person or (assignments is None and not delegated):
            return identity
        home = identity.tenant_id in self.settings.home_tenants()
        role = self.settings.pinned().get((identity.tenant_id, identity.subject))
        if delegated:
            role = higher_role(role, self._granted_role(identity))
        elif not home:
            return None
        if role not in ROLE_PERMISSIONS:
            return None
        if delegated and identity.method in {ENTRA_SSO, ENTRA_TOKEN}:
            ceiling = ROLE_PERMISSIONS[role]
        else:
            ceiling = permissions(identity)
        capped = ceiling & ROLE_PERMISSIONS[role]
        effective = next(
            (
                name
                for name in ("Admin", "Contributor", "Reader")
                if ROLE_PERMISSIONS[name] <= capped
            ),
            None,
        )
        return replace(identity, roles=(effective,) if effective else (), permissions=tuple(capped))

    def refresh_identity(self, identity: Identity) -> Identity | None:
        return self._current_grant(identity)

    def _resolve(self, bearer: str) -> Identity | None:
        if bearer.startswith(auth_tokens.PREFIX):
            record = auth_tokens.lookup(self.state, bearer, kinds=tuple(_BEARER_KINDS))
            if record is None or not self._session_live(record):
                return None
            self._touch(record["id"])
            method = _BEARER_KINDS[record["kind"]]
            if record["kind"] == "oauth_access" and record["data"].get("method") == EXTENSION_OAUTH:
                method = EXTENSION_OAUTH
            return Identity(
                principal=str(record.get("principal") or ""),
                method=method,
                client_id=str(record.get("client_id") or "")
                if record["kind"] == "oauth_access"
                else "",
                display_name=str(record.get("display_name") or ""),
                subject=str(record.get("subject") or ""),
                roles=tuple(record.get("roles") or ()),
                token_id=record["id"],
                client_name=str(record.get("name") or "") if record["kind"] == "personal" else "",
                tenant_id=str(record["data"].get("tenant_id") or self.settings.tenant_id),
                permissions=tuple(record["data"]["permissions"])
                if "permissions" in record["data"]
                else None,
                expires_at=datetime.fromisoformat(record["expires_at"]).timestamp()
                if record.get("expires_at")
                else None,
            )
        if self.entra_enabled and entra.looks_like_jwt(bearer):
            verifier = self._verifier_for(entra.unverified_tenant(bearer))
            claims = verifier.verify(bearer) if verifier is not None else None
            if claims is None:
                return None
            roles = entra.roles_of(claims)
            if not self.delegated and not self._roles_admitted(roles):
                return None
            identity = Identity(
                principal=entra.principal_of(claims),
                method=ENTRA_TOKEN,
                display_name=str(claims.get("name") or ""),
                subject=str(claims.get("oid") or ""),
                roles=tuple(roles),
                tenant_id=str(claims.get("tid") or ""),
                expires_at=float(claims["exp"]) + entra.CLOCK_SKEW_SECONDS,
            )
            self._bind_grant(identity, entra.names_of(claims))
            return identity
        return None

    def _touch(self, token_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._touched.get(token_id, 0.0) < TOUCH_SECONDS:
                return
            self._touched[token_id] = now
        try:
            auth_tokens.touch(self.state, token_id)
        except Exception:  # noqa: BLE001 - bookkeeping must never fail a request
            logger.debug("could not record last use of %s", token_id, exc_info=True)

    def _follow_withdrawals(self) -> None:
        try:
            grants = self.grants()
        except Exception:  # noqa: BLE001 -- the grant check on this request reports it
            return
        seen = (frozenset(grants.disabled_subjects), frozenset(grants.disabled_emails))
        with self._lock:
            if seen != self._withdrawals:
                self._withdrawals = seen
                self._cache.clear()

    def forget(self) -> None:
        with self._lock:
            self._cache.clear()

    def begin_login(
        self, *, flow: str, base_url: str, data: dict[str, Any], org: str | None = None
    ) -> str:
        self._require_entra()
        tenant = self.settings.tenant_id
        orgs = self.admitted_tenants()
        if org:
            tenant = self.organization_tenant(org)
        elif orgs or self.settings.other_providers:
            choice, _row = auth_tokens.issue(
                self.state, kind="login_choice", lifetime=LOGIN_TTL, data={"flow": flow, **data}
            )
            return f"{self.public_url(base_url)}/auth/choose?request={choice}"
        verifier, challenge = _pkce_pair()
        nonce = secrets.token_urlsafe(16)
        state, _row = auth_tokens.issue(
            self.state,
            kind="login",
            lifetime=LOGIN_TTL,
            data={"flow": flow, "nonce": nonce, "verifier": verifier, "tenant": tenant, **data},
        )
        query = {
            "client_id": self._client_id(tenant),
            "response_type": "code",
            "response_mode": "query",
            "redirect_uri": self.redirect_uri(base_url),
            "scope": LOGIN_SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if entra.asks_which_account(tenant):
            query["prompt"] = "select_account"
        return f"{entra.authorize_endpoint(tenant)}?{urlencode(query)}"

    def redirect_uri(self, base_url: str) -> str:
        return f"{self.public_url(base_url)}/auth/callback"

    def complete_login(self, *, code: str, state: str, base_url: str) -> LoginResult:
        self._require_entra()
        login = auth_tokens.consume(self.state, state, kind="login")
        if login is None:
            raise SignInFailed("the sign-in expired or was already used; start again")
        data = dict(login["data"])
        tenant = str(data.pop("tenant", "") or self.settings.tenant_id)
        form = {
            "client_id": self._client_id(tenant),
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri(base_url),
            "code_verifier": data.pop("verifier", ""),
            "scope": LOGIN_SCOPE,
            **self._client_credential(tenant),
        }
        try:
            reply = entra.token_request(tenant, form)
        except entra.EntraUnavailable as exc:
            logger.warning("Entra refused the sign-in code: %s", exc)
            raise SignInFailed("the identity provider did not accept the sign-in code") from exc
        id_token = str(reply.get("id_token") or "")
        verifier = self._verifier_for(tenant, id_token=True)
        claims = (
            verifier.verify(id_token, nonce=str(data.pop("nonce", "")))
            if verifier is not None
            else None
        )
        if claims is None:
            raise SignInFailed("the identity token could not be verified")
        roles = entra.roles_of(claims)
        if not self.delegated and not self._roles_admitted(roles):
            raise SignInFailed("this account has not been granted access to this region")
        identity = Identity(
            principal=entra.principal_of(claims),
            method=ENTRA_SSO,
            display_name=str(claims.get("name") or ""),
            subject=str(claims.get("oid") or ""),
            roles=tuple(roles),
            tenant_id=str(claims.get("tid") or ""),
        )
        self._bind_grant(identity, entra.names_of(claims))
        if self._withdrawn(identity, entra.names_of(claims)):
            logger.warning("sign-in refused: access withdrawn for subject=%s", identity.subject)
            raise SignInFailed("this account's access to this region has been withdrawn")
        granted = self._current_grant(identity)
        if granted is None:
            logger.warning(
                "sign-in refused: no grant or role for subject=%s tenant=%s names=%s",
                identity.subject,
                identity.tenant_id,
                ",".join(entra.names_of(claims)) or "-",
            )
            raise SignInFailed("this account has not been granted access to this region")
        identity = granted
        logger.info("sign-in: principal=%s flow=%s", identity.principal, data.get("flow"))
        return LoginResult(identity=identity, flow=str(data.pop("flow", "ui")), data=data)

    def _client_credential(self, tenant: str) -> dict[str, str]:
        other = self.settings.other_provider(tenant)
        if other is not None:
            secret = os.environ.get(other.client_secret_env, "")
            if not secret:
                raise SignInFailed(
                    f"the region has no client credential ({other.client_secret_env})"
                )
            return {"client_secret": secret}
        federated = str(self.settings.federated_identity_client_id or "").strip()
        if federated:
            assertion = entra.managed_identity_token("api://AzureADTokenExchange", federated)
            return {
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": assertion,
            }
        secret = os.environ.get(str(self.settings.client_secret_env or ""), "")
        if not secret:
            raise SignInFailed(
                "the region has no client credential (federated_identity_client_id or "
                f"{self.settings.client_secret_env})"
            )
        return {"client_secret": secret}

    def issue_session(self, identity: Identity) -> str:
        credential, _ = auth_tokens.issue(
            self.state,
            kind="session",
            lifetime=timedelta(hours=self._session_hours()),
            principal=identity.principal,
            display_name=identity.display_name,
            subject=identity.subject,
            roles=identity.roles,
            data={
                "tenant_id": identity.tenant_id,
                "permissions": list(self._permissions(identity)),
            },
        )
        return credential

    def create_personal_key(
        self, identity: Identity | None, *, name: str, days: int, role: str | None = None
    ) -> dict:
        if identity is None or not identity.is_person:
            raise PersonIdentityRequired()
        from pheasant.security.authorization import require_permission

        require_permission("keys.self")
        identity = self._current_grant(identity)
        if identity is None:
            raise PersonIdentityRequired()
        from pheasant.security.authorization import ROLE_PERMISSIONS, PermissionDenied

        key_roles = identity.roles
        ceiling = self._permissions(identity)
        if role is not None:
            if role not in ROLE_PERMISSIONS or not ROLE_PERMISSIONS[role] <= ceiling:
                raise PermissionDenied("keys.self")
            key_roles = (role,)
            ceiling = ROLE_PERMISSIONS[role]
        name = (name or "").strip()[:MAX_KEY_NAME]
        if not name:
            raise InvalidRequest("a personal key needs a name")
        limit = max(1, int(self.settings.personal_key_max_days))
        days = int(days or limit)
        if days < 1 or days > limit:
            raise InvalidRequest(f"a personal key lasts between 1 and {limit} days")
        credential, row = auth_tokens.issue(
            self.state,
            kind="personal",
            lifetime=timedelta(days=days),
            principal=identity.principal,
            display_name=identity.display_name,
            subject=identity.subject,
            roles=key_roles,
            data={"tenant_id": identity.tenant_id, "permissions": sorted(ceiling)},
            name=name,
        )
        logger.info("personal key created: principal=%s key=%s", identity.principal, row["id"])
        return {"key": credential, **_public(row)}

    @staticmethod
    def _permissions(identity: Identity) -> frozenset[str]:
        from pheasant.security.authorization import permissions

        return permissions(identity)

    def list_personal_keys(self, identity: Identity | None) -> list[dict]:
        if identity is None or not identity.is_person:
            raise PersonIdentityRequired()
        from pheasant.security.authorization import require_permission

        require_permission("keys.self")
        rows = self._personal_keys(identity)
        return [_public(row) for row in rows]

    def revoke_personal_key(self, identity: Identity | None, key_id: str) -> bool:
        if identity is None or not identity.is_person:
            raise PersonIdentityRequired()
        from pheasant.security.authorization import require_permission

        require_permission("keys.self")
        owned = {row["id"] for row in self._personal_keys(identity)}
        revoked = key_id in owned and auth_tokens.revoke(self.state, key_id)
        self.forget()
        if revoked:
            logger.info("personal key revoked: principal=%s key=%s", identity.principal, key_id)
        return revoked

    def _personal_keys(self, identity: Identity) -> list[dict]:
        if identity.subject:
            rows = self.state.rows(
                "SELECT * FROM auth_tokens WHERE subject=? AND kind=? ORDER BY created_at DESC",
                (identity.subject, "personal"),
            )
            import json

            return [
                dict(row)
                for row in rows
                if json.loads(row["data_json"] or "{}").get("tenant_id", self.settings.tenant_id)
                == identity.tenant_id
            ]
        return auth_tokens.list_for(self.state, identity.principal, kind="personal")

    def end_session(self, identity: Identity | None) -> None:
        if (
            identity is not None
            and identity.method in (ENTRA_SSO, LOCAL_SESSION)
            and identity.token_id
        ):
            auth_tokens.revoke(self.state, identity.token_id)
            self.forget()

    def begin_consent(self, identity: Identity, request: dict[str, Any]) -> str:
        credential, _ = auth_tokens.issue(
            self.state,
            kind="consent",
            lifetime=LOGIN_TTL,
            principal=identity.principal,
            display_name=identity.display_name,
            subject=identity.subject,
            roles=identity.roles,
            client_id=str(request.get("client_id") or ""),
            data={
                **request,
                "tenant_id": identity.tenant_id,
                "permissions": sorted(self._permissions(identity)),
            },
        )
        return credential

    def consent_request(self, credential: str) -> dict[str, Any] | None:
        return auth_tokens.lookup(self.state, credential, kinds=("consent",))

    def decide_consent(self, credential: str, *, allow: bool) -> tuple[dict[str, Any], str | None]:
        record = auth_tokens.consume(self.state, credential, kind="consent")
        if record is None:
            raise SignInFailed("the approval expired or was already used; connect again")
        request = dict(record["data"])
        if not allow:
            logger.info(
                "MCP client denied: principal=%s client=%s",
                record["principal"],
                record["client_id"],
            )
            return request, None
        code, _ = auth_tokens.issue(
            self.state,
            kind="oauth_code",
            lifetime=CODE_TTL,
            principal=record["principal"],
            display_name=record.get("display_name"),
            subject=record.get("subject"),
            roles=record.get("roles") or (),
            client_id=record["client_id"],
            data={**request, "family": secrets.token_hex(8)},
        )
        logger.info(
            "MCP client approved: principal=%s client=%s", record["principal"], record["client_id"]
        )
        return request, code

    def load_code(self, code: str, client_id: str) -> dict[str, Any] | None:
        record = auth_tokens.lookup(self.state, code, kinds=("oauth_code",))
        return record if record and record.get("client_id") == client_id else None

    def exchange_code(self, code: str, client_id: str) -> dict[str, Any]:
        record = auth_tokens.consume(self.state, code, kind="oauth_code")
        if record is None or record.get("client_id") != client_id:
            raise SignInFailed("the authorization code is invalid or was already used")
        return self._token_pair(record)

    def load_refresh(self, token: str, client_id: str) -> dict[str, Any] | None:
        record = auth_tokens.lookup(self.state, token, kinds=("oauth_refresh",))
        return record if record and record.get("client_id") == client_id else None

    def exchange_refresh(self, token: str, client_id: str, scopes: list[str]) -> dict[str, Any]:
        record = auth_tokens.consume(self.state, token, kind="oauth_refresh")
        if record is None or record.get("client_id") != client_id:
            raise SignInFailed("the refresh token is invalid or was already used")
        if scopes and not set(scopes) <= set(record["data"].get("scopes") or []):
            raise SignInFailed("a refresh cannot increase the approved scopes")
        record["data"] = {
            **record["data"],
            "scopes": list(scopes or record["data"].get("scopes") or []),
        }
        return self._token_pair(record)

    def load_access(self, token: str) -> dict[str, Any] | None:
        return auth_tokens.lookup(self.state, token, kinds=("oauth_access",))

    def revoke_oauth(self, token: str) -> None:
        record = auth_tokens.lookup(self.state, token, kinds=("oauth_access", "oauth_refresh"))
        if record is not None:
            auth_tokens.revoke_family(self.state, str(record["data"].get("family") or ""))
            self.forget()

    def extension_client(self, client_id: str) -> dict[str, Any] | None:
        return extension_clients.client_metadata(self.settings, client_id)

    def _token_pair(self, record: dict[str, Any]) -> dict[str, Any]:
        data = record["data"]
        extension = extension_clients.is_extension_client(self.settings, record["client_id"])
        identity = self._current_grant(
            Identity(
                principal=record["principal"],
                method=EXTENSION_OAUTH if extension else MCP_OAUTH,
                client_id=record["client_id"],
                subject=str(record.get("subject") or ""),
                roles=tuple(record.get("roles") or ()),
                tenant_id=str(data.get("tenant_id") or self.settings.tenant_id),
                permissions=tuple(data["permissions"]) if "permissions" in data else None,
            )
        )
        if identity is None:
            raise SignInFailed("this account has not been granted access to this region")
        carried = {
            "family": data.get("family") or secrets.token_hex(8),
            "scopes": list(data.get("scopes") or []),
            "resource": data.get("resource"),
            "tenant_id": identity.tenant_id,
            "permissions": sorted(self._permissions(identity)),
        }
        if extension:
            carried["method"] = EXTENSION_OAUTH
        common = {
            "principal": record["principal"],
            "display_name": record.get("display_name"),
            "subject": record.get("subject"),
            "roles": identity.roles,
            "client_id": record["client_id"],
            "data": carried,
        }
        access_minutes = max(5, int(self.settings.oauth_access_minutes))
        access, _ = auth_tokens.issue(
            self.state, kind="oauth_access", lifetime=timedelta(minutes=access_minutes), **common
        )
        refresh, _ = auth_tokens.issue(
            self.state,
            kind="oauth_refresh",
            lifetime=timedelta(days=max(1, int(self.settings.oauth_refresh_days))),
            **common,
        )
        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": access_minutes * 60,
            "scopes": carried["scopes"],
        }


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row.get("name"),
        "created_at": row.get("created_at"),
        "expires_at": row.get("expires_at"),
        "revoked_at": row.get("revoked_at"),
        "last_used_at": row.get("last_used_at"),
    }
