from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from pheasant.services import speech
from pheasant.speech.adapters import CONTENT_TYPE

PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


class SpeechBody(BaseModel):
    kind: str = "text"
    id: str = ""
    text: str = ""
    voice: str | None = None
    part: int | None = None
    principal: str | None = None
    knowledge_base: str | None = None

    def ask(self) -> speech.Ask:
        return speech.Ask(
            self.kind, self.id, self.text, self.voice, self.principal, self.knowledge_base
        )


def register_speech_routes(app: FastAPI, services: Any) -> None:
    @app.get("/speech", description="Whether Listen is on, why not, and your minutes left today.")
    def speech_status(principal: str | None = None) -> dict:
        return speech.status(services, principal)

    @app.get("/speech/voices", description="The voices you can choose, and the default.")
    def speech_voices() -> dict:
        return speech.voices(services)

    @app.post("/speech/script", description="What would be read, sentence by sentence. Free.")
    def speech_script(body: SpeechBody) -> dict:
        return speech.script(services, body.ask())

    @app.post(
        "/speech",
        description="Read an item you can open, or a text, aloud as MP3. part reads one sentence.",
    )
    def read_aloud(body: SpeechBody) -> StreamingResponse:
        sound = speech.audio(services, body.ask(), body.part)
        return StreamingResponse(sound, media_type=CONTENT_TYPE, headers=PRIVATE)

    @app.post("/speech/links", description="A link that plays once and ends in minutes.")
    def speech_link(body: SpeechBody) -> dict:
        from pheasant.services.identity import IdentityService

        base = IdentityService(services.config, services.state).public_url()
        return speech.link(services, body.ask(), base)

    @app.get("/speech/links/{ticket}", description="Play a link made by POST /speech/links, once.")
    def play_speech_link(ticket: str) -> StreamingResponse:
        from pheasant.services.region_controls import suspension
        from pheasant.services.speech_errors import SpeechLinkUsed

        if suspension(services.config):
            raise SpeechLinkUsed()
        sound = speech.redeem(services, ticket)
        return StreamingResponse(sound, media_type=CONTENT_TYPE, headers=PRIVATE)
