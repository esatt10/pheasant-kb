"""The web as a retrieval arm: searched inside the answer's search loop.

Web research used to run after the knowledge base had answered: one search
with the question's own words, pages read one after another, and the answer
written a second time. Here the web is asked where the knowledge base is,
inside every search the answering loop makes, so a follow-up round that looks
for a missing fact looks on the web too, and the answer is written once over
everything that was found.

One :class:`WebArm` serves one answer. Each :meth:`run` (one search of the
loop) is:

1. **checked** by :func:`pheasant.security.egress.check`: a private session
   sends nothing, secrets never leave, and a public search engine is sent only
   words the question, the conversation or earlier outside results used;
2. **deduplicated**: a query this answer already sent is answered from what it
   returned, and a page already read is not read again;
3. **bounded**: searches and page reads draw from the answer's budget
   (:mod:`pheasant.outbound`), each destination has a breaker and a cap, and
   the reads run in parallel under one deadline;
4. **narrowed**: each page is cut to the stretch that holds most of the
   question's words, so a page is a passage, not a document.

A page becomes a hit in the live arm's shape with ``origin: "web"``, so the
fusion, the prompt and the citations take it as they take a live source's.
"""

from __future__ import annotations

import concurrent.futures as futures
import copy
import dataclasses
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from pheasant import outbound
from pheasant.security import egress
from pheasant.web.search import TIME_RANGES, accepts_time_range

#: How much of the web one answer may use, by effort.
EFFORTS: dict[str, dict[str, int]] = {
    "low": {"searches": 1, "pages": 2},
    "medium": {"searches": 3, "pages": 4},
    "high": {"searches": 6, "pages": 10},
}
PASSAGE_CHARS = 4000
#: Page reads at once for one answer; one host at a time is two.
READ_WORKERS = 4
HOST_CAP = 2
SEARCH_DESTINATION = "web.search"
_TERM = re.compile(r"[^\W\d_]{3,}")
_PARAGRAPH = re.compile(r"\n\s*\n|\n")
_FRESH_FACTS = re.compile(
    r"\b(?:latest|up[ -]to[ -]date|most recent)\b|"
    r"\bcurrent\s+(?:price|prices|cost|rate|rates|president|prime minister|"
    r"ceo|governor|mayor|officeholder|officeholders)\b",
    re.IGNORECASE,
)


def asks_for_fresh_facts(question: str) -> bool:
    return bool(_FRESH_FACTS.search(question or ""))


def planned_queries(question: str, limit: int = 3) -> list[str]:
    """Search the question and, for separate questions, each requested aspect.

    Only the person's words are used: retrieved passages and generated gap
    descriptions must not become queries to a public search engine.
    """
    question = " ".join((question or "").split())
    if not question or limit <= 0:
        return []
    parts = [part.strip() for part in re.split(r"(?<=\?)\s+", question) if part.strip()]
    # Strip output-format instructions before submitting a research topic.
    topic = re.sub(
        r"^(?:please )?(?:write|draft|generate|prepare|create|produce) "
        r"(?:(?:a|an|the|brief|detailed|research|short|long|technical|comprehensive) )*"
        r"(?:report|summary|brief|overview|article|guide|knowledge base|comparison) "
        r"(?:about|on|of|for) ",
        "",
        question,
        flags=re.IGNORECASE,
    )
    queries = [topic or question]
    if len(parts) > 1:
        queries.extend(part for part in parts if len(egress.words(part)) >= 3)
    return list(dict.fromkeys(queries))[:limit]


