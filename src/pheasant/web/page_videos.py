from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from pheasant.media import kinds
from pheasant.web import video_sites

MOST = 30
VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
OUTSIDE = frozenset({"nav", "footer", "aside", "template", "noscript", "dialog"})
AD_WORDS = re.compile(
    r"(?:^|[\s_-])(?:ad|ads|advert|advertisement|adslot|sponsored|promo|outbrain|taboola|"
    r"dfp|gpt-ad|banner-ad|cookie|consent)(?:$|[\s_-])",
    re.IGNORECASE,
)
AD_HOSTS = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "adservice.google.com",
    "imasdk.googleapis.com",
    "amazon-adsystem.com",
    "adnxs.com",
    "adsrvr.org",
    "criteo.com",
    "taboola.com",
    "outbrain.com",
    "teads.tv",
    "spotxchange.com",
    "springserve.com",
    "rubiconproject.com",
    "pubmatic.com",
    "openx.net",
    "innovid.com",
    "moatads.com",
    "2mdn.net",
    "flashtalking.com",
    "serving-sys.com",
    "smartadserver.com",
    "3lift.com",
    "unrulymedia.com",
    "ads.yahoo.com",
)
PLAYER_WORDS = re.compile(r"player|video|embed|jwplatform|kaltura|brightcove|vidyard|wistia", re.I)
PIECES = (".m3u8", ".mpd")


@dataclass(frozen=True)
class Found:
    url: str
    how: str
    title: str = ""
    duration_ms: int | None = None
    captions: str = ""
    language: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {name: value for name, value in asdict(self).items() if value not in ("", None)}


@dataclass(frozen=True)
class Page:
    title: str
    videos: tuple[Found, ...]
    unreached: tuple[str, ...]


def ad_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == name or host.endswith(f".{name}") for name in AD_HOSTS) or host.startswith(
        ("ads.", "ad.", "adserver.")
    )


def duration(value: Any) -> int | None:
    if isinstance(value, int | float) and value > 0:
        return int(value * 1000)
    match = re.fullmatch(
        r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", str(value or "").strip()
    )
    if not match or not any(match.groups()):
        return None
    days, hours, minutes, seconds = (float(held or 0) for held in match.groups())
    return int((days * 86400 + hours * 3600 + minutes * 60 + seconds) * 1000)


def _hidden(attrs: dict[str, str]) -> bool:
    style = re.sub(r"\s", "", attrs.get("style", "").lower())
    tiny = any(re.fullmatch(r"[01](px)?", attrs.get(side, "")) for side in ("width", "height"))
    return (
        "hidden" in attrs
        or tiny
        or "display:none" in style
        or "visibility:hidden" in style
        or re.search(r"(?:^|;)(?:width|height):[01](?:px)?(?:;|$)", style) is not None
    )


