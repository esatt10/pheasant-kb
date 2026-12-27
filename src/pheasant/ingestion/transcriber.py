from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.request import Request, urlopen

from pheasant import foundry
from pheasant.connections import secret
from pheasant.ingestion._modal import sidecar_text, stub_fingerprint

if TYPE_CHECKING:
    from pheasant.config.schema import TranscriberSettings

logger = logging.getLogger(__name__)

TRANSCRIPT_SIDECAR_SUFFIX = ".transcript.txt"

_AUDIO_MIME = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
}


@runtime_checkable
class Transcriber(Protocol):
    model: str
    calls: int

    def transcribe(self, content: bytes, relative_path: str) -> str: ...


class StubTranscriber:
    def __init__(self, model: str = "stub-transcribe"):
        self.model = model
        self.calls = 0

    def transcribe(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        self.calls += 1
        authored = sidecar_text(sidecar)
        if authored is not None:
            return authored
        name = Path(relative_path).stem.replace("_", " ").replace("-", " ").strip()
        digest = stub_fingerprint(content)
        return f"Audio {name} (spoken content, fingerprint {digest})."


class OpenAISpecTranscriber:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key_env: str = "OPENAI_API_KEY",
        timeout: int = 60,
    ):
        self.base_url = foundry.openai_v1_url(base_url or "https://api.openai.com/v1")
        self.model = model
        self.api_key_env = api_key_env
        self.timeout = timeout
        self.calls = 0

    def transcribe(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        authored = sidecar_text(sidecar)
        if authored is not None:
            return authored
        body, content_type = self._multipart(content, relative_path)
        headers = {"Content-Type": content_type, "User-Agent": "pheasant/0.1"}
        api_key = secret(self.api_key_env) or ""
        headers.update(foundry.credential_headers(self.base_url, api_key))
        request = Request(
            foundry.transcription_url(self.base_url, self.model),
            data=body,
            headers=headers,
            method="POST",
        )
        with urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.calls += 1
        text = payload.get("text")
        if text is None:
            raise ValueError("Audio transcriber returned no text")
        return str(text).strip()

    def _multipart(self, content: bytes, relative_path: str) -> tuple[bytes, str]:
        boundary = f"----pheasant{uuid.uuid4().hex}"
        name = Path(relative_path).name
        mime = _AUDIO_MIME.get(Path(relative_path).suffix.lower(), "application/octet-stream")
        crlf = b"\r\n"
        parts: list[bytes] = []
        parts.append(f"--{boundary}".encode())
        parts.append(b'Content-Disposition: form-data; name="model"')
        parts.append(b"")
        parts.append(self.model.encode("utf-8"))
        parts.append(f"--{boundary}".encode())
        parts.append(f'Content-Disposition: form-data; name="file"; filename="{name}"'.encode())
        parts.append(f"Content-Type: {mime}".encode())
        parts.append(b"")
        body = crlf.join(parts) + crlf + content + crlf + f"--{boundary}--{crlf.decode()}".encode()
        return body, f"multipart/form-data; boundary={boundary}"


def build_transcriber(settings: TranscriberSettings) -> Transcriber:
    provider = (settings.provider or "stub").lower()
    if provider == "stub":
        return StubTranscriber(model=settings.model)
    if provider in {"openai-spec", "openai"}:
        return OpenAISpecTranscriber(
            base_url=settings.base_url,
            model=settings.model,
            api_key_env=settings.api_key_env,
        )
    raise ValueError(
        f"Unsupported ingestion.transcriber.provider {settings.provider!r}; "
        "expected 'openai-spec' or 'stub'"
    )


def source_includes_audio(source: Any) -> bool:
    from pheasant.ingestion.content_types import AUDIO_EXTENSIONS, source_includes_zip

    includes = list(getattr(source, "include", None) or [])
    if source_includes_zip(source):
        return True
    broad = {"*", "**", "**/*", "*.*", "**/*.*"}
    return any(
        pattern.replace("\\", "/").lower().rstrip("/") in broad
        or pattern.lower().endswith(tuple(AUDIO_EXTENSIONS))
        for pattern in includes
    )


def config_has_audio_source(config: Any) -> bool:
    return any(source_includes_audio(source) for source in getattr(config, "sources", []))


def transcriber_from_config(config: Any, *, source: Any = None) -> Transcriber | None:
    wanted = (
        source_includes_audio(source) if source is not None else config_has_audio_source(config)
    )
    if not wanted:
        return None
    try:
        return build_transcriber(config.ingestion.transcriber)
    except ValueError as exc:
        logger.warning("Audio transcription disabled: %s", exc)
        return None
