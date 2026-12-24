import base64
import binascii
from pathlib import PurePosixPath

from pheasant.services.errors import InvalidRequest

MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
IMAGE_TYPES = frozenset(media for media in MEDIA_TYPES.values() if media.startswith("image/"))


def media_type(name: str) -> str | None:
    return MEDIA_TYPES.get(PurePosixPath(name).suffix.lower())


def encode(content: bytes) -> str:
    return base64.b64encode(content).decode("ascii")


def decode(content: str) -> bytes:
    return base64.b64decode(content, validate=True)


def normalize(name: str, value: object, limit: int) -> dict:
    kind = media_type(name)
    if not kind or not isinstance(value, str) or not value or len(value) > limit:
        raise InvalidRequest(f"Invalid binary content for {name}")
    try:
        data = decode(value)
    except (ValueError, binascii.Error) as exc:
        raise InvalidRequest(f"Invalid base64 content for {name}") from exc
    return {"content_base64": encode(data), "media_type": kind, "bytes": len(data)}


def file_content(file: dict) -> str | bytes:
    encoded = file.get("content_base64")
    return decode(encoded) if encoded is not None else str(file.get("content") or "")
