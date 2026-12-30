from __future__ import annotations

from pathlib import Path, PurePosixPath

PICTURE = "picture"
PAGES = "pages"
VIDEO = "video"
AUDIO = "audio"
SLIDES = "slides"

WEB_PICTURES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
MORE_PICTURES = frozenset({".heic", ".heif", ".tif", ".tiff", ".avif", ".bmp"})
PICTURES = WEB_PICTURES | MORE_PICTURES
KNOWN_AUDIO = frozenset({".mp3", ".m4a", ".wav", ".flac", ".ogg"})
MORE_AUDIO = frozenset({".aac", ".opus"})
AUDIOS = KNOWN_AUDIO | MORE_AUDIO
VIDEOS = frozenset(
    {
        ".mp4",
        ".mov",
        ".m4v",
        ".mkv",
        ".webm",
        ".avi",
        ".wmv",
        ".flv",
        ".mpg",
        ".mpeg",
        ".ts",
        ".m2ts",
        ".mts",
        ".3gp",
        ".ogv",
        ".mxf",
    }
)
RECORDINGS = VIDEOS | AUDIOS
RECORDINGS_KINDS = frozenset({VIDEO, AUDIO})
ADDED = MORE_PICTURES | MORE_AUDIO | (VIDEOS - {".ts", ".mts"})
CAPTION_FILES = (".vtt", ".srt", ".transcript.txt")

MIME = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
    ".wmv": "video/x-ms-wmv",
    ".flv": "video/x-flv",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".ts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".mts": "video/mp2t",
    ".3gp": "video/3gpp",
    ".ogv": "video/ogg",
    ".mxf": "application/mxf",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
    ".opus": "audio/ogg",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
}

SHOWN_AS_IS = WEB_PICTURES | {".avif", ".bmp"}
PLAYED_AS_IS = frozenset(
    {".mp4", ".m4v", ".webm", ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac"}
)
SNIFFED = 600


def suffix_of(name: str) -> str:
    return PurePosixPath(str(name).replace("\\", "/")).suffix.lower()


def transport_stream(head: bytes) -> bool:
    for step, start in ((188, 0), (192, 4), (204, 0)):
        marks = [head[at : at + 1] for at in range(start, len(head), step)]
        if len(marks) >= 2 and all(mark == b"\x47" for mark in marks[:3]):
            return True
    return False


def head_of(path: Path) -> bytes:
    try:
        with path.open("rb") as held:
            return held.read(SNIFFED)
    except OSError:
        return b""


def kind_of(name: str, head: bytes | None = None) -> str | None:
    suffix = suffix_of(name)
    if suffix in {".ts", ".mts"}:
        return VIDEO if head is not None and transport_stream(head) else None
    if suffix in PICTURES:
        return PICTURE
    if suffix in VIDEOS:
        return VIDEO
    if suffix in AUDIOS:
        return AUDIO
    if suffix == ".pdf":
        return PAGES
    if suffix == ".pptx":
        return SLIDES
    return None


def kind_of_path(name: str, path: Path) -> str | None:
    ambiguous = suffix_of(name) in {".ts", ".mts"}
    return kind_of(name, head_of(path) if ambiguous else None)


def mime_of(name: str) -> str | None:
    return MIME.get(suffix_of(name))
