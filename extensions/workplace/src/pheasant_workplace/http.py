from __future__ import annotations

import json
import logging
import threading
import urllib.parse
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from pheasant.security.authorization import background_target
from pheasant_workplace import conversation, service, slack, store, teams

logger = logging.getLogger(__name__)


class SettingsBody(BaseModel):
    public_url: str | None = None
    unbound_channels: str | None = None
    direct_messages: bool | None = None
    save_source: str | None = None


class BindingBody(BaseModel):
    platform: str
    channel_id: str
    label: str = ""
    knowledge_base: str | None = None
    sources: list[str] = Field(default_factory=list)
    save_source: str | None = None


class CodeBody(BaseModel):
    code: str


class DeliveryBody(BaseModel):
    platform: str
    kinds: list[str] | None = None
    quiet_start: str | None = None
    quiet_end: str | None = None
    tz: str | None = None


def _in_background(work: Any) -> None:
    threading.Thread(target=background_target(work), name="workplace-answer", daemon=True).start()


def _identity_service(request: Request) -> Any:
    return getattr(request.app.state, "identity", None)


def register_workplace_routes(app: FastAPI, *, services: Any) -> None:

    @app.post("/workplace/slack/events")
    async def slack_events(request: Request) -> Any:
        body = await request.body()
        if not slack.configured()["signing_secret"]:
            return JSONResponse({"detail": "Slack is not configured on this region"}, 503)
        if not slack.verify(
            body,
            request.headers.get("x-slack-request-timestamp"),
            request.headers.get("x-slack-signature"),
        ):
            return JSONResponse({"detail": "signature did not verify"}, 401)
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return JSONResponse({"detail": "not JSON"}, 400)
        if payload.get("type") == "url_verification":
            return {"challenge": payload.get("challenge")}
        if payload.get("type") != "event_callback":
            return {"ok": True}
        found = slack.incoming(payload.get("event") or {}, str(payload.get("team_id") or ""))
        if found is None:
            return {"ok": True}
        if not store.first_delivery(services, "slack", str(payload.get("event_id") or "")):
            return {"ok": True}
        identity_service = _identity_service(request)
        outlet = slack.Outlet(found["channel"], found["thread"], found["user"])

        def work() -> None:
            name = ""
            if store.link(services, "slack", found["team"], found["user"]) is None:
                name = slack.user_name(found["user"])
            incoming = conversation.Incoming(platform="slack", user_name=name, **found)
            conversation.handle(services, incoming, outlet, identity_service)

        _in_background(work)
        return {"ok": True}

    @app.post("/workplace/slack/actions")
    async def slack_actions(request: Request) -> Any:
        body = await request.body()
        if not slack.configured()["signing_secret"]:
            return JSONResponse({"detail": "Slack is not configured on this region"}, 503)
        if not slack.verify(
            body,
            request.headers.get("x-slack-request-timestamp"),
            request.headers.get("x-slack-signature"),
        ):
            return JSONResponse({"detail": "signature did not verify"}, 401)
        try:
            form = urllib.parse.parse_qs(body.decode("utf-8"))
            payload = json.loads(form["payload"][0])
        except (KeyError, ValueError):
            return JSONResponse({"detail": "not a Slack action"}, 400)
        found = slack.clicked(payload)
        if found is None:
            return {"ok": True}
        action = payload["actions"][0]
        named = f"{found['user']}:{action.get('action_ts')}:{action.get('action_id')}"
        if not store.first_delivery(services, "slack", named):
            return {"ok": True}
        identity_service = _identity_service(request)
        outlet = slack.Outlet(found["channel"], found["thread"], found["user"])

        def work() -> None:
            incoming = conversation.Incoming(platform="slack", **found)
            conversation.handle(services, incoming, outlet, identity_service)

        _in_background(work)
        return {"ok": True}

    @app.post("/workplace/teams/messages")
    async def teams_messages(request: Request) -> Any:
        if not teams.configured()["app_id"]:
            return JSONResponse({"detail": "Teams is not configured on this region"}, 503)
        try:
            activity = json.loads(await request.body() or b"{}")
        except ValueError:
            return JSONResponse({"detail": "not JSON"}, 400)
        try:
            verified = teams.verify(request.headers.get("authorization"), activity)
        except (teams.TeamsError, ImportError) as exc:
            logger.warning("Teams request could not be verified: %s", exc)
            return JSONResponse({"detail": "could not verify the request now"}, 503)
        if not verified:
            return JSONResponse({"detail": "token did not verify"}, 401)
        found = teams.incoming(activity)
        if found is None:
            return JSONResponse({}, 200)
        if not store.first_delivery(services, "teams", found["activity"] or found["thread"]):
            return JSONResponse({}, 200)
        if found["direct"]:
            store.remember_conversation(
                services,
                "teams",
                found["team"],
                found["user"],
                found["service_url"],
                found["conversation"],
            )
        identity_service = _identity_service(request)
        outlet = teams.Outlet(found["service_url"], found["conversation"], found["activity"])
        fields = {
            k: found[k]
            for k in ("team", "channel", "user", "user_name", "text", "thread", "direct")
        }

        def work() -> None:
            conversation.handle(
                services,
                conversation.Incoming(platform="teams", **fields),
                outlet,
                identity_service,
            )

        _in_background(work)
        return JSONResponse({}, 200)

    @app.get("/workplace/status")
    def status(request: Request) -> dict:
        return service.status(services, str(request.base_url))

    @app.get("/workplace/settings")
    def get_settings() -> dict:
        return store.settings(services)

    @app.put("/workplace/settings")
    def put_settings(body: SettingsBody) -> dict:
        return service.update_settings(services, body.model_dump(exclude_none=True))

    @app.get("/workplace/bindings")
    def list_bindings() -> dict:
        return service.list_bindings(services)

    @app.put("/workplace/bindings")
    def put_binding(body: BindingBody) -> dict:
        return service.bind_channel(
            services,
            body.platform,
            body.channel_id,
            label=body.label,
            knowledge_base=body.knowledge_base,
            sources=body.sources,
            save_source=body.save_source,
        )

    @app.delete("/workplace/bindings")
    def delete_binding(platform: str, channel_id: str) -> dict:
        return service.unbind_channel(services, platform, channel_id)

    @app.get("/workplace/links")
    def list_links(everyone: bool = False) -> dict:
        return service.list_links(services, everyone)

    @app.delete("/workplace/links")
    def delete_link(platform: str, team_id: str, user_id: str) -> dict:
        return service.unlink(services, platform, team_id, user_id)

    @app.get("/workplace/links/code")
    def describe_code(code: str) -> dict:
        return service.describe_code(services, code)

    @app.post("/workplace/links/claim")
    def claim(body: CodeBody) -> dict:
        return service.claim_code(services, body.code)

    @app.get("/workplace/delivery")
    def get_delivery() -> dict:
        return service.get_delivery(services)

    @app.put("/workplace/delivery")
    def put_delivery(body: DeliveryBody) -> dict:
        return service.set_delivery(
            services,
            body.platform,
            kinds=body.kinds,
            quiet_start=body.quiet_start,
            quiet_end=body.quiet_end,
            tz=body.tz,
        )
