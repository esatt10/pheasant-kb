from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REFRESH_MARGIN_SECONDS = 120


class OAuthError(RuntimeError):
    def __init__(self, message: str, *, rejected: bool = False) -> None:
        super().__init__(message)
        self.rejected = rejected


@dataclass(frozen=True)
class OAuthSpec:
    service: str
    authorize_url: str
    token_url: str
    scopes: tuple[str, ...]
    client_id_env: str
    client_secret_env: str
    register_url: str
    secret_required: bool = True
    extra: dict[str, str] = field(default_factory=dict)
    git_bearer: bool = False
    microsoft: bool = False
    single_use_refresh: bool = False

    def endpoint(self, url: str, tenant: str | None) -> str:
        return url.replace("{tenant}", tenant or "common")

    def public(self) -> dict[str, Any]:
        return {
            "service": self.service,
            "client_id_env": self.client_id_env,
            "client_secret_env": self.client_secret_env,
            "register_url": self.register_url,
            "secret_required": self.secret_required,
            "scopes": list(self.scopes),
        }


GITHUB = OAuthSpec(
    service="GitHub",
    authorize_url="https://github.com/login/oauth/authorize",
    token_url="https://github.com/login/oauth/access_token",
    scopes=("repo", "read:user"),
    client_id_env="GITHUB_OAUTH_CLIENT_ID",
    client_secret_env="GITHUB_OAUTH_CLIENT_SECRET",
    register_url="https://github.com/settings/applications/new",
    extra={"allow_signup": "false"},
    single_use_refresh=True,
)
MICROSOFT_DEVOPS = OAuthSpec(
    service="Microsoft",
    authorize_url="https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
    token_url="https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
    scopes=("499b84ac-1321-427f-aa17-267ca6a55798/user_impersonation", "offline_access"),
    client_id_env="MICROSOFT_OAUTH_CLIENT_ID",
    client_secret_env="MICROSOFT_OAUTH_CLIENT_SECRET",
    register_url="https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
    secret_required=False,
    extra={"prompt": "select_account"},
    git_bearer=True,
    microsoft=True,
)
MICROSOFT_365 = OAuthSpec(
    service="Microsoft 365",
    authorize_url="https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
    token_url="https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
    scopes=(
        "https://graph.microsoft.com/Files.Read.All",
        "https://graph.microsoft.com/Sites.Read.All",
        "https://graph.microsoft.com/User.Read",
        "offline_access",
    ),
    client_id_env="MICROSOFT_OAUTH_CLIENT_ID",
    client_secret_env="MICROSOFT_OAUTH_CLIENT_SECRET",
    register_url="https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
    secret_required=False,
    extra={"prompt": "select_account"},
    microsoft=True,
)
GITLAB = OAuthSpec(
    service="GitLab",
    authorize_url="https://gitlab.com/oauth/authorize",
    token_url="https://gitlab.com/oauth/token",
    scopes=("read_repository", "read_user"),
    client_id_env="GITLAB_OAUTH_CLIENT_ID",
    client_secret_env="GITLAB_OAUTH_CLIENT_SECRET",
    register_url="https://gitlab.com/-/user_settings/applications",
    single_use_refresh=True,
)
GOOGLE_DRIVE = OAuthSpec(
    service="Google",
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    token_url="https://oauth2.googleapis.com/token",
    scopes=("https://www.googleapis.com/auth/drive.readonly",),
    client_id_env="GOOGLE_OAUTH_CLIENT_ID",
    client_secret_env="GOOGLE_OAUTH_CLIENT_SECRET",
    register_url="https://console.cloud.google.com/apis/credentials",
    extra={"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"},
)

YOUTUBE = replace(
    GOOGLE_DRIVE,
    service="YouTube",
    scopes=("https://www.googleapis.com/auth/youtube.force-ssl",),
)


