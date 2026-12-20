from __future__ import annotations

import re

RULES_REVISION = "2"

MAX_FURNITURE_LINE_WORDS = 14

_FOLD = re.compile(r"[^a-z0-9]+")

FURNITURE_PHRASES = frozenset(
    {
        "your privacy choices",
        "privacy choices",
        "privacy policy",
        "privacy statement",
        "privacy notice",
        "privacy settings",
        "cookie policy",
        "cookie settings",
        "cookie preferences",
        "cookies settings",
        "manage cookies",
        "manage preferences",
        "accept all",
        "accept all cookies",
        "reject all",
        "allow all",
        "terms of use",
        "terms of service",
        "terms and conditions",
        "legal notice",
        "all rights reserved",
        "skip to main content",
        "skip to content",
        "skip navigation",
        "sign in",
        "sign up",
        "log in",
        "log out",
        "create account",
        "contact us",
        "contact sales",
        "about us",
        "follow us",
        "subscribe",
        "newsletter",
        "consumer health privacy",
        "do not sell my personal information",
        "do not sell or share my personal information",
        "your california privacy rights",
        "site map",
        "sitemap",
        "back to top",
        "table of contents",
        "in this article",
        "was this page helpful",
        "additional resources",
        "previous next",
        "featured stories",
        "read more",
        "learn more",
        "see more",
        "show more",
        "toggle navigation",
        "main menu",
        "open menu",
        "close menu",
        "light dark",
        "edit this page",
        "view all",
        "trademarks",
        "accessibility statement",
        "manage consent",
    }
)

_LINE_MARKERS = (
    "©",
    "(c) 20",
    "copyright",
    "all rights reserved",
    "cookie",
    "privacy",
    "terms of use",
    "terms of service",
    "terms & conditions",
    "terms and conditions",
    "do not sell",
    "skip to",
    "sign in",
    "sign up",
    "log in",
    "subscribe",
    "follow us",
    "newsletter",
)


def fold(label: str) -> str:
    return _FOLD.sub(" ", label.lower()).strip()


def is_furniture_entity(label: str) -> bool:
    return fold(label) in FURNITURE_PHRASES


def is_furniture_line(line: str) -> bool:
    words = line.split()
    if not words or len(words) > MAX_FURNITURE_LINE_WORDS:
        return False
    lowered = line.lower()
    return any(marker in lowered for marker in _LINE_MARKERS)


def content_lines(text: str) -> str:
    if not any(marker in text.lower() for marker in _LINE_MARKERS):
        return text
    return "\n".join("" if is_furniture_line(line) else line for line in text.splitlines())


def entity_text(text: str, suffix: str, source: object) -> str:
    kind = getattr(source, "type", "")
    web = suffix in {".html", ".htm"} or str(getattr(kind, "value", kind)) == "web_collection"
    return content_lines(text) if web else text
