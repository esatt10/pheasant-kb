from __future__ import annotations

import hashlib
import unicodedata

NORMALIZER_VERSION = 1

_FRAMING_PREFIXES = (
    "note that",
    "please note",
    "remember that",
    "just so you know",
    "for the record",
    "for reference",
    "heads up",
    "fyi",
    "reminder",
)

_LEADING_ARTICLES = ("the ", "a ", "an ")

_TRAILING_PUNCTUATION = ".,;:!? \t\r\n"
_FRAMING_SEPARATORS = " \t:,-–—"


def _strip_leading_framing(text: str) -> str:
    for prefix in _FRAMING_PREFIXES:
        if text.startswith(prefix):
            rest = text[len(prefix) :]
            return rest.lstrip(_FRAMING_SEPARATORS)
    return text


def _strip_leading_article(text: str) -> str:
    for article in _LEADING_ARTICLES:
        if text.startswith(article):
            return text[len(article) :]
    return text


def normalized_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = value.casefold()
    value = " ".join(value.split())
    value = value.rstrip(_TRAILING_PUNCTUATION)
    value = _strip_leading_framing(value)
    value = _strip_leading_article(value)
    return value.strip()


def acl_class_for(scope: str, written_by: str | None) -> str:
    if scope == "org":
        return "*"
    return str(written_by or "")


def normalized_key(*, scope: str, subject: str | None, kind: str, acl_class: str, text: str) -> str:
    return (
        f"v{NORMALIZER_VERSION}|{scope}|{subject or ''}|{kind}|{acl_class}|{normalized_text(text)}"
    )


def normalized_digest(
    *, scope: str, subject: str | None, kind: str, acl_class: str, text: str
) -> str:
    key = normalized_key(scope=scope, subject=subject, kind=kind, acl_class=acl_class, text=text)
    return hashlib.blake2b(key.encode("utf-8"), digest_size=8).hexdigest()
