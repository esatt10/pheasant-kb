from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant import request_reader
from pheasant.services import ServiceContext
from pheasant.services.agent_scope import Scope
from pheasant.services.errors import InvalidRequest

LOOKUP = "web"
SECONDS = 25.0
PAGES = 8
SEARCHES = 3
EXCERPT = 700
FEW = 3
_GOOGLE = r"google(?!\s+(?:docs?|drive|sheets?|slides|workspace|account|sign|read))"
_WEB = rf"(?:the\s+)?(?:inter ?net|web|online|{_GOOGLE}|bing)"
_ASKS = re.compile(
    rf"\b(?:search|look|find|check|browse|research|scan|hunt|go|get|gather|discover)\b"
    rf"[^.?!\n]{{0,80}}\b{_WEB}\b|\b(?:{_GOOGLE}|web[ -]?search)\b(?=\s+\w)|"
    rf"\b(?:on|from|over)\s+{_WEB}\b[^.?!\n]{{0,80}}\b(?:find|add|register|collect)\b",
    re.I,
)
_ABOUT_SEARCH = re.compile(
    r"^\s*(?:how|why|what|when|where|who|which|does|do|did|is|are|can|could|should)\b", re.I
)
_SETS_SEARCH = re.compile(
    r"^\s*(?:please\s+)?(?:allow|disable|enable|lock|set|switch|turn|unlock)\b"
    r"[^.?!\n]{0,24}\bweb[ -]?search\b",
    re.I,
)
_ADDS = re.compile(
    r"\b(?:add|register|save|put|index|import|collect|store|include|load)\b"
    r"(?:(?!\bnot\b)[^.?!\n]){0,80}"
    r"\b(?:to|in|into|as|under|sources?|kb|knowledge[ -]?bases?)\b",
    re.I,
)
_COUNT = re.compile(
    r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b(?=\s+(?!of\b)[a-z])", re.I
)
_NUMBERS = "zero one two three four five six seven eight nine ten".split()
_ORDER = re.compile(
    r"\b(?:please|can you|could you|search|find|look(?: up)?|google|browse|check|for|on|in|the"
    r"|internet|web|online|and|then|\d+|options?|results?|me|some)\b",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[.?!])\s+|\n+")
ALLOWED_AFTER = frozenset({words.ADD_SOURCE, words.ADD_SOURCES, words.CREATE})


def asks(text: str) -> bool:
    about = _ABOUT_SEARCH.search(text) or _SETS_SEARCH.search(text)
    return bool(_ASKS.search(text)) and not about


def adds(text: str) -> bool:
    return bool(_ADDS.search(text)) and not _ABOUT_SEARCH.search(text)


def wanted(text: str) -> int:
    found = _COUNT.search(text)
    if found is None:
        return FEW
    said = found.group(1).lower()
    number = int(said) if said.isdigit() else _NUMBERS.index(said)
    return min(max(number, 1), PAGES)


def subject(text: str) -> str:
    first = next((one for one in _SENTENCE.split(text) if _ASKS.search(one)), text)
    bare = " ".join(_ORDER.sub(" ", first).split()).strip(" .,:;!?")
    return bare or " ".join(first.split())


