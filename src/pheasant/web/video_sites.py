from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from pheasant.media import kinds

FILE, YOUTUBE, VIMEO, DRIVE, SITE = "file", "youtube", "vimeo", "drive", "site"
VIMEO_PATH = re.compile(r"/(?:video/|channels/[^/]+/|showcase/\d+/video/)?(\d{5,})(?:/(\w+))?")
YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_HOSTS = {"youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com"}
VIDEO_SITES = {
    "tiktok.com": "TikTok",
    "instagram.com": "Instagram",
    "x.com": "X",
    "twitter.com": "X",
    "facebook.com": "Facebook",
    "fb.watch": "Facebook",
    "linkedin.com": "LinkedIn",
    "loom.com": "Loom",
    "dailymotion.com": "Dailymotion",
    "dai.ly": "Dailymotion",
    "twitch.tv": "Twitch",
    "wistia.com": "Wistia",
    "wistia.net": "Wistia",
    "vidyard.com": "Vidyard",
    "brightcove.net": "Brightcove",
    "ted.com": "TED",
    "streamable.com": "Streamable",
    "rumble.com": "Rumble",
    "bilibili.com": "Bilibili",
    "spotify.com": "Spotify",
    "soundcloud.com": "SoundCloud",
}
VIDEO_PATHS = {
    "tiktok.com": r"/video/|^/t/",
    "instagram.com": r"^/(reel|reels|tv|p)/",
    "x.com": r"/status/",
    "twitter.com": r"/status/",
    "facebook.com": r"/videos/|/watch|/reel/",
    "linkedin.com": r"/posts/|/feed/update/|/embed/",
    "loom.com": r"^/(share|embed)/",
    "dailymotion.com": r"^/(video|embed)",
    "twitch.tv": r"/videos/|/clip/|^/$",
    "ted.com": r"^/talks/",
    "bilibili.com": r"/video/",
    "spotify.com": r"/episode/",
    "soundcloud.com": r"^/[^/]+/[^/]+",
}
PLAYERS = {"wistia.com", "wistia.net", "vidyard.com", "brightcove.net", "streamable.com"}
DRIVES = ("sharepoint.com", "1drv.ms", "onedrive.live.com", "drive.google.com")
OEMBED = {
    YOUTUBE: "https://www.youtube.com/oembed?format=json&url=",
    VIMEO: "https://vimeo.com/api/oembed.json?url=",
    "TikTok": "https://www.tiktok.com/oembed?url=",
    "Loom": "https://www.loom.com/v1/oembed?url=",
    "Dailymotion": "https://www.dailymotion.com/services/oembed?format=json&url=",
    "Wistia": "https://fast.wistia.com/oembed?url=",
    "TED": "https://www.ted.com/services/v1/oembed.json?url=",
    "Streamable": "https://api.streamable.com/oembed.json?url=",
    "SoundCloud": "https://soundcloud.com/oembed?format=json&url=",
    "Spotify": "https://open.spotify.com/oembed?url=",
}


@dataclass(frozen=True)
class Link:
    url: str
    kind: str
    site: str
    video_id: str = ""

    @property
    def embed(self) -> str | None:
        if self.kind == YOUTUBE:
            return f"https://www.youtube-nocookie.com/embed/{self.video_id}"
        if self.kind == VIMEO:
            number, _, private = self.video_id.partition("/")
            more = f"?h={private}" if private else ""
            return f"https://player.vimeo.com/video/{number}{more}"
        return None

    def at(self, milliseconds: int) -> str:
        seconds = max(0, int(milliseconds) // 1000)
        if self.kind == YOUTUBE:
            return f"{self.url}&t={seconds}s"
        if self.kind == VIMEO:
            return f"{self.url}#t={seconds}s"
        return self.url

    @property
    def details_url(self) -> str | None:
        base = OEMBED.get(self.kind) or OEMBED.get(self.site)
        return base + quote(self.url, safe="") if base else None


def _on(host: str, names: Any) -> str | None:
    return next((name for name in names if host == name or host.endswith(f".{name}")), None)


def _youtube(host: str, path: str, query: dict[str, list[str]]) -> str | None:
    parts = [part for part in path.split("/") if part]
    if host == "youtu.be":
        found = parts[0] if parts else ""
    elif parts and parts[0] in {"embed", "shorts", "live", "v"} and len(parts) > 1:
        found = parts[1]
    else:
        found = (query.get("v") or [""])[0] if parts[:1] == ["watch"] else ""
    return found if YOUTUBE_ID.match(found) else None


def identify(url: str) -> Link | None:
    try:
        parts = urlsplit(str(url).strip())
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not host:
        return None
    query = parse_qs(parts.query)
    if host == "youtu.be" or host in YOUTUBE_HOSTS:
        found = _youtube(host, parts.path, query)
        return (
            Link(f"https://www.youtube.com/watch?v={found}", YOUTUBE, "YouTube", found)
            if found
            else None
        )
    if host == "vimeo.com" or host.endswith(".vimeo.com"):
        match = VIMEO_PATH.search(parts.path)
        if not match:
            return None
        private = match.group(2) or (query.get("h") or [""])[0]
        held = match.group(1) + (f"/{private}" if private else "")
        return Link(f"https://vimeo.com/{held}", VIMEO, "Vimeo", held)
    clean = parts._replace(fragment="").geturl()
    if kinds.suffix_of(parts.path) in kinds.RECORDINGS - {".ts", ".mts"}:
        return Link(clean, FILE, host)
    if _on(host, DRIVES):
        return Link(clean, DRIVE, "Google Drive" if "google" in host else "OneDrive or SharePoint")
    name = _on(host, VIDEO_SITES)
    if name and re.search(VIDEO_PATHS.get(name, "."), parts.path or "/"):
        return Link(clean, SITE, VIDEO_SITES[name])
    return None


def player(url: str) -> Link | None:
    found = identify(url)
    if found is not None:
        return found
    host = (urlsplit(url).hostname or "").lower()
    name = _on(host, PLAYERS)
    return Link(url, SITE, VIDEO_SITES[name]) if name else None


def details(body: bytes) -> dict[str, Any]:
    try:
        held = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return {}
    if not isinstance(held, dict):
        return {}
    length = held.get("duration")
    return {
        "title": " ".join(str(held.get("title") or "").split())[:300],
        "channel": " ".join(str(held.get("author_name") or "").split())[:200],
        **({"duration_ms": int(float(length) * 1000)} if isinstance(length, int | float) else {}),
    }
