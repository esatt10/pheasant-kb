from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from pheasant.services import connections
from pheasant.services.errors import SignInExpired


class ConnectRequest(BaseModel):
    provider: str
    fields: dict[str, str] = Field(default_factory=dict)
    name: str | None = None
    method: str | None = None
    verify: bool = True


class SignInStartRequest(BaseModel):
    provider: str = "google_drive"
    name: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    return_to: str | None = None


def public_url(request: Request, config: Any) -> str:
    configured = getattr(getattr(config.security, "entra", None), "public_url", None)
    if configured:
        return str(configured).rstrip("/")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    return f"{proto}://{host}".rstrip("/") if host else str(request.base_url).rstrip("/")


def _actor(request: Request) -> str | None:
    identity = getattr(request.state, "identity", None)
    return getattr(identity, "principal", None) or "http"


def register_connection_routes(
    app: FastAPI, *, services: Any, config: Any, refresh_identity: Any = None
) -> None:
    @app.get(
        "/connections",
        description=(
            "Connected accounts (never a secret), what can be connected, and whether\n"
            "this process can hold them (``vault``)."
        ),
    )
    def list_connections() -> dict:
        return connections.list_connections(services)

    @app.post(
        "/connections",
        description=(
            "Check a token or key with its service and store it as a connection.\n"
            "\n"
            "A secret the service rejects is refused (``CONNECTION_REJECTED``) and\n"
            "not stored."
        ),
    )
    def connect(req: ConnectRequest, request: Request) -> dict:
        return connections.connect(
            services,
            connections.ConnectRequest(
                provider=req.provider,
                fields=dict(req.fields),
                name=req.name,
                method=req.method,
                verify=req.verify,
                actor=_actor(request),
            ),
        )

    @app.post(
        "/connections/oauth/start",
        description="Begin a browser sign-in (Google Drive): open ``authorize_url``.",
    )
    def start_sign_in(req: SignInStartRequest, request: Request) -> dict:
        return connections.start_sign_in(
            services,
            connections.SignInRequest(
                provider=req.provider,
                name=req.name,
                client_id=req.client_id,
                client_secret=req.client_secret,
                return_to=req.return_to,
                public_url=public_url(request, config),
                actor=_actor(request),
            ),
        )

    @app.get("/connections/oauth/callback", include_in_schema=False)
    def finish_sign_in(
        state: str = "", code: str | None = None, error: str | None = None
    ) -> RedirectResponse:
        try:
            result = connections.finish_sign_in(
                services, state=state, code=code, error=error, refresh=refresh_identity
            )
        except SignInExpired as exc:
            query = urlencode({"connection_error": str(exc)})
            return RedirectResponse(f"{connections.DEFAULT_RETURN}?{query}", status_code=303)
        if result["ok"]:
            query = urlencode({"connected": result["name"]})
        else:
            query = urlencode({"connection_error": result["detail"], "connection": result["name"]})
        return RedirectResponse(f"{result['return_to']}?{query}", status_code=303)

    @app.post(
        "/connections/{name}/test",
        description="Ask the service again whether it accepts this connection.",
    )
    def test_connection(name: str) -> dict:
        return connections.check(services, name)

    @app.delete(
        "/connections/{name}",
        description="Remove a connection; refused while a source reads with it unless ``force``.",
    )
    def remove_connection(name: str, force: bool = False) -> dict:
        return connections.remove(services, name, force=force)
