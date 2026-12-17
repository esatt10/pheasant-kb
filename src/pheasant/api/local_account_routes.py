"""Loopback-only browser endpoints for the opt-in local account."""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from pheasant.services import local_account

COOKIE = "pheasant_local_session"
_attempts: deque[float] = deque()
_lock = threading.Lock()


def local_request(request: Request, *, origin: bool = False) -> bool:
    """Trust the socket peer, never forwarded headers; reject DNS rebinding."""
    try:
        if any(
            key in request.headers
            for key in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto")
        ):
            return False
        peer = ipaddress.ip_address(request.client.host if request.client else "")
        host = urlsplit(f"http://{request.headers.get('host', '')}").hostname
        gateway = os.environ.get("PHEASANT_LOCAL_DOCKER_GATEWAY", "").strip()
        trusted_gateway = ipaddress.ip_address(gateway) if gateway else None
        if trusted_gateway is not None and not trusted_gateway.is_private:
            return False
        if not (peer.is_loopback or peer == trusted_gateway):
            return False
        configured = os.environ.get(
            "PHEASANT_LOCAL_ORIGINS", "http://127.0.0.1:8765,http://localhost:8765"
        )
        allowed = set()
        for candidate in configured.split(","):
            parsed = urlsplit(candidate.strip())
            if (
                parsed.scheme not in ("http", "https")
                or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                or parsed.username
                or parsed.password
                or parsed.path not in ("", "/")
                or parsed.query
                or parsed.fragment
            ):
                return False
            allowed.add(f"{parsed.scheme}://{parsed.netloc}")
        expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
        if host not in {"localhost", "127.0.0.1", "::1"} or expected not in allowed:
            return False
        if origin:
            supplied = request.headers.get("origin", "")
            return supplied == expected
        return True
    except ValueError:
        return False


def _check(request: Request, *, origin: bool = False) -> None:
    if not local_account.enabled() or not local_request(request, origin=origin):
        raise HTTPException(status_code=404, detail="unavailable")


def _limit() -> None:
    now = time.monotonic()
    with _lock:
        while _attempts and _attempts[0] < now - 60:
            _attempts.popleft()
        if len(_attempts) >= 10:
            raise HTTPException(status_code=429, detail="try again later")
        _attempts.append(now)


class Password(BaseModel):
    password: str


class Enrollment(Password):
    bootstrap: str


def router(service):
    routes = APIRouter(tags=["identity"])

    @routes.get("/auth/local/config")
    def config(request: Request):
        if not local_account.enabled() or not local_request(request):
            return {"enabled": False, "enrolled": False}
        return {"enabled": True, "enrolled": local_account.enrolled(service.state)}

    def session(request: Request, password: str):
        try:
            credential = local_account.login(service.state, password)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail="sign-in failed") from exc
        response = JSONResponse({"signed_in": True})
        response.set_cookie(
            COOKIE,
            credential,
            httponly=True,
            samesite="strict",
            max_age=28800,
            secure=request.url.scheme == "https",
        )
        return response

    @routes.post("/auth/local/enroll")
    def enroll(request: Request, body: Enrollment):
        _check(request, origin=True)
        _limit()
        try:
            local_account.enroll(service.state, body.bootstrap, body.password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="enrollment failed") from exc
        return session(request, body.password)

    @routes.post("/auth/local/login")
    def login(request: Request, body: Password):
        _check(request, origin=True)
        _limit()
        return session(request, body.password)

    return routes
