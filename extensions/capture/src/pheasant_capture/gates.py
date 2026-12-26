from __future__ import annotations

import fnmatch
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

PRESETS: dict[str, tuple[str, ...]] = {
    "banking": (
        "*.bank",
        "*bank*.*",
        "*.chase.com",
        "*.paypal.com",
        "*.wellsfargo.com",
        "*.schwab.com",
        "*.fidelity.com",
    ),
    "health": ("*health*.*", "*.mychart.*", "mychart.*", "*.patient*.*", "*clinic*.*"),
    "mail": ("mail.*", "*.mail.*", "outlook.live.com", "outlook.office.com", "*.proton.me"),
    "private": ("localhost", "127.0.0.1", "*.local", "*.internal"),
    "sign_in": ("login.*", "*.login.*", "accounts.*", "signin.*", "auth.*"),
}
CHAT_SITES = (
    "claude.ai",
    "chatgpt.com",
    "chat.openai.com",
    "gemini.google.com",
)
DEFAULT_PRESETS = ("banking", "health", "mail", "private", "sign_in")
STOP = frozenset(
    "a an and are as at be by for from has have how i in is it its of on or that the this to "
    "was what when where which who why will with you your we our not but can do does".split()
)
WEIGHTS = {
    "kb_documents": 0.55,
    "entities": 0.4,
    "company": 0.6,
    "gaps": 0.6,
    "watched": 0.7,
    "recent": 0.55,
}


@dataclass
class Signals:
    values: dict[str, float] = field(default_factory=dict)
    detail: dict[str, Any] = field(default_factory=dict)

    def score(self) -> float:
        remaining = 1.0
        for name, value in self.values.items():
            remaining *= 1.0 - WEIGHTS.get(name, 0.3) * max(0.0, min(1.0, value))
        return round(1.0 - remaining, 4)


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _host_matches(host: str, pattern: str) -> bool:
    pattern = pattern.strip().lower()
    if not pattern:
        return False
    if "/" in pattern:
        return False
    return fnmatch.fnmatchcase(host, pattern) or host == pattern or host.endswith("." + pattern)


def never_collect(url: str, settings: dict[str, Any]) -> str | None:
    host = host_of(url)
    if any(host == site or host.endswith("." + site) for site in CHAT_SITES):
        return "chat_site"
    lowered = url.lower()
    for rule in settings.get("never_collect") or ():
        rule = str(rule).strip().lower()
        if "/" in rule and lowered.split("://", 1)[-1].startswith(rule.split("://", 1)[-1]):
            return f"never_collect:{rule}"
        if _host_matches(host, rule):
            return f"never_collect:{rule}"
    for preset in settings.get("presets") or ():
        for pattern in PRESETS.get(str(preset), ()):
            if _host_matches(host, pattern):
                return f"preset:{preset}"
    return None


def _scheduled(settings: dict[str, Any], at: float) -> bool:
    schedule = settings.get("schedule") or None
    if not schedule:
        return True
    moment = datetime.fromtimestamp(at, UTC)
    days = schedule.get("days")
    if days is not None and moment.weekday() not in {int(d) for d in days}:
        return False
    minute = moment.hour * 60 + moment.minute

    def parse(text: str, fallback: int) -> int:
        try:
            hours, minutes = str(text).split(":", 1)
            return int(hours) * 60 + int(minutes)
        except ValueError:
            return fallback

    start = parse(schedule.get("start", "00:00"), 0)
    end = parse(schedule.get("end", "24:00"), 1440)
    return start <= minute < end if start <= end else (minute >= start or minute < end)


def gate0(collector: str, url: str, at: float, settings: dict[str, Any]) -> str | None:
    if not (settings.get("collectors") or {}).get(collector):
        return "collector_off"
    paused_until = settings.get("paused_until")
    if settings.get("paused") or (paused_until and float(paused_until) > at):
        return "paused"
    if not _scheduled(settings, at):
        return "outside_schedule"
    if urlsplit(url).scheme not in ("http", "https", "file"):
        return "scheme"
    return never_collect(url, settings)


def gate1(event: dict[str, Any]) -> str | None:
    device = (event.get("signals") or {}).get("device") or {}
    if device.get("keep") is False:
        return f"device:{device.get('reason') or 'declined'}"
    return None


def terms(text: str, limit: int = 40) -> list[str]:
    counts: dict[str, int] = {}
    for word in re.findall(r"[a-z][a-z0-9]{2,}", text.lower()):
        if word in STOP:
            continue
        counts[word] = counts.get(word, 0) + 1
    return [w for w, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]


def overlap(left: list[str], right: list[str]) -> float:
    a, b = set(left), set(right)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def cosine(left: list[float], right: list[float]) -> float:
    dot = sum(x * y for x, y in zip(left, right, strict=False))
    norm = math.sqrt(sum(x * x for x in left)) * math.sqrt(sum(y * y for y in right))
    return dot / norm if norm else 0.0


@dataclass
class Anchors:
    gaps: list[str] = field(default_factory=list)
    watched: list[str] = field(default_factory=list)
    recent: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    vectors: dict[str, list[float]] = field(default_factory=dict)


def gate2(
    profile: str,
    anchors: Anchors,
    *,
    embed: Any,
    kb_hits: int,
    company_id: str | None,
) -> Signals:
    signals = Signals()
    words = terms(profile)
    vector = None
    if embed is not None and profile.strip():
        try:
            vector = embed([profile[:4000]])[0]
        except Exception:  # noqa: BLE001 - relevance still reads the words
            vector = None
    if kb_hits:
        signals.values["kb_documents"] = min(1.0, kb_hits / 2.0)
        signals.detail["kb_documents"] = kb_hits
    lowered = f" {profile.lower()} "
    named = [e for e in anchors.entities if f" {e.lower()} " in lowered][:10]
    if named:
        signals.values["entities"] = min(1.0, len(named) / 2.0)
        signals.detail["entities"] = named
    if company_id:
        signals.values["company"] = 1.0
        signals.detail["company_id"] = company_id
    for name in ("gaps", "watched", "recent"):
        best, which = 0.0, None
        for text in getattr(anchors, name):
            value = overlap(words, terms(text))
            held = anchors.vectors.get(text)
            if vector is not None and held is not None:
                value = max(value, cosine(vector, held))
            if value > best:
                best, which = value, text
        if best >= 0.2:
            signals.values[name] = best
            signals.detail[name] = which
    return signals
