from __future__ import annotations

import logging
from urllib.parse import quote, urlsplit

logger = logging.getLogger(__name__)

API_KEY_ENV = "AZURE_FOUNDRY_API_KEY"

HOST_SUFFIXES = (".services.ai.azure.com", ".openai.azure.com", ".cognitiveservices.azure.com")

OPENAI_V1_PATH = "/openai/v1"

SYSTEMONE_PATH = "/providers/microsoft/v1/systemone"

RERANK_PATH = "/providers/cohere/v2/rerank"


def is_foundry_url(url: str | None) -> bool:
    host = (urlsplit(url or "").hostname or "").lower()
    return host.endswith(HOST_SUFFIXES)


def auth_headers(url: str | None, api_key: str) -> dict[str, str]:
    if is_foundry_url(url):
        return {"api-key": api_key}
    return {"authorization": f"Bearer {api_key}"}


COGNITIVE_SERVICES_RESOURCE = "https://cognitiveservices.azure.com"


def credential_headers(url: str | None, api_key: str) -> dict[str, str]:
    if api_key:
        return auth_headers(url, api_key)
    if not is_foundry_url(url):
        return {}
    from pheasant.security import entra

    if not entra.managed_identity_available():
        return {}
    try:
        token = entra.managed_identity_token(COGNITIVE_SERVICES_RESOURCE)
    except entra.EntraUnavailable:
        logger.warning("No managed-identity token for %s; sending none", url, exc_info=True)
        return {}
    return {"authorization": f"Bearer {token}"}


def resource_root(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme or 'https'}://{parts.netloc}"


def openai_v1_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not is_foundry_url(url):
        return url
    path = urlsplit(url).path
    if OPENAI_V1_PATH in path:
        return resource_root(url) + path[: path.index(OPENAI_V1_PATH) + len(OPENAI_V1_PATH)]
    return resource_root(url) + OPENAI_V1_PATH


TRANSCRIPTION_API_VERSION = "2025-04-01-preview"


def transcription_url(base: str, model: str) -> str:
    if not is_foundry_url(base):
        return f"{base}/audio/transcriptions"
    return (
        f"{resource_root(base)}/openai/deployments/{quote(model, safe='')}/audio/transcriptions"
        f"?api-version={TRANSCRIPTION_API_VERSION}"
    )


def systemone_url(url: str) -> str:
    return resource_root(url) + SYSTEMONE_PATH


def rerank_url(url: str) -> str:
    return resource_root(url) + RERANK_PATH
