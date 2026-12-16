"""Site furniture: the words every page of a site repeats and no page is about.

A web page carries its site's footer, cookie banner and navigation, and the
entity pass read them like prose: "Your Privacy Choices" was the third most
mentioned entity of a 177-page research collection, ahead of every subject in
it, because Microsoft's footer prints it on every page. A source guide ranked
it as something to ask about.

Two deterministic tests, both per document so a document's entities never
depend on what else was indexed (an incremental sync still equals a full one):

* a **furniture phrase** -- a label from the fixed list below, compared
  case-insensitively with punctuation folded -- is never an entity;
* a **furniture line** -- a short line (``MAX_FURNITURE_LINE_WORDS`` words or
  fewer) that carries a consent, legal or account marker (``©``, "cookie",
  "privacy", "terms of use", "sign in" ...) -- contributes no entities at all,
  so "LinkedIn" in "Follow us on LinkedIn · Privacy · Terms" is dropped while
  "LinkedIn" in a paragraph about LinkedIn is kept.

`services/source_guides.py` applies the first test when it ranks entities, so
a graph built before this module stops surfacing furniture without a re-read.
"""

from __future__ import annotations

import re

#: Raise when the rules change: it is part of a source guide's generation, so
#: stored guides are rebuilt with the new rules.
RULES_REVISION = "2"

#: Words a line may have and still be furniture. Footers and banners are short;
#: a paragraph *about* privacy is not furniture and keeps its entities.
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
    """Lowercase, punctuation and spacing collapsed to single spaces."""

    return _FOLD.sub(" ", label.lower()).strip()


def is_furniture_entity(label: str) -> bool:
    """Whether ``label`` names a site's furniture rather than a subject."""

    return fold(label) in FURNITURE_PHRASES


def is_furniture_line(line: str) -> bool:
    """A short line carrying a consent, legal or account marker."""

    words = line.split()
    if not words or len(words) > MAX_FURNITURE_LINE_WORDS:
        return False
    lowered = line.lower()
    return any(marker in lowered for marker in _LINE_MARKERS)


def content_lines(text: str) -> str:
    """``text`` without its furniture lines (line breaks kept)."""

    if not any(marker in text.lower() for marker in _LINE_MARKERS):
        return text
    return "\n".join("" if is_furniture_line(line) else line for line in text.splitlines())


def entity_text(text: str, suffix: str, source: object) -> str:
    """The text a document's entities are read from: a fetched page's content lines."""
    kind = getattr(source, "type", "")
    web = suffix in {".html", ".htm"} or str(getattr(kind, "value", kind)) == "web_collection"
    return content_lines(text) if web else text