def _post(url: str, form: dict[str, str]) -> dict[str, Any]:
    request = Request(
        url,
        data=urlencode(form).encode("ascii"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            body = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        except (ValueError, OSError):
            body = {}
        reason = body.get("error_description") or body.get("error") or exc.reason
        raise OAuthError(
            f"the service refused the request ({exc.code}: {reason})",
            rejected=exc.code in (400, 401),
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise OAuthError(f"could not reach the service ({getattr(exc, 'reason', exc)})") from exc
    if isinstance(body, dict) and body.get("error"):
        reason = body.get("error_description") or body["error"]
        raise OAuthError(f"the service refused the request ({reason})", rejected=True)
    return body


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorize_url(
    spec: OAuthSpec,
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    challenge: str,
    tenant: str | None = None,
) -> str:
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(spec.scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **spec.extra,
    }
    return f"{spec.endpoint(spec.authorize_url, tenant)}?{urlencode(query)}"


def _client_form(secret: dict[str, Any]) -> dict[str, str]:
    form = {"client_id": str(secret.get("client_id") or "")}
    if secret.get("client_secret"):
        form["client_secret"] = str(secret["client_secret"])
    return form


def exchange_code(
    spec: OAuthSpec,
    *,
    code: str,
    client: dict[str, Any],
    redirect_uri: str,
    verifier: str,
) -> dict[str, Any]:
    body = _post(
        spec.endpoint(spec.token_url, client.get("tenant")),
        {
            **_client_form(client),
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        },
    )
    if not body.get("access_token") and not body.get("refresh_token"):
        raise OAuthError(f"{spec.service} answered without a token")
    return _with_tokens(client, body)


def _with_tokens(client: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    secret = {
        key: client[key] for key in ("client_id", "client_secret", "tenant") if client.get(key)
    }
    if body.get("access_token"):
        secret["access_token"] = str(body["access_token"])
    refresh = body.get("refresh_token") or client.get("refresh_token")
    if refresh:
        secret["refresh_token"] = str(refresh)
    if body.get("expires_in"):
        secret["expires_at"] = int(time.time() + float(body["expires_in"]))
    return secret


_cache: dict[str, tuple[str, float, dict[str, Any]]] = {}
_lock = threading.Lock()


def access_token_for(
    spec: OAuthSpec,
    secret: dict[str, Any],
    *,
    persist: Callable[[dict[str, Any]], None] | None = None,
) -> str:
    access = str(secret.get("access_token") or "")
    expires = float(secret.get("expires_at") or 0)
    refresh = str(secret.get("refresh_token") or "")
    if access and (not expires or expires - REFRESH_MARGIN_SECONDS > time.time()):
        return access
    if not refresh:
        if access:
            return access
        raise OAuthError(f"this {spec.service} sign-in holds no token; sign in again")
    key = hashlib.sha256(refresh.encode("utf-8")).hexdigest()
    with _lock:
        cached = _cache.get(key)
    if cached and cached[1] - REFRESH_MARGIN_SECONDS > time.time():
        if persist is not None and cached[2].get("refresh_token") != refresh:
            _keep(persist, cached[2])
        return cached[0]
    form = {**_client_form(secret), "refresh_token": refresh, "grant_type": "refresh_token"}
    if spec.microsoft:
        form["scope"] = " ".join(spec.scopes)
    body = _post(spec.endpoint(spec.token_url, secret.get("tenant")), form)
    renewed = _with_tokens(secret, body)
    token = str(renewed.get("access_token") or "")
    if not token:
        raise OAuthError(f"{spec.service} answered without an access token")
    with _lock:
        _cache[key] = (token, float(renewed.get("expires_at") or time.time() + 3600), renewed)
    if persist is not None:
        _keep(persist, renewed)
    return token


def is_current(secret: dict[str, Any]) -> bool:
    access = str(secret.get("access_token") or "")
    expires = float(secret.get("expires_at") or 0)
    return bool(access) and (not expires or expires - REFRESH_MARGIN_SECONDS > time.time())


def redeem(spec: OAuthSpec, secret: dict[str, Any]) -> dict[str, Any]:
    form = {
        **_client_form(secret),
        "refresh_token": str(secret.get("refresh_token") or ""),
        "grant_type": "refresh_token",
    }
    if spec.microsoft:
        form["scope"] = " ".join(spec.scopes)
    renewed = _with_tokens(secret, _post(spec.endpoint(spec.token_url, secret.get("tenant")), form))
    if not renewed.get("access_token"):
        raise OAuthError(f"{spec.service} answered without an access token")
    return renewed


def _keep(persist: Callable[[dict[str, Any]], None], renewed: dict[str, Any]) -> None:
    try:
        persist(renewed)
    except Exception:
        pass


_scoped: dict[tuple[str, str], tuple[str, float]] = {}


def token_for_scopes(spec: OAuthSpec, secret: dict[str, Any], scopes: tuple[str, ...]) -> str:
    if not spec.microsoft:
        raise OAuthError(f"{spec.service} issues tokens for one API only")
    refresh = str(secret.get("refresh_token") or "")
    if not refresh:
        raise OAuthError(f"this {spec.service} connection holds no sign-in to redeem")
    key = (hashlib.sha256(refresh.encode("utf-8")).hexdigest(), " ".join(scopes))
    with _lock:
        cached = _scoped.get(key)
    if cached and cached[1] - REFRESH_MARGIN_SECONDS > time.time():
        return cached[0]
    form = {
        **_client_form(secret),
        "refresh_token": refresh,
        "grant_type": "refresh_token",
        "scope": " ".join(scopes),
    }
    body = _post(spec.endpoint(spec.token_url, secret.get("tenant")), form)
    token = str(body.get("access_token") or "")
    if not token:
        raise OAuthError(f"{spec.service} answered without an access token")
    with _lock:
        _scoped[key] = (token, time.time() + float(body.get("expires_in") or 3600))
    return token


def forget_cached_tokens() -> None:
    with _lock:
        _cache.clear()
        _scoped.clear()