def search_plan(
    provider: Any,
    question: str,
    count: int,
    deadline: float,
    domains: list[str] | None = None,
    *,
    recency: str | None = None,
    effort: str = "medium",
) -> tuple:
    """Run a small, deduplicated plan under one search-and-read deadline."""
    queries, batches = [], []
    held: dict[str, int] = {}
    for candidate in planned_queries(question, EFFORTS.get(effort, EFFORTS["medium"])["searches"]):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        decision = egress.check(candidate, destination=SEARCH_DESTINATION, public=True)
        for kind, amount in decision.held.items():
            held[kind] = held.get(kind, 0) + amount
        text = decision.query
        if not decision.allowed or text in queries:
            continue
        searcher = copy.copy(provider)
        if hasattr(searcher, "_timeout"):
            searcher._timeout = min(float(searcher._timeout), remaining)
        try:
            kwargs = {}
            if recency in TIME_RANGES and accepts_time_range(searcher.search):
                kwargs["time_range"] = recency
            found = searcher.search(text, count, **kwargs)
        except Exception:
            if not queries:
                raise
            break
        queries.append(text)
        batches.append([hit for hit in found if not domains or _in_domains(hit.url, domains)])
    hits, seen = [], set()
    for rank in range(max((len(batch) for batch in batches), default=0)):
        for batch in batches:
            if rank < len(batch) and batch[rank].url not in seen:
                seen.add(batch[rank].url)
                hits.append(batch[rank])
    return queries, hits, held


def site_of(url: str) -> str:
    return urlsplit(url).hostname or ""


def best_passage(text: str, question_terms: set[str], limit: int = PASSAGE_CHARS) -> str:
    """The stretch of ``text`` holding most of the question's words.

    Paragraphs are joined into windows of at most ``limit`` characters, and
    the window with the most distinct question terms wins; ties go to the
    earlier one. A page with no term match keeps its opening.
    """

    paragraphs = [p.strip() for p in _PARAGRAPH.split(text or "") if p.strip()]
    if not paragraphs:
        return (text or "")[:limit]
    if not question_terms or len(text) <= limit:
        return text[:limit] if len(text) > limit else text
    best, best_score = "", -1
    for start in range(len(paragraphs)):
        window = ""
        for paragraph in paragraphs[start:]:
            joined = f"{window}\n\n{paragraph}" if window else paragraph
            if window and len(joined) > limit:
                break
            window = joined
        score = len(question_terms & {w.lower() for w in _TERM.findall(window)})
        if score > best_score:
            best, best_score = window, score
    return best[:limit] if best_score > 0 else text[:limit]


