from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

CONTENT_TYPE = "audio/mpeg"
FORMAT = "mp3_44100_128"
CHUNK = 16_384
MOST_VOICES = 50


class SpeechFailed(RuntimeError):
    def __init__(self, message: str, *, not_billed: bool = False) -> None:
        super().__init__(message)
        self.not_billed = not_billed


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    about: str = ""


class Adapter(Protocol):
    def stream(self, text: str, voice: str) -> Iterator[bytes]: ...

    def voices(self) -> list[Voice]: ...


def _open(request: Request, timeout: float) -> Any:
    try:
        return urlopen(request, timeout=timeout)  # noqa: S310 - the operator's own address
    except HTTPError as exc:
        raise SpeechFailed(
            f"the speech service answered {exc.code}", not_billed=exc.code < 500
        ) from exc
    except URLError as exc:
        raise SpeechFailed("the speech service cannot be reached", not_billed=True) from exc


@dataclass(frozen=True)
class ElevenLabs:
    settings: Any
    key: str

    def stream(self, text: str, voice: str) -> Iterator[bytes]:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect

        asked = {"model_id": self.settings.model_name, "output_format": FORMAT}
        if self.settings.zero_retention:
            asked["enable_logging"] = "false"
        host = self.settings.address.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        timeout = self.settings.request_timeout_seconds
        try:
            socket = connect(
                f"{host}/v1/text-to-dialogue/stream-input?{urlencode(asked)}",
                additional_headers={"xi-api-key": self.key},
                open_timeout=timeout,
                close_timeout=2,
                max_size=None,
            )
        except (OSError, WebSocketException) as exc:
            raise SpeechFailed("the speech service cannot be reached", not_billed=True) from exc
        try:
            with socket:
                socket.send(json.dumps({"voices": [voice]}))
                socket.send(json.dumps({"inputs": [{"text": text, "voice_id": voice}]}))
                socket.send(json.dumps({"close_socket": True}))
                while True:
                    said = json.loads(socket.recv(timeout=timeout))
                    if said.get("error"):
                        raise SpeechFailed(f"the speech service refused: {said['error']}")
                    if said.get("audio"):
                        yield base64.b64decode(said["audio"])
                    if said.get("is_final"):
                        return
        except (OSError, WebSocketException, ValueError) as exc:
            raise SpeechFailed("the speech service stopped before it finished") from exc

    def voices(self) -> list[Voice]:
        request = Request(  # noqa: S310
            f"{self.settings.address}/v2/voices?page_size={MOST_VOICES}",
            headers={"xi-api-key": self.key, "User-Agent": "pheasant-kb"},
        )
        with _open(request, 10.0) as answer:
            found = json.loads(answer.read()).get("voices") or []
        return [
            Voice(
                str(voice["voice_id"]),
                str(voice.get("name") or voice["voice_id"]),
                ", ".join(str(label) for label in (voice.get("labels") or {}).values())[:120],
            )
            for voice in found
            if voice.get("voice_id")
        ]


@dataclass(frozen=True)
class OpenAICompatible:
    settings: Any
    key: str

    def _headers(self) -> dict[str, str]:
        signed = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        return {**signed, "Content-Type": "application/json", "User-Agent": "pheasant-kb"}

    def stream(self, text: str, voice: str) -> Iterator[bytes]:
        body = {
            "model": self.settings.model_name,
            "voice": voice,
            "input": text,
            "response_format": "mp3",
        }
        request = Request(  # noqa: S310
            f"{self.settings.address}/audio/speech",
            data=json.dumps(body).encode(),
            headers=self._headers(),
            method="POST",
        )
        with _open(request, self.settings.request_timeout_seconds) as answer:
            try:
                while chunk := answer.read(CHUNK):
                    yield chunk
            except OSError as exc:
                raise SpeechFailed("the speech service stopped before it finished") from exc

    def voices(self) -> list[Voice]:
        request = Request(  # noqa: S310
            f"{self.settings.address}/audio/voices", headers=self._headers()
        )
        with _open(request, 10.0) as answer:
            found = json.loads(answer.read()).get("voices") or []
        return [
            Voice(str(v.get("id") or v.get("name")), str(v.get("name") or v.get("id")))
            if isinstance(v, dict)
            else Voice(str(v), str(v))
            for v in found[:MOST_VOICES]
        ]


FACTORIES: dict[str, Callable[[Any, str], Adapter]] = {
    "elevenlabs": ElevenLabs,
    "openai_compatible": OpenAICompatible,
}