@dataclass
class Web:
    context: ServiceContext
    scope: Scope
    text: str
    recent: Sequence[Any] = ()
    mode: str = "auto"
    until: float = float("inf")
    arm: Any = None
    pages: dict[str, dict[str, Any]] = field(default_factory=dict)

    def why_not(self) -> str | None:
        from pheasant.services import search_providers, session_settings

        if session_settings.web_is_off(self.context):
            return (
                "Web search is locked off here, so nothing was sent. "
                "An Admin can change that in Admin > Agents."
            )
        if self.mode == "off" and not asks(self.text):
            return "Web search is off in this session. Switch it on in Settings beside the chat."
        if search_providers.provider_chain(self.context, self.scope.here, "agentic") is None:
            return (
                "No web search service is connected, so nothing was sent. "
                "An Admin can connect one in Admin > Answers and models > Web search."
            )
        return None

    @property
    def offered(self) -> bool:
        return self.why_not() is None

    def _built(self) -> Any:
        from pheasant.services import search_providers, web_research
        from pheasant.web.arm import WebArm
        from pheasant.web.reader import PageReader

        if self.arm is None:
            settings = web_research.current(self.context, self.scope.here)
            said = [str(one.get("said") or "") for one in self.recent if isinstance(one, dict)]
            self.arm = WebArm(
                provider=search_providers.provider_chain(self.context, self.scope.here, "agentic"),
                reader=PageReader.from_settings(settings),
                question=self.text,
                history=said,
                effort="medium",
                timeout=float(settings.request_timeout_seconds),
                total_seconds=min(SECONDS, max(1.0, self.until - time.monotonic())),
                results_per_search=PAGES,
                max_pages=PAGES,
                public_terms_only=True,
            )
        return self.arm

    def look(self, values: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = {"lookup": LOOKUP, "asked": values, "knowledge_bases": []}
        if problem := self.why_not():
            return {**found, "problem": problem}
        arm = self._built()
        hits, _ = arm.run(str(values.get("query") or subject(self.text)), PAGES)
        for hit in hits:
            page = {
                "address": hit["url"],
                "title": str(hit["title"]).partition(" (web:")[0],
                "text": hit["chunks"][0]["text_preview"][:EXCERPT],
            }
            self.pages.setdefault(hit["url"], page)
        if not hits:
            why = "; ".join(arm.degraded) or "no page could be read"
            return {**found, "problem": f"The web search found nothing to use: {why}."}
        return {**found, "pages": [self.pages[hit["url"]] for hit in hits]}

    def report(self) -> dict[str, Any]:
        if self.arm is None:
            return {}
        told = self.arm.report()
        return {
            "queries": told["queries"],
            "pages": [one["url"] for one in told["read"]],
            "refused": told["refused"],
            "held_back": told["held_back"],
            "providers": told["providers"],
        }

    def steps(self, steps: Sequence[request_reader.Step]) -> tuple[request_reader.Step, ...]:
        if not self.pages:
            return tuple(steps)
        kept: list[request_reader.Step] = []
        found: list[dict[str, str]] = []
        place: Any = None
        for step in steps:
            if step.do not in ALLOWED_AFTER:
                continue
            if step.do == words.CREATE:
                if str(step.values.get("name") or "").lower() in self.text.lower():
                    kept.append(request_reader.Step(step.do, {"name": step.values["name"]}))
                continue
            place = place or step.values.get("kb")
            raw = step.values.get("targets") or [step.values.get("target")]
            found += [
                one for one in map(self._found, raw if isinstance(raw, list) else [raw]) if one
            ]
        if found:
            unique = list({one["address"]: one for one in found}.values())
            kept.append(self.adding(unique, place))
        return tuple(kept)

    def _found(self, raw: Any) -> dict[str, str] | None:
        given = raw if isinstance(raw, dict) else {"address": raw}
        address = str(given.get("address") or "").strip()
        page = self.pages.get(address) or self.pages.get(address.rstrip("/"))
        if page is None and address not in self.text.split():
            return None
        why = " ".join(str(given.get("why") or "").split())[:240]
        title = page["title"] if page else ""
        return {"address": page["address"] if page else address, "why": why, "title": title}

    def adding(self, found: Sequence[dict[str, str]], place: Any) -> request_reader.Step:
        values: dict[str, Any] = {"targets": list(found), "from_web": "yes"}
        if place and str(place).lower() in self.text.lower():
            values["kb"] = place
        elif named := self.named():
            values["kb"] = named
        elif place and self.scope.here in (None, place):
            values["kb"] = place
        return request_reader.Step(words.ADD_SOURCES, values)

    def named(self) -> str | None:
        said = re.search(
            r"\b(?:to|in|into)\s+(?:the\s+|my\s+)?[\"“']?([\w][\w -]{0,60}?)[\"”']?\s+"
            r"(?:kb|knowledge[ -]?base)\b",
            self.text,
            re.I,
        )
        return said.group(1).strip() if said else None

    def best(self) -> tuple[request_reader.Step, ...]:
        chosen = list(self.pages.values())[: wanted(self.text)]
        if not chosen:
            return ()
        found = [
            {"address": one["address"], "title": one["title"], "why": one["text"][:160]}
            for one in chosen
        ]
        return (self.adding(found, None),)


def require_known(steps: Sequence[request_reader.Step]) -> None:
    if not steps:
        raise InvalidRequest(
            "I read web pages for this, so I only add addresses I found in the search. "
            "Ask for any other change in a message of its own."
        )
