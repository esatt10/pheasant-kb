from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pheasant.ingestion.extractor import DocumentExtractor

HTML_CHROME_VERSION = 1

_CHROME_ALWAYS = ("nav",)
_CHROME_PAGE_LEVEL = ("header", "footer", "aside")
_CHROME_ROLES = ("navigation", "banner", "contentinfo", "complementary")
_CONTENT_SCOPES = ("article", "main", "section")
_CHROME_TOKEN = re.compile(
    r"^(?:[a-z0-9]*nav|nav(?:bar|igation)?(?:[-_].*)?|(?:.*[-_])?(?:mega-?)?menu(?:[-_].*)?"
    r"|(?:.*[-_])?breadcrumbs?(?:[-_].*)?|cookie(?:[-_].*)?|skip[-_]?(?:link|to[-_]content))$"
)
_CHROME_MIN_KEPT = 0.15


def extract_html_text(content: bytes, *, strip_chrome: bool = False) -> str:
    raw = content.decode("utf-8", errors="ignore")
    try:
        from bs4 import BeautifulSoup
    except ModuleNotFoundError:
        no_script = re.sub(r"<script[\s\S]*?</script>", " ", raw, flags=re.I)
        no_style = re.sub(r"<style[\s\S]*?</style>", " ", no_script, flags=re.I)
        return _tidy_text(re.sub(r"<[^>]+>", " ", no_style))
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    if not strip_chrome:
        return _tidy_text(soup.get_text("\n", strip=True))
    whole = _tidy_text(soup.get_text("\n", strip=True))
    _strip_chrome(soup)
    stripped = _tidy_text(soup.get_text("\n", strip=True))
    if len(stripped) < _CHROME_MIN_KEPT * len(whole):
        return whole
    return stripped


_SHELL_MAX_TEXT = 200
_SHELL_INVISIBLE = re.compile(
    r"<(head|script|style|noscript|template|svg)\b[\s\S]*?</\1\s*>", flags=re.I
)
_SHELL_ASKS_FOR_SCRIPT = re.compile(
    r"(?:enable|turn on|activate)\s+javascript|javascript\s+(?:is\s+)?(?:required|disabled"
    r"|must be enabled|needs to be enabled)|requires?\s+javascript",
    flags=re.I,
)


_SIGN_IN_MAX_TEXT = 1500
_PASSWORD_FIELD = re.compile(r"<input\b[^>]*\btype\s*=\s*[\"']?password", flags=re.I)


def looks_like_sign_in(content: bytes) -> bool:
    raw = content[:2_000_000].decode("utf-8", errors="ignore")
    if not _PASSWORD_FIELD.search(raw):
        return False
    visible = re.sub(r"<[^>]+>", " ", _SHELL_INVISIBLE.sub(" ", raw))
    visible = re.sub(r"\s+", " ", visible).strip()
    return len(visible) < _SIGN_IN_MAX_TEXT


def looks_like_script_shell(content: bytes) -> bool:
    raw = content[:2_000_000].decode("utf-8", errors="ignore")
    if "<script" not in raw.lower() and not _SHELL_ASKS_FOR_SCRIPT.search(raw):
        return False
    visible = re.sub(r"<[^>]+>", " ", _SHELL_INVISIBLE.sub(" ", raw))
    visible = re.sub(r"\s+", " ", visible).strip()
    if _SHELL_ASKS_FOR_SCRIPT.search(visible):
        visible = _SHELL_ASKS_FOR_SCRIPT.sub(" ", visible)
    return len(visible) < _SHELL_MAX_TEXT


def _strip_chrome(soup: Any) -> None:
    inside_scope: set[int] = set()
    inside_main: set[int] = set()
    holds_main: set[int] = set()
    for scope in soup.find_all(_CONTENT_SCOPES):
        inside_scope.update(id(tag) for tag in scope.find_all(True))
        if scope.name in ("main", "article"):
            inside_main.update(id(tag) for tag in scope.find_all(True))
            holds_main.update(id(parent) for parent in scope.parents)

    def in_content(tag: Any) -> bool:
        return id(tag) in inside_scope

    def named_like_chrome(tag: Any) -> bool:
        tokens = [str(token).lower() for token in tag.get("class") or []]
        if tag.get("id"):
            tokens.append(str(tag.get("id")).lower())
        return any(_CHROME_TOKEN.match(token) for token in tokens)

    doomed: list[Any] = []
    for tag in soup.find_all(True):
        attrs = getattr(tag, "attrs", None)
        if attrs is None:
            continue
        name = tag.name
        hidden = "hidden" in attrs or str(attrs.get("aria-hidden", "")).lower() == "true"
        role = str(attrs.get("role", "")).lower()
        if name in ("html", "body", "main", "article"):
            continue
        if (
            hidden
            or name in _CHROME_ALWAYS
            or role == "navigation"
            or ((name in _CHROME_PAGE_LEVEL or role in _CHROME_ROLES) and not in_content(tag))
            or (named_like_chrome(tag) and id(tag) not in inside_main and id(tag) not in holds_main)
        ):
            doomed.append(tag)
    for tag in doomed:
        if not tag.decomposed:
            tag.decompose()


class ChromeStrippingExtractor:
    def __init__(self, inner: DocumentExtractor) -> None:
        self.inner = inner
        self.model = inner.model
        self._html_calls = 0

    @property
    def calls(self) -> int:
        return self.inner.calls + self._html_calls

    def extract(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        from pheasant.ingestion._modal import sidecar_text
        from pheasant.ingestion.extractor import _format_for

        if _format_for(relative_path) != "html" or sidecar_text(sidecar) is not None:
            return self.inner.extract(content, relative_path, sidecar)  # type: ignore[call-arg]
        self._html_calls += 1
        return extract_html_text(content, strip_chrome=True)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def html_chrome_enabled(settings: Any) -> bool:
    return bool(getattr(settings, "html_text", False)) and (
        str(getattr(settings, "html_chrome", "keep") or "keep").strip().lower() == "strip"
    )


def _tidy_text(text: str) -> str:
    from pheasant.ingestion.extractor import _tidy

    return _tidy(text)
