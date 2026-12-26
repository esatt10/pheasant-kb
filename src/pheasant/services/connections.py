from __future__ import annotations

import hashlib
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.connections import google, oauth, providers, resolve, vault
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import allowed
from pheasant.security.identity import Identity, bind_identity, current_identity, reset_identity
from pheasant.services import ServiceContext, audit, workspaces
from pheasant.services.errors import (
    ConnectionForbidden,
    ConnectionInUse,
    ConnectionNotFound,
    ConnectionRejected,
    ConnectionsUnavailable,
    InvalidRequest,
    SignInExpired,
)

logger = logging.getLogger(__name__)

NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
CALLBACK_PATH = "/connections/oauth/callback"
DEFAULT_RETURN = "/sources"
NO_LONGER_ALLOWED = (
    "the person who started this sign-in may no longer connect accounts here, so nothing was saved"
)


@dataclass(frozen=True)
class ConnectRequest:
    provider: str
    fields: dict[str, str] = field(default_factory=dict)
    name: str | None = None
    method: str | None = None
    verify: bool = True
    actor: str | None = None
    transport: str = "http"


@dataclass(frozen=True)
class SignInRequest:
    provider: str = "google_drive"
    name: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    return_to: str | None = None
    public_url: str = ""
    actor: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime | None = None) -> str:
    return (moment or _now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def _settings(context: ServiceContext) -> Any:
    return context.config.security.connections


def _ready(context: ServiceContext, *, create: bool = True) -> vault.VaultKey:
    if not getattr(_settings(context), "enabled", True):
        raise ConnectionsUnavailable("connections are turned off (security.connections.enabled)")
    if resolve.installed_state() is not context.state:
        resolve.install(context.config, context.state)
    try:
        return resolve.key(create=create)
    except vault.VaultUnavailable as exc:
        raise ConnectionsUnavailable(str(exc)) from exc


def _require_admin() -> None:
    if not allowed("security.manage"):
        raise ConnectionForbidden()


def vault_status(context: ServiceContext) -> dict[str, Any]:
    try:
        key = _ready(context, create=False)
    except ConnectionsUnavailable as exc:
        settings = _settings(context)
        writable = context.indexing is None or bool(getattr(context.indexing, "local", True))
        if writable and getattr(settings, "enabled", True) and settings.generate_key_file:
            return {"available": True, "key_source": "generated on first use", "reason": None}
        return {"available": False, "key_source": None, "reason": str(exc)}
    return {"available": True, "key_source": key.source, "key_id": key.key_id, "reason": None}


def _used_by(context: ServiceContext, name: str) -> list[str]:
    return sorted(
        source.name
        for source in context.config.sources
        if resolve.source_connection(source) == name
    )


def _public(context: ServiceContext, row: vault.Connection) -> dict[str, Any]:
    import os

    payload = row.public()
    bound = providers.bound_env(row.provider, row.details)
    entry = providers.BY_ID.get(row.provider)
    payload["label"] = entry.label if entry else row.provider
    payload["kind"] = entry.kind if entry else None
    payload["stands_in_for"] = bound
    payload["overridden_by_environment"] = bool(bound and os.environ.get(bound, "").strip())
    payload["used_by"] = _used_by(context, row.name)
    return payload


def list_connections(context: ServiceContext) -> dict[str, Any]:
    status = vault_status(context)
    rows: list[vault.Connection] = []
    try:
        rows = [row for row in vault.all_rows(context.state) if row.status == "connected"]
    except Exception as exc:  # pragma: no cover - a store without the table is pre-migration
        logger.debug("connections table unreadable: %s", exc)
    return {
        "connections": [_public(context, row) for row in rows],
        "providers": [_catalog_entry(entry) for entry in providers.PROVIDERS],
        "vault": status,
    }


def _client(spec: oauth.OAuthSpec) -> tuple[str | None, str | None]:
    return resolve.secret(spec.client_id_env), resolve.secret(spec.client_secret_env)


def _catalog_entry(entry: providers.Provider) -> dict[str, Any]:
    payload = entry.public()
    for method, shown in zip(entry.methods, payload["methods"], strict=True):
        if method.oauth is not None:
            client_id, client_secret = _client(method.oauth)
            shown["oauth"]["client_configured"] = bool(
                client_id and (client_secret or not method.oauth.secret_required)
            )
            shown["oauth"]["callback_path"] = CALLBACK_PATH
    return payload


def _name(request_name: str | None, provider: providers.Provider, fields: dict[str, str]) -> str:
    name = (request_name or "").strip()
    if not name:
        name = fields.get("variable", "").strip() if provider.id == "environment" else provider.id
    if not NAME_PATTERN.match(name):
        raise InvalidRequest(
            f"connection name {name!r} must be letters, digits, '.', '_' or '-' (at most 64)"
        )
    return name


def _hint(value: str) -> str:
    value = value.strip()
    return f"…{value[-4:]}" if len(value) > 8 else "…"


def _fields(method: providers.Method, supplied: dict[str, str]) -> dict[str, str]:
    known = {item.name for item in method.fields}
    unknown = sorted(set(supplied) - known)
    if unknown:
        raise InvalidRequest(
            f"unknown field(s) {', '.join(unknown)}; {method.label} takes "
            + ", ".join(sorted(known))
        )
    cleaned = {name: str(value).strip() for name, value in supplied.items() if str(value).strip()}
    missing = [item.label for item in method.fields if item.required and item.name not in cleaned]
    if missing:
        raise InvalidRequest(f"{method.label} needs {', '.join(missing)}")
    return cleaned


def connect(context: ServiceContext, request: ConnectRequest) -> dict[str, Any]:
    _require_admin()
    try:
        provider = providers.provider(request.provider)
        method = provider.method(
            request.method or next((m.id for m in provider.methods if not m.browser), None)
        )
    except KeyError as exc:
        raise InvalidRequest(str(exc.args[0])) from exc
    if method.browser:
        raise InvalidRequest(
            f"{provider.label} sign-in happens in a browser: call start_service_sign_in "
            "(POST /connections/oauth/start) and open the address it returns"
        )
    supplied = _fields(method, dict(request.fields or {}))
    key = _ready(context)
    name = _name(request.name, provider, supplied)
    details: dict[str, Any] = {
        "method_label": method.label,
        "added_via": request.transport,
        **{
            item.name: supplied[item.name]
            for item in method.fields
            if not item.secret and item.name in supplied
        },
    }
    if method.id == "service_account":
        try:
            account = google.parse_service_account(supplied["service_account_json"])
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc
        details["account"] = account["client_email"]
    main = providers.secret_value(provider.id, supplied)
    if main:
        details["hint"] = _hint(main)
    check = None
    if request.verify and provider.check is not None:
        result = provider.check(supplied)
        if result.rejected:
            raise ConnectionRejected(f"{result.detail}; nothing was stored")
        check = result.public(_stamp())
        if result.account:
            details["account"] = result.account
    row = vault.put(
        context.state,
        key=key,
        name=name,
        provider=provider.id,
        method=method.id,
        secret=supplied,
        details=details,
        now=_stamp(),
        created_by=request.actor,
        check=check,
        envelope_version=resolve.envelope_version(),
    )
    resolve.invalidate()
    audit.record(
        context.state, "connection.saved", "connection", name, details={"provider": provider.id}
    )
    logger.info("connection %s (%s) saved by %s", name, provider.id, request.actor or "-")
    return {"status": "connected", "connection": _public(context, row)}


def _row(context: ServiceContext, name: str) -> vault.Connection:
    row = vault.get(context.state, name)
    if row is None or row.status != "connected":
        raise ConnectionNotFound(name)
    return row


def check(context: ServiceContext, name: str) -> dict[str, Any]:
    _require_admin()

    key = _ready(context, create=False)
    row = _row(context, name)
    entry = providers.BY_ID.get(row.provider)
    if entry is None or entry.check is None:
        result = providers.CheckResult(
            False, f"{entry.label if entry else row.provider} has no check; it is used as stored"
        )
    else:
        try:
            secret = vault.unseal(key, row)
        except vault.VaultUnavailable as exc:
            raise ConnectionsUnavailable(str(exc)) from exc
        result = entry.check(secret)
    stamp = result.public(_stamp())
    details = None
    if result.account and result.account != row.details.get("account"):
        details = {**row.details, "account": result.account}
    vault.record_check(context.state, name, stamp, details)
    resolve.invalidate()
    return {"connection": _public(context, _row(context, name)), "check": stamp}


def remove(context: ServiceContext, name: str, *, force: bool = False) -> dict[str, Any]:
    _require_admin()
    _require_admin()
    _row(context, name)
    used = _used_by(context, name)
    if used and not force:
        raise ConnectionInUse(name, used)
    vault.delete(context.state, name)
    resolve.invalidate()
    google.forget_cached_tokens()
    audit.record(context.state, "connection.removed", "connection", name)
    logger.info("connection %s removed", name)
    return {"status": "removed", "name": name, "sources_without_it": used}


def _safe_return(value: str | None) -> str:
    value = (value or "").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return DEFAULT_RETURN
    return value


def start_sign_in(context: ServiceContext, request: SignInRequest) -> dict[str, Any]:
    _require_admin()
    try:
        provider = providers.provider(request.provider)
    except KeyError as exc:
        raise InvalidRequest(str(exc.args[0])) from exc
    method = provider.sign_in()
    if method is None or method.oauth is None:
        raise InvalidRequest(f"{provider.label} has no sign-in; connect it with a token or key")
    spec = method.oauth
    settings = _settings(context)
    configured_id, configured_secret = _client(spec)
    given_id = (request.client_id or "").strip()
    client_id = given_id or configured_id
    client_secret = (request.client_secret or "").strip() or (
        None if given_id else configured_secret
    )
    public_url = (settings.public_url or request.public_url or "").rstrip("/")
    if not client_id or (spec.secret_required and not client_secret):
        callback = f"{public_url}{CALLBACK_PATH}" if public_url else CALLBACK_PATH
        needs = "client ID and secret" if spec.secret_required else "client ID"
        names = spec.client_id_env
        if spec.secret_required:
            names += f" and {spec.client_secret_env}"
        raise InvalidRequest(
            f"{method.label} needs an OAuth client registered with {spec.service} "
            f"({spec.register_url}) whose callback is {callback}: pass its {needs}, or set "
            f"{names} on the api and the indexer. Or connect with a token instead"
        )
    if not public_url:
        raise InvalidRequest(
            "this region does not know its own address; set security.connections.public_url"
        )
    key = _ready(context)
    name = _name(request.name, provider, {})
    state = secrets.token_urlsafe(32)
    digest = hashlib.sha256(state.encode("ascii")).hexdigest()
    verifier, challenge = oauth.pkce_pair()
    tenant = settings.microsoft_tenant if spec.microsoft else None
    redirect_uri = public_url + CALLBACK_PATH
    expires = _now() + timedelta(seconds=int(settings.oauth_timeout_seconds))
    vault.delete_expired_pending(
        context.state, _stamp(_now() - timedelta(seconds=int(settings.oauth_timeout_seconds)))
    )
    vault.put(
        context.state,
        key=key,
        name=vault.PENDING_PREFIX + digest[:24],
        provider=provider.id,
        method="oauth",
        status="pending",
        secret={
            "client_id": client_id,
            "client_secret": client_secret or "",
            "tenant": tenant or "",
            "verifier": verifier,
        },
        details={
            "target_name": name,
            "redirect_uri": redirect_uri,
            "return_to": _safe_return(request.return_to),
            "expires_at": _stamp(expires),
            "initiator": _initiator(),
        },
        oauth_state=digest,
        now=_stamp(),
        created_by=request.actor,
        envelope_version=resolve.envelope_version(),
    )
    url = oauth.authorize_url(
        spec,
        client_id=client_id,
        redirect_uri=redirect_uri,
        state=state,
        challenge=challenge,
        tenant=tenant,
    )
    return {
        "status": "pending",
        "name": name,
        "authorize_url": url,
        "redirect_uri": redirect_uri,
        "expires_at": _stamp(expires),
    }


def _initiator() -> dict[str, Any] | None:
    identity = current_identity()
    if identity is None:
        return None
    return {
        "principal": identity.principal,
        "method": identity.method,
        "subject": identity.subject,
        "tenant_id": identity.tenant_id,
        "roles": list(identity.roles),
        "permissions": None if identity.permissions is None else sorted(identity.permissions),
    }


def _may_still_finish(
    context: ServiceContext,
    pending: vault.Connection,
    refresh: Callable[[Identity], Identity | None] | None,
) -> bool:
    if not workspaces.is_active(context, pending.workspace_id):
        return False
    held = pending.details.get("initiator")
    if not isinstance(held, dict):
        return current_identity() is None
    permissions = held.get("permissions")
    identity: Identity | None = Identity(
        principal=str(held.get("principal") or ""),
        method=str(held.get("method") or ""),
        subject=str(held.get("subject") or ""),
        tenant_id=str(held.get("tenant_id") or ""),
        roles=tuple(held.get("roles") or ()),
        permissions=None if permissions is None else tuple(permissions),
    )
    if refresh is not None:
        identity = refresh(identity)
    if identity is None:
        return False
    token = bind_identity(identity)
    try:
        caller = workspaces.caller_workspace(context)
        return allowed("security.manage") and caller in (
            workspace_scope.ALL,
            pending.workspace_id,
        )
    finally:
        reset_identity(token)


def finish_sign_in(
    context: ServiceContext,
    *,
    state: str,
    code: str | None,
    error: str | None,
    refresh: Callable[[Identity], Identity | None] | None = None,
) -> dict[str, Any]:
    key = _ready(context, create=False)
    digest = hashlib.sha256((state or "").encode("ascii", "replace")).hexdigest()
    pending = vault.claim_pending(context.state, digest) if state else None
    if pending is not None and workspace_scope.REGION.enforced:
        with (
            workspace_scope.bind(pending.workspace_id),
            resolve.acting_for(pending.workspace_id),
        ):
            return _finish(context, key, pending, code=code, error=error, refresh=refresh)
    return _finish(context, key, pending, code=code, error=error, refresh=refresh)


def _finish(
    context: ServiceContext,
    key: vault.VaultKey,
    pending: vault.Connection | None,
    *,
    code: str | None,
    error: str | None,
    refresh: Callable[[Identity], Identity | None] | None,
) -> dict[str, Any]:
    if pending is None or pending.status != "pending":
        raise SignInExpired(
            "this sign-in is not one the region is waiting for (it finished, expired or was "
            "started elsewhere); start it again from the Sources page"
        )
    details = pending.details
    return_to = _safe_return(details.get("return_to"))
    provider = providers.provider(pending.provider)
    method = provider.sign_in()
    assert method is not None and method.oauth is not None
    name = str(details.get("target_name") or provider.id)
    if str(details.get("expires_at") or "") < _stamp():
        raise SignInExpired("the sign-in took too long; start it again from the Sources page")
    if error or not code:
        return {"ok": False, "name": name, "return_to": return_to, "detail": error or "no code"}
    if not _may_still_finish(context, pending, refresh):
        return {"ok": False, "name": name, "return_to": return_to, "detail": NO_LONGER_ALLOWED}
    try:
        started = vault.unseal(key, pending)
        secret = oauth.exchange_code(
            method.oauth,
            code=code,
            client=started,
            redirect_uri=str(details["redirect_uri"]),
            verifier=started["verifier"],
        )
    except (oauth.OAuthError, vault.VaultUnavailable) as exc:
        return {"ok": False, "name": name, "return_to": return_to, "detail": str(exc)}
    try:
        oauth.access_token_for(method.oauth, secret, persist=secret.update)
    except oauth.OAuthError as exc:
        return {"ok": False, "name": name, "return_to": return_to, "detail": str(exc)}
    result = provider.check(secret) if provider.check else None
    if result is not None and result.rejected:
        return {"ok": False, "name": name, "return_to": return_to, "detail": result.detail}
    shown: dict[str, Any] = {
        "method_label": f"Signed in with {method.oauth.service}",
        "hint": "…",
        "added_via": "sign-in",
    }
    if result and result.account:
        shown["account"] = result.account
    if not _may_still_finish(context, pending, refresh):
        return {"ok": False, "name": name, "return_to": return_to, "detail": NO_LONGER_ALLOWED}
    vault.put(
        context.state,
        key=key,
        name=name,
        provider=provider.id,
        method="oauth",
        secret=secret,
        details=shown,
        now=_stamp(),
        created_by=pending.created_by,
        check=result.public(_stamp()) if result else None,
        envelope_version=resolve.envelope_version(),
    )
    resolve.invalidate()
    audit.record(
        context.state,
        "connection.signed_in",
        "connection",
        name,
        details={"provider": provider.id},
        actor=pending.created_by,
    )
    logger.info("connection %s (%s) signed in", name, provider.id)
    return {"ok": True, "name": name, "return_to": return_to, "detail": "connected"}
