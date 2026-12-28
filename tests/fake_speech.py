from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field
from typing import Any

KEY = "sk-stand-in"
FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413


@dataclass
class FakeSpeech:
    said: list[tuple[str, str]] = field(default_factory=list)
    refuse: str = ""
    drop_after: int | None = None
    wait: float = 0.0
    queries: list[str] = field(default_factory=list)
    audio: bytes = FRAME * 8
    url: str = ""

    def app(self) -> Any:
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import JSONResponse, Response
        from starlette.routing import Route, WebSocketRoute
        from starlette.websockets import WebSocket

        async def voices(request: Request) -> JSONResponse:
            if request.headers.get("xi-api-key") != KEY:
                return JSONResponse({"detail": "no"}, status_code=401)
            return JSONResponse(
                {
                    "voices": [
                        {"voice_id": "warm-1", "name": "Warm", "labels": {"accent": "American"}},
                        {"voice_id": "clear-2", "name": "Clear", "labels": {}},
                    ]
                }
            )

        async def speak(socket: WebSocket) -> None:
            if socket.headers.get("xi-api-key") != KEY:
                await socket.close(code=4001)
                return
            self.queries.append(socket.url.query)
            await socket.accept()
            voice = (await socket.receive_json())["voices"][0]
            text = (await socket.receive_json())["inputs"][0]["text"]
            assert (await socket.receive_json()) == {"close_socket": True}
            self.said.append((voice, text))
            if self.refuse:
                await socket.send_json({"message": "no", "error": self.refuse, "code": 1008})
                await socket.close(code=1008)
                return
            if self.wait:
                import asyncio

                await asyncio.sleep(self.wait)
            half = len(self.audio) // 2
            for n, piece in enumerate((self.audio[:half], self.audio[half:])):
                if self.drop_after is not None and n >= self.drop_after:
                    await socket.close(code=1011)
                    return
                await socket.send_json({"audio": base64.b64encode(piece).decode()})
            await socket.send_json({"is_final": True})
            await socket.close()

        async def compatible(request: Request) -> Response:
            body = await request.json()
            self.said.append((body["voice"], body["input"]))
            return Response(self.audio, media_type="audio/mpeg")

        return Starlette(
            routes=[
                Route("/v2/voices", voices),
                Route("/v1/audio/speech", compatible, methods=["POST"]),
                WebSocketRoute("/v1/text-to-dialogue/stream-input", speak),
            ]
        )


def settle(check: Any, seconds: float = 5.0) -> Any:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    return check()
