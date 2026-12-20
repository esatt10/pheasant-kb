from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.request import Request, urlopen

from pheasant import foundry
from pheasant.connections import secret
from pheasant.ingestion._modal import sidecar_text as _sidecar_text
from pheasant.ingestion._modal import stub_fingerprint

if TYPE_CHECKING:
    from pheasant.config.schema import CaptionerSettings

logger = logging.getLogger(__name__)

CAPTION_SIDECAR_SUFFIX = ".caption.txt"

_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


@runtime_checkable
class Captioner(Protocol):
    model: str
    calls: int

    def caption(self, content: bytes, relative_path: str) -> str: ...


class StubCaptioner:
    def __init__(self, model: str = "stub-caption"):
        self.model = model
        self.calls = 0

    def caption(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        self.calls += 1
        authored = _sidecar_text(sidecar)
        if authored is not None:
            return authored
        name = Path(relative_path).stem.replace("_", " ").replace("-", " ").strip()
        digest = stub_fingerprint(content)
        return f"Image {name} (visual content, fingerprint {digest})."


class OpenAISpecVisionCaptioner:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key_env: str = "OPENAI_API_KEY",
        prompt: str = "Describe this image in one concise sentence for search indexing.",
        timeout: int = 30,
    ):
        self.base_url = foundry.openai_v1_url(base_url or "https://api.openai.com/v1")
        self.model = model
        self.api_key_env = api_key_env
        self.prompt = prompt
        self.timeout = timeout
        self.calls = 0

    def caption(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        authored = _sidecar_text(sidecar)
        if authored is not None:
            return authored
        mime = _IMAGE_MIME.get(Path(relative_path).suffix.lower(), "image/png")
        data_uri = f"data:{mime};base64," + base64.b64encode(content).decode("ascii")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": self.prompt},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                }
            ],
        }
        headers = {"Content-Type": "application/json", "User-Agent": "pheasant/0.1"}
        api_key = secret(self.api_key_env) or ""
        headers.update(foundry.credential_headers(self.base_url, api_key))
        request = Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.calls += 1
        choices = payload.get("choices") or []
        if not choices:
            raise ValueError("Vision captioner returned no choices")
        text = (choices[0].get("message") or {}).get("content") or ""
        return str(text).strip()


def build_captioner(settings: CaptionerSettings) -> Captioner:
    provider = (settings.provider or "stub").lower()
    if provider == "stub":
        return StubCaptioner(model=settings.model)
    if provider in {"openai-spec", "openai"}:
        return OpenAISpecVisionCaptioner(
            base_url=settings.base_url,
            model=settings.model,
            api_key_env=settings.api_key_env,
            prompt=settings.prompt,
        )
    raise ValueError(
        f"Unsupported ingestion.captioner.provider {settings.provider!r}; "
        "expected 'openai-spec' or 'stub'"
    )


def source_includes_images(source: Any) -> bool:
    from pheasant.ingestion.content_types import IMAGE_EXTENSIONS, source_includes_zip

    includes = list(getattr(source, "include", None) or [])
    if source_includes_zip(source):
        return True
    broad = {"*", "**", "**/*", "*.*", "**/*.*"}
    return any(
        pattern.replace("\\", "/").lower().rstrip("/") in broad
        or pattern.lower().endswith(tuple(IMAGE_EXTENSIONS))
        for pattern in includes
    )


def config_has_image_source(config: Any) -> bool:
    return any(source_includes_images(source) for source in getattr(config, "sources", []))


def captioner_from_config(config: Any, *, source: Any = None) -> Captioner | None:
    wanted = (
        source_includes_images(source) if source is not None else config_has_image_source(config)
    )
    if not wanted:
        return None
    try:
        return build_captioner(config.ingestion.captioner)
    except ValueError as exc:
        logger.warning("Image captioning disabled: %s", exc)
        return None