class WebArm:
    """One answer's web: :meth:`run` is called once per search of its loop."""

    local = True

    def __init__(
        self,
        *,
        provider: Any,
        reader: Any,
        question: str,
        history: list[str] | None = None,
        effort: str = "medium",
        recency: str | None = None,
        domains: list[str] | None = None,
        timeout: float = 10.0,
        total_seconds: float = 40.0,
        results_per_search: int = 6,
        max_pages: int | None = None,
        public_terms_only: bool = True,
    ) -> None:
        limits = EFFORTS.get(effort) or EFFORTS["medium"]
        self.effort = effort if effort in EFFORTS else "medium"
        self.provider = provider
        self.reader = reader
        self.question = question
        self.recency = recency
        self.domains = [d.lower().lstrip(".") for d in domains or [] if d]
        self.timeout = float(timeout)
        self.results_per_search = int(results_per_search)
        self.max_searches = limits["searches"]
        self.max_pages = int(max_pages or limits["pages"])
        self.public_terms_only = public_terms_only
        self.question_terms = {w.lower() for w in _TERM.findall(question or "")}
        self.allowed = egress.terms_from([question, *(history or [])])
        self.budget = outbound.Budget(
            calls=self.max_searches + self.max_pages * 2 + 2, seconds=float(total_seconds)
        )
        self._lock = threading.Lock()
        self._queries: dict[str, list[dict[str, Any]]] = {}
        self._pages: dict[str, Any] = {}
        self.searches: list[dict[str, Any]] = []
        self.refused: list[dict[str, Any]] = []
        self.read: list[dict[str, Any]] = []
        self.steps: list[dict[str, Any]] = []
        self.held: dict[str, int] = {}
        self.degraded: list[str] = []

    names: tuple[str, ...] = ()

    # ------------------------------------------------------------- one search

    def run(self, query: str, max_results: int) -> tuple[list[dict], list[dict]]:
        started = time.monotonic()
        decision = egress.check(
            query or self.question,
            destination=SEARCH_DESTINATION,
            public=True,
            allowed_terms=self.allowed if self.public_terms_only else None,
        )
        for kind, count in decision.held.items():
            self.held[kind] = self.held.get(kind, 0) + count
        if not decision.allowed:
            self._note("web search", f"nothing sent ({decision.reason})", started, 0)
            return [], []
        text = decision.query
        key = " ".join(text.lower().split())
        with self._lock:
            cached = self._queries.get(key)
            spent = cached is None and len(self._queries) >= self.max_searches
            if cached is None and not spent:
                self._queries[key] = []
        if spent:  # noted outside the lock, which _note takes itself
            self._note("web search", "search budget for this answer is spent", started, 0)
            return [], []
        if cached is not None:
            return [dict(h) for h in cached[:max_results]], []
        found = self._search(text, started)
        hits = self._read(found, started)
        with self._lock:
            self._queries[key] = hits
        return [dict(h) for h in hits[:max_results]], []

    def _search(self, text: str, started: float) -> list[Any]:
        def ask(seconds: float) -> list[Any]:
            provider = copy.copy(self.provider)
            if hasattr(provider, "_timeout"):
                provider._timeout = seconds
            kwargs = {}
            if self.recency in TIME_RANGES and accepts_time_range(provider.search):
                kwargs["time_range"] = self.recency
            return provider.search(text, self.results_per_search, **kwargs)

        try:
            with outbound.bind(self.budget):
                hits = outbound.call(
                    SEARCH_DESTINATION, ask, timeout=self.timeout, transient=_search_failure
                )
        except outbound.OutboundRefused as refused:
            self._degrade(f"web search {refused.reason}")
            self._note("web search", f"not sent ({refused.reason})", started, 0)
            return []
        except Exception as exc:  # SearchUnavailable after its retry, or anything unwrapped
            self._degrade("web search failed")
            self._note("web search", f"failed ({str(exc)[:120]})", started, 0)
            return []
        if self.domains:
            hits = [h for h in hits if _in_domains(h.url, self.domains)]
        with self._lock:
            self.searches.append({"query": text, "results": len(hits)})
            for hit in hits:
                self.allowed |= egress.terms_from([hit.title, hit.snippet])
        self._note("web search", f"{len(hits)} result(s) for “{text[:80]}”", started, 0)
        return hits

    def _read(self, hits: list[Any], started: float) -> list[dict[str, Any]]:
        todo: list[Any] = []
        with self._lock:
            room = self.max_pages - len(self._pages)
            for hit in hits:
                if room <= 0:
                    break
                if hit.url in self._pages:
                    continue
                self._pages[hit.url] = None
                todo.append(hit)
                room -= 1
        if not todo:
            return self._hits_for(hits)
        read_started = time.monotonic()
        budget = self.budget
        pool = futures.ThreadPoolExecutor(max_workers=min(READ_WORKERS, len(todo)))
        try:
            running = {pool.submit(self._read_one, hit, budget): hit for hit in todo}
            deadline = max(outbound.MIN_CALL_SECONDS, budget.remaining_seconds())
            done, late = futures.wait(running, timeout=deadline + 0.5)
            for future in late:
                hit = running[future]
                self._refuse(hit.url, "not read in time")
            for future in done:
                hit = running[future]
                page = future.result()
                if page is not None:
                    with self._lock:
                        self._pages[hit.url] = page
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        read = sum(1 for hit in todo if self._pages.get(hit.url) is not None)
        self._note("web read", f"read {read} of {len(todo)} page(s)", read_started, read)
        return self._hits_for(hits)

    def _read_one(self, hit: Any, budget: outbound.Budget) -> Any:
        from pheasant.web.reader import PageRefused

        site = site_of(hit.url)

        def fetch(seconds: float) -> Any:
            reader = self.reader
            if dataclasses.is_dataclass(reader):  # a stand-in keeps its own timeout
                reader = dataclasses.replace(reader, timeout=seconds)
            return reader.read(hit.url)

        try:
            with outbound.bind(budget):
                page = outbound.call(
                    f"web.read:{site}",
                    fetch,
                    timeout=self.timeout,
                    cap=HOST_CAP,
                    transient=_page_failure,
                )
        except outbound.OutboundRefused as refused:
            self._refuse(hit.url, f"not read ({refused.reason})")
            return None
        except PageRefused as exc:
            self._refuse(hit.url, str(exc))
            return None
        except Exception as exc:  # one unread page, not a failed answer
            self._refuse(hit.url, f"could not be read ({str(exc)[:120]})")
            return None
        passage = best_passage(page.text, self.question_terms)
        read_at = datetime.fromtimestamp(page.read_at, UTC).isoformat(timespec="seconds")
        with self._lock:
            self.read.append(
                {"url": page.url, "title": page.title, "site": page.site, "read_at": read_at}
            )
            self.allowed |= egress.terms_from([page.title])
        return {"page": page, "passage": passage, "read_at": read_at, "searched": hit}

    def _hits_for(self, hits: list[Any]) -> list[dict[str, Any]]:
        out = []
        for hit in hits:
            read = self._pages.get(hit.url)
            if not read:
                continue
            out.append(_as_hit(read, len(out) + 1))
        return out

    # ------------------------------------------------------------- reporting

    def _refuse(self, url: str, reason: str) -> None:
        with self._lock:
            self.refused.append({"url": url, "reason": reason[:200]})

    def _degrade(self, reason: str) -> None:
        with self._lock:
            if reason not in self.degraded:
                self.degraded.append(reason)

    def _note(self, name: str, detail: str, started: float, passages: int) -> None:
        with self._lock:
            self.steps.append(
                {
                    "name": name,
                    "detail": detail,
                    "seconds": round(time.monotonic() - started, 3),
                    "passages": passages,
                }
            )

    def pages(self) -> dict[str, dict[str, Any]]:
        """Every page read, by URL: what keeping a cited one submits."""

        with self._lock:
            return {url: read for url, read in self._pages.items() if read}

    def report(self) -> dict[str, Any]:
        with self._lock:
            return {
                "effort": self.effort,
                "queries": [s["query"] for s in self.searches],
                "searches": list(self.searches),
                "read": list(self.read),
                "refused": list(self.refused),
                "held_back": dict(self.held),
                "degraded": list(self.degraded),
                "budget": self.budget.as_dict(),
                "steps": list(self.steps),
            }


