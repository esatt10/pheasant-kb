from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from pheasant.connections.resolve import secret
from pheasant.media.calls import post
from pheasant.media.trouble import NotConnected, Trouble
from pheasant.telemetry import spend_hold
from pheasant.telemetry import usage as metering
from pheasant.web import page_videos, video_sites

logger = logging.getLogger(__name__)

YOUTUBE = "https://www.googleapis.com/youtube/v3"
VIMEO = "https://api.vimeo.com"
WEB_IQ = "https://api.microsoft.ai/v3/search/videos"
GEMINI = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MODEL = "gemini-3.8-flash"
YOUTUBE_KEY, CAPTIONS_TOKEN = "YOUTUBE_API_KEY", "YOUTUBE_CAPTIONS_TOKEN"
VIMEO_KEY, WEB_IQ_KEY, GEMINI_KEY = "VIMEO_TOKEN", "WEB_IQ_API_KEY", "GEMINI_API_KEY"
MOST = 8 << 20
GOOGLE_ASKS = (
    'Write timed notes on this video as JSON: {"notes":[{"at":"MM:SS","text":"..."}]}. '
    "One note for each thing that happens, at most 60, in the video's own language. Say what is "
    "said and what is shown. Do not name or identify a person from their face or voice."
)


@dataclass(frozen=True)
class Hit:
    url: str
    title: str
    channel: str
    duration_ms: int | None
    about: str
    service: str

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _get(url: str, headers: dict[str, str]) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "pheasant", **headers})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read(MOST)
    except urllib.error.HTTPError as exc:
        raise Trouble(f"it answered HTTP {exc.code}", f"http_{exc.code}") from exc
    except OSError as exc:
        raise Trouble("it did not answer", "network") from exc


def _json(url: str, headers: dict[str, str]) -> dict[str, Any]:
    try:
        held = json.loads(_get(url, headers))
    except ValueError as exc:
        raise Trouble("it gave an answer that can't be read", "bad_reply") from exc
    return held if isinstance(held, dict) else {}


def youtube_details(video_id: str) -> dict[str, Any] | None:
    held = secret(YOUTUBE_KEY)
    if not held:
        return None
    asked = urlencode({"part": "snippet,contentDetails", "id": video_id})
    items = _json(f"{YOUTUBE}/videos?{asked}", {"X-Goog-Api-Key": held}).get("items") or []
    if not items:
        raise Trouble("the video is not there any more", "gone")
    snippet = items[0].get("snippet") or {}
    return {
        "title": str(snippet.get("title") or "")[:300],
        "channel": str(snippet.get("channelTitle") or "")[:200],
        "duration_ms": page_videos.duration((items[0].get("contentDetails") or {}).get("duration")),
    }


def own_captions(link: video_sites.Link) -> str | None:
    if link.kind == video_sites.YOUTUBE:
        token = secret(CAPTIONS_TOKEN)
        if not token:
            return None
        signed = {"Authorization": f"Bearer {token}"}
        asked = urlencode({"part": "snippet", "videoId": link.video_id})
        try:
            tracks = _json(f"{YOUTUBE}/captions?{asked}", signed).get("items") or []
        except Trouble as exc:
            if exc.code in {"http_403", "http_404"}:
                return None
            raise
        by_person = [t for t in tracks if (t.get("snippet") or {}).get("trackKind") != "asr"]
        for track in [*by_person, *(t for t in tracks if t not in by_person)]:
            try:
                return _get(f"{YOUTUBE}/captions/{track['id']}?tfmt=vtt", signed).decode(
                    "utf-8", "replace"
                )
            except Trouble as exc:
                if exc.code not in {"http_403", "http_404"}:
                    raise
        return None
    if link.kind == video_sites.VIMEO:
        token = secret(VIMEO_KEY)
        if not token:
            return None
        number = link.video_id.partition("/")[0]
        try:
            tracks = _json(
                f"{VIMEO}/videos/{number}/texttracks", {"Authorization": f"bearer {token}"}
            ).get("data")
        except Trouble as exc:
            if exc.code in {"http_403", "http_404"}:
                return None
            raise
        for track in tracks or []:
            address = str(track.get("link") or "")
            if address.startswith("https://"):
                return _get(address, {}).decode("utf-8", "replace")
    return None