class _Reader(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.found: list[Found] = []
        self.unreached: list[str] = []
        self.stack: list[tuple[str, bool]] = []
        self.video: dict[str, Any] | None = None
        self.script: list[str] | None = None
        self.json: list[str] = []
        self.meta: dict[str, str] = {}
        self.words: list[str] = []
        self.heading = ""
        self.reading: str | None = None
        self.title = ""

    @property
    def outside(self) -> bool:
        return bool(self.stack and self.stack[-1][1])

    def _push(self, tag: str, attrs: dict[str, str]) -> None:
        named = f"{attrs.get('class', '')} {attrs.get('id', '')}"
        out = self.outside or tag in OUTSIDE or _hidden(attrs) or bool(AD_WORDS.search(named))
        self.stack.append((tag, out))

    def handle_starttag(self, tag: str, pairs: list[tuple[str, str | None]]) -> None:
        attrs = {name.lower(): str(value or "") for name, value in pairs}
        if tag == "base" and attrs.get("href"):
            self.base = urljoin(self.base, attrs["href"])
        if tag == "meta":
            name = (
                attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or ""
            ).lower()
            self.meta.setdefault(name, attrs.get("content", ""))
        if tag == "script" and "ld+json" in attrs.get("type", "").lower():
            self.script = []
        if tag not in VOID:
            self._push(tag, attrs)
        if tag in {"title", "h1", "h2", "h3", "figcaption"}:
            self.reading, self.words = tag, []
        if tag in {"video", "audio"}:
            loop = "loop" in attrs and "controls" not in attrs
            silent = loop and ("muted" in attrs or "autoplay" in attrs)
            skip = self.outside or silent or _hidden(attrs)
            self.video = {
                "skip": skip,
                "urls": [attrs["src"]] if attrs.get("src") else [],
                "title": attrs.get("title") or attrs.get("aria-label") or "",
                "heading": self.heading,
            }
        elif tag == "source" and self.video is not None and attrs.get("src"):
            self.video["urls"].append(attrs["src"])
        elif tag == "track" and self.video is not None and attrs.get("src"):
            if attrs.get("kind", "subtitles") in {"subtitles", "captions", ""}:
                self.video.setdefault("captions", attrs["src"])
                self.video.setdefault("language", attrs.get("srclang", ""))
        elif tag in {"iframe", "embed"}:
            self._frame(attrs)

    def _frame(self, attrs: dict[str, str]) -> None:
        src = attrs.get("src") or attrs.get("data-src") or attrs.get("data-lazy-src") or ""
        address = urljoin(self.base, src) if src else ""
        if not address.startswith("http") or ad_host(address):
            return
        inside = self.stack[:-1] if self.stack and self.stack[-1][0] == "iframe" else self.stack
        if (inside and inside[-1][1]) or _hidden(attrs):
            return
        found = video_sites.player(address)
        title = attrs.get("title", "")
        if found is not None:
            generic = re.fullmatch(r"(youtube|vimeo)?\s*(video)?\s*(player)?", title.strip(), re.I)
            self.found.append(Found(found.url, "player", "" if generic else title))
        elif PLAYER_WORDS.search(f"{address} {title} {attrs.get('class', '')}"):
            self.unreached.append(address)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.script is not None:
            self.json.append("".join(self.script))
            self.script = None
        if tag == self.reading:
            said = " ".join("".join(self.words).split())
            if tag == "title":
                self.title = self.title or said
            elif tag == "figcaption":
                self._name_last(said)
            else:
                self.heading = said
            self.reading = None
        if tag in {"video", "audio"} and self.video is not None:
            self._played(self.video, tag)
            self.video = None
        for at in range(len(self.stack) - 1, -1, -1):
            if self.stack[at][0] == tag:
                del self.stack[at:]
                break

    def _name_last(self, said: str) -> None:
        if self.found and not self.found[-1].title and said:
            self.found[-1] = replace(self.found[-1], title=said[:200])

    def _played(self, held: dict[str, Any], tag: str) -> None:
        if held["skip"]:
            return
        urls = [urljoin(self.base, one) for one in held["urls"]]
        whole = [
            one
            for one in urls
            if one.startswith("http")
            and not ad_host(one)
            and kinds.suffix_of(urlsplit(one).path) in kinds.RECORDINGS
        ]
        if whole:
            ranked = sorted(whole, key=lambda one: not urlsplit(one).path.lower().endswith(".mp4"))
            captions = urljoin(self.base, held["captions"]) if held.get("captions") else ""
            self.found.append(
                Found(ranked[0], tag, held["title"], None, captions, held.get("language", ""))
            )
        elif any(one.startswith("blob:") or urlsplit(one).path.endswith(PIECES) for one in urls):
            self.unreached.append(urls[0] if urls[0].startswith("http") else self.base)
        elif not urls:
            self.unreached.append(self.base)

    def handle_data(self, data: str) -> None:
        if self.script is not None:
            self.script.append(data)
        elif self.reading is not None:
            self.words.append(data)


def _objects(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [one for held in value for one in _objects(held)]
    if not isinstance(value, dict):
        return []
    out = [value]
    for held in value.values():
        if isinstance(held, dict | list):
            out += _objects(held)
    return out


def _stated(reader: _Reader) -> list[Found]:
    out = []
    for text in reader.json:
        try:
            held = json.loads(text)
        except (ValueError, RecursionError):
            continue
        for one in _objects(held):
            types = one.get("@type")
            named = {types} if isinstance(types, str) else set(types or ())
            if not named & {"VideoObject", "AudioObject", "PodcastEpisode"}:
                continue
            for address in (one.get("contentUrl"), one.get("embedUrl"), one.get("url")):
                if not isinstance(address, str) or not address:
                    continue
                whole = urljoin(reader.base, address)
                link = video_sites.player(whole)
                if link is None or ad_host(whole):
                    continue
                name = " ".join(str(one.get("name") or "").split())[:200]
                out.append(Found(link.url, "details", name, duration(one.get("duration"))))
                break
    for name in ("og:video:secure_url", "og:video:url", "og:video", "og:audio"):
        address = reader.meta.get(name)
        link = video_sites.player(urljoin(reader.base, address)) if address else None
        if link is not None and not ad_host(link.url):
            seconds = reader.meta.get("video:duration") or reader.meta.get("og:video:duration")
            length = int(seconds) * 1000 if seconds and seconds.isdigit() else None
            out.append(Found(link.url, "details", reader.meta.get("og:title", "")[:200], length))
            break
    return out


def find(html: str, base: str) -> Page:
    reader = _Reader(base)
    try:
        reader.feed(html)
        reader.close()
    except (ValueError, AssertionError, RecursionError):
        pass
    held: dict[str, Found] = {}
    for one in [*reader.found, *_stated(reader)]:
        before = held.get(one.url)
        if before is None:
            held[one.url] = one
            continue
        held[one.url] = replace(
            before,
            title=one.title if one.how == "details" and one.title else before.title or one.title,
            duration_ms=before.duration_ms or one.duration_ms,
            captions=before.captions or one.captions,
        )
    unreached = tuple(dict.fromkeys(reader.unreached)) if not held else ()
    title = reader.meta.get("og:title") or reader.title
    return Page(title[:300], tuple(held.values())[:MOST], unreached[:5])