def _as_hit(read: dict[str, Any], rank: int) -> dict[str, Any]:
    page = read["page"]
    node_id = f"web:{page.url}"
    return {
        "rank": rank,
        "node_id": node_id,
        "chunk_id": node_id,
        "type": "web_page",
        "origin": "web",
        "stored": False,
        "title": f"{page.title or page.site} (web: {page.site})",
        "url": page.url,
        "site": page.site,
        "read_at": read["read_at"],
        "relative_path": page.url,
        "path": page.url,
        "source_id": None,
        "score": 1.0 / (1 + rank),
        "reason": "web page read for this question",
        "summary": read["passage"][:240],
        "chunks": [
            {
                "chunk_id": node_id,
                "start_line": None,
                "end_line": None,
                "text_preview": read["passage"],
            }
        ],
        "provenance": {"source_id": None, "path": page.url, "retrieved_at": read["read_at"]},
    }


def _in_domains(url: str, domains: list[str]) -> bool:
    host = site_of(url).lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def _search_failure(error: BaseException) -> bool:
    text = str(error)
    # A 403 is a misconfigured instance and "no usable results" an answer.
    return type(error).__name__ == "SearchUnavailable" and not (
        "403" in text or "no usable results" in text
    )


def _page_failure(error: BaseException) -> bool:
    text = str(error)
    if type(error).__name__ != "PageRefused":
        return False
    return "could not be read" in text or any(f"HTTP {code}" in text for code in (429, 502, 503))