def connected() -> list[str]:
    names = ((WEB_IQ_KEY, "Microsoft Web IQ"), (YOUTUBE_KEY, "YouTube"))
    return [name for key, name in names if secret(key)]


def _web_iq(query: str, most: int) -> list[Hit]:
    held = secret(WEB_IQ_KEY)
    if not held:
        return []
    data = post(
        "Microsoft Web IQ",
        WEB_IQ,
        json.dumps({"query": query, "maxResults": most, "language": "en"}).encode(),
        {"x-apikey": held, "Content-Type": "application/json"},
        20,
    )
    out = []
    for row in data.get("videoResults") or []:
        url = str(row.get("url") or row.get("contentUrl") or "")
        if url.startswith("http"):
            out.append(
                Hit(
                    url,
                    str(row.get("title") or url)[:300],
                    str(row.get("creator") or row.get("publisher") or "")[:200],
                    page_videos.duration(row.get("duration")),
                    str(row.get("description") or row.get("snippet") or "")[:600],
                    "Microsoft Web IQ",
                )
            )
    return out


def _youtube(query: str, most: int) -> list[Hit]:
    held = secret(YOUTUBE_KEY)
    if not held:
        return []
    asked = urlencode({"part": "snippet", "type": "video", "maxResults": most, "q": query})
    out = []
    for row in _json(f"{YOUTUBE}/search?{asked}", {"X-Goog-Api-Key": held}).get("items") or []:
        found = str((row.get("id") or {}).get("videoId") or "")
        about = row.get("snippet") or {}
        if video_sites.YOUTUBE_ID.match(found):
            out.append(
                Hit(
                    f"https://www.youtube.com/watch?v={found}",
                    str(about.get("title") or "")[:300],
                    str(about.get("channelTitle") or "")[:200],
                    None,
                    str(about.get("description") or "")[:600],
                    "YouTube",
                )
            )
    return out


def search(query: str, most: int = 8) -> list[Hit]:
    if not connected():
        raise NotConnected("no video search is connected")
    last: Trouble | None = None
    for find in (_web_iq, _youtube):
        try:
            if found := find(query, most):
                return found[:most]
        except Trouble as exc:
            logger.warning("a video search failed: %s", exc.reason)
            last = exc
    if last is not None:
        raise last
    return []


def _seconds(value: Any) -> int | None:
    match = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", str(value or "").strip())
    if not match:
        return None
    hours, minutes, seconds = (int(held or 0) for held in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def google_notes(url: str) -> list[dict[str, Any]]:
    held = secret(GEMINI_KEY)
    if not held:
        raise NotConnected("Google's model is not connected")
    body = json.dumps(
        {
            "contents": [
                {"parts": [{"fileData": {"fileUri": url}}, {"text": GOOGLE_ASKS}]},
            ],
            "generationConfig": {"responseMimeType": "application/json"},
        }
    ).encode()
    with spend_hold.hold(metering.CHAT, GEMINI_MODEL, request_bytes=900_000, output_tokens=8000):
        data = post(
            "Google",
            f"{GEMINI}/models/{GEMINI_MODEL}:generateContent",
            body,
            {"x-goog-api-key": held, "Content-Type": "application/json"},
            300,
        )
        used = data.get("usageMetadata") or {}
        metering.METER.model_call(
            metering.CHAT,
            GEMINI_MODEL,
            used.get("promptTokenCount"),
            used.get("candidatesTokenCount"),
            None,
            used.get("thoughtsTokenCount"),
        )
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    try:
        rows = json.loads("".join(str(p.get("text") or "") for p in parts)).get("notes") or []
    except (ValueError, AttributeError) as exc:
        raise Trouble("Google gave no notes that can be read", "bad_reply") from exc
    out = []
    for row in rows:
        at = _seconds(row.get("at")) if isinstance(row, dict) else None
        said = " ".join(str(row.get("text") or "").split())[:1000] if at is not None else ""
        if at is not None and said:
            out.append({"at_ms": at * 1000, "text": said})
    return sorted(out, key=lambda one: one["at_ms"])
