from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pheasant import outbound
from pheasant.security import egress
from pheasant.web.reader import Page
from pheasant.web.search import SearchHit, SearchUnavailable, _dedupe, _text

ENDPOINT = "https://api.exa.ai"
WEBSETS_PATH = "/websets/v0/websets"
SEARCH_DESTINATION = "exa.search"
WEBSETS_DESTINATION = "exa.websets"
TYPES = ("lite", "auto", "deep-lite", "deep")
CATEGORIES = (
    "company",
    "research paper",
    "news",
    "pdf",
    "github",
    "tweet",
    "personal site",
    "linkedin profile",
    "financial report",
)
PRICE_MICROS = {"lite": 4000, "auto": 7000, "deep-lite": 12000, "deep": 12000}
EXTRA_RESULT_MICROS = 1000
INCLUDED_RESULTS = 10
MAX_ANSWER_BYTES = 4 * 1024 * 1024
PASSAGE_CHARS = 4000
SNIPPET_CHARS = 400
ERROR_CHARS = 300
TIME_RANGE_DAYS = {"day": 1, "week": 7, "month": 31, "year": 366}

Transport = Callable[
    [str, str, dict[str, str], bytes | None, float], tuple[int, dict[str, str], bytes]
]


def urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, dict[str, str], bytes]:
    import urllib.error
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(MAX_ANSWER_BYTES + 1)
            if len(data) > MAX_ANSWER_BYTES:
                raise ValueError("Exa answer is too large")
            return response.status, dict(response.headers), data
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), b""


DEFAULT_TRANSPORT: Transport = urllib_transport


class ExaError(SearchUnavailable):
    outcome = "error"
    final = False
    status = 0


class ExaRejected(ExaError):
    outcome = "rejected"
    final = True


class ExaOutOfBudget(ExaError):
    outcome = "out_of_budget"
    final = True


class ExaTransient(ExaError):
    def __init__(self, message: str, *, retry_after: float | None = None, status: int = 0) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.outcome = "rate_limited" if status == 429 else "error"


class ExaCapped(ExaError):
    outcome = "capped"

    def __init__(self, message: str, *, final: bool = False) -> None:
        super().__init__(message)
        self.final = final
        self.halt = final


@dataclass(frozen=True)
class ExaCall:
    endpoint: str
    subject: str
    search_type: str
    resolved_type: str
    category: str
    requested: int
    results: int
    cost_micros: int | None
    cost_source: str
    latency_ms: int
    outcome: str
    error: str
    request_id: str


@dataclass(frozen=True)
class ExaResult:
    hits: list[SearchHit]
    cost_micros: int | None
    request_id: str
    resolved_type: str


def estimate_micros(search_type: str, count: int) -> int:
    base = PRICE_MICROS.get(search_type, PRICE_MICROS["auto"])
    return base + max(0, int(count) - INCLUDED_RESULTS) * EXTRA_RESULT_MICROS


def since_for(time_range: str | None, today: date | None = None) -> date | None:
    days = TIME_RANGE_DAYS.get(str(time_range or ""))
    if days is None:
        return None
    return (today or datetime.now(UTC).date()) - timedelta(days=days)


def _retry_after(headers: dict[str, str]) -> float | None:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            try:
                return max(0.0, float(value))
            except (TypeError, ValueError):
                return None
    return None


def _raise_for(status: int, headers: dict[str, str]) -> None:
    if status == 200:
        return
    if status in (401, 403):
        error: ExaError = ExaRejected(f"Exa refused the key (HTTP {status})")
    elif status == 402:
        error = ExaOutOfBudget("Exa reports the account is out of credit (HTTP 402)")
    elif status == 429 or status >= 500:
        error = ExaTransient(
            f"Exa answered HTTP {status}", retry_after=_retry_after(headers), status=status
        )
    else:
        error = ExaError(f"Exa answered HTTP {status}")
    error.status = status
    raise error


def _json(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, RecursionError) as exc:
        raise ExaError("Exa returned an answer that is not JSON") from exc
    if not isinstance(payload, dict):
        raise ExaError("Exa returned an unexpected answer")
    return payload


def _micros(payload: dict[str, Any]) -> int | None:
    cost = payload.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    if isinstance(total, bool) or not isinstance(total, (int, float)) or total < 0:
        return None
    return int(round(float(total) * 1_000_000))


def _passage(item: dict[str, Any]) -> str:
    highlights = item.get("highlights")
    if isinstance(highlights, list):
        joined = "\n\n".join(str(h).strip() for h in highlights if isinstance(h, str) and h.strip())
        if joined:
            return joined[:PASSAGE_CHARS]
    text = item.get("text")
    return text.strip()[:PASSAGE_CHARS] if isinstance(text, str) else ""


TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "_hsenc",
        "_hsmi",
        "ref_src",
        "igshid",
    }
)


def clean_url(url: str) -> str:
    parts = urlsplit(url)
    if not parts.query:
        return url
    kept = [
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
        if not name.lower().startswith("utm_") and name.lower() not in TRACKING_PARAMS
    ]
    return urlunsplit(parts._replace(query=urlencode(kept)))


def parse_results(payload: dict[str, Any], count: int) -> list[SearchHit]:
    results = payload.get("results")
    if not isinstance(results, list):
        raise ExaError("Exa returned no results list")
    found: list[SearchHit] = []
    for item in results:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        passage = _passage(item)
        snippet = _text(passage, SNIPPET_CHARS) if passage else _text(item.get("summary"))
        published = item.get("publishedDate")
        found.append(
            SearchHit(
                url=clean_url(item["url"]),
                title=_text(item.get("title")),
                snippet=snippet,
                passage=passage,
                published=published if isinstance(published, str) else "",
                provider="exa",
            )
        )
    return _dedupe(found, count)


class ExaClient:
    def __init__(
        self,
        api_key: str,
        *,
        endpoint: str = ENDPOINT,
        websets_path: str = WEBSETS_PATH,
        timeout: float = 15.0,
        transport: Transport | None = None,
        recorder: Callable[[ExaCall], None] | None = None,
        user_identifier: str = "",
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        parts = urlsplit(endpoint)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise ValueError("the Exa endpoint must be an https URL with no userinfo")
        self._key = api_key
        self._endpoint = endpoint.rstrip("/")
        self._websets = self._endpoint + "/" + websets_path.strip("/")
        self._timeout = float(timeout)
        self._transport = transport
        self._recorder = recorder
        self._user = user_identifier
        self._sleep = sleep

    def record(self, call: ExaCall) -> None:
        if self._recorder is not None:
            self._recorder(call)

    def _send(
        self, method: str, url: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        transport = self._transport or DEFAULT_TRANSPORT
        headers = {"x-api-key": self._key, "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        try:
            return transport(method, url, headers, data, timeout)
        except (OSError, ValueError) as exc:
            raise ExaTransient(f"Exa unreachable ({type(exc).__name__})") from exc

    def _run(
        self,
        *,
        destination: str,
        endpoint: str,
        subject: str,
        method: str,
        url: str,
        body: dict[str, Any] | None,
        timeout: float | None,
        search_type: str = "",
        category: str = "",
        requested: int = 0,
        shape: Callable[[dict[str, Any]], tuple[Any, int, int | None, str, str]],
    ) -> Any:
        started = time.monotonic()
        outcome, error, results, cost, source, request_id, resolved = (
            "error",
            "",
            0,
            None,
            "none",
            "",
            "",
        )

        def attempt(seconds: float) -> dict[str, Any]:
            status, headers, raw = self._send(method, url, body, seconds)
            _raise_for(status, headers)
            return _json(raw)

        try:
            with outbound.bind(None):
                payload = outbound.call(
                    destination,
                    attempt,
                    timeout=self._timeout if timeout is None else float(timeout),
                    transient=lambda e: isinstance(e, ExaTransient),
                    sleep=self._sleep,
                )
            value, results, cost, request_id, resolved = shape(payload)
            source = "exa" if cost is not None else "none"
            if cost is None and endpoint == "search":
                cost, source = estimate_micros(search_type, requested), "estimate"
            outcome = "ok"
            return value
        except outbound.OutboundRefused as exc:
            outcome, error = exc.reason, str(exc)
            raise ExaError(f"Exa call refused: {exc.reason}") from exc
        except ExaError as exc:
            outcome, error = exc.outcome, str(exc)
            raise
        finally:
            if self._recorder is not None:
                self._recorder(
                    ExaCall(
                        endpoint=endpoint,
                        subject=subject,
                        search_type=search_type,
                        resolved_type=resolved,
                        category=category,
                        requested=requested,
                        results=results,
                        cost_micros=cost,
                        cost_source=source,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        outcome=outcome,
                        error=error[:ERROR_CHARS],
                        request_id=request_id,
                    )
                )

    def search(
        self,
        query: str,
        *,
        count: int = 6,
        search_type: str = "auto",
        category: str | None = None,
        domains: list[str] | None = None,
        since: date | None = None,
        until: date | None = None,
        passages: bool = True,
        timeout: float | None = None,
    ) -> ExaResult:
        if search_type not in TYPES:
            raise ValueError(f"unknown Exa search type {search_type!r}")
        decision = egress.check(query, destination=SEARCH_DESTINATION, public=True)
        if not decision.allowed:
            if self._recorder is not None:
                self._recorder(
                    ExaCall(
                        "search",
                        "",
                        search_type,
                        "",
                        category or "",
                        count,
                        0,
                        None,
                        "none",
                        0,
                        "rejected",
                        f"query held before sending ({decision.reason})",
                        "",
                    )
                )
            raise ExaError(f"query not sent to Exa ({decision.reason})")
        body: dict[str, Any] = {
            "query": decision.query,
            "type": search_type,
            "numResults": int(count),
            "moderation": True,
        }
        if passages:
            body["contents"] = {"highlights": {"maxCharacters": 2000}}
        if domains:
            body["includeDomains"] = list(domains)
        if since is not None:
            body["startPublishedDate"] = f"{since.isoformat()}T00:00:00.000Z"
        if until is not None:
            body["endPublishedDate"] = f"{until.isoformat()}T23:59:59.999Z"
        if category:
            body["category"] = category
        if self._user:
            body["userIdentifier"] = self._user

        def shape(payload: dict[str, Any]) -> tuple[Any, int, int | None, str, str]:
            hits = parse_results(payload, count)
            cost = _micros(payload)
            request_id = str(payload.get("requestId") or "")
            resolved = str(payload.get("resolvedSearchType") or "")
            if cost is None:
                cost_value: int | None = estimate_micros(search_type, count)
            else:
                cost_value = cost
            result = ExaResult(hits, cost_value, request_id, resolved)
            return result, len(hits), cost, request_id, resolved

        return self._run(
            destination=SEARCH_DESTINATION,
            endpoint="search",
            subject=decision.query,
            method="POST",
            url=f"{self._endpoint}/search",
            body=body,
            timeout=timeout,
            search_type=search_type,
            category=category or "",
            requested=int(count),
            shape=shape,
        )

    def _websets_get(
        self, endpoint: str, subject: str, url: str, timeout: float | None, requested: int = 0
    ) -> dict[str, Any]:
        def shape(payload: dict[str, Any]) -> tuple[Any, int, int | None, str, str]:
            data = payload.get("data")
            count = len(data) if isinstance(data, list) else (0 if requested else 1)
            return payload, count, _micros(payload), "", ""

        return self._run(
            destination=WEBSETS_DESTINATION,
            endpoint=endpoint,
            subject=subject,
            method="GET",
            url=url,
            body=None,
            timeout=timeout,
            requested=requested,
            shape=shape,
        )

    def webset(self, webset_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        return self._websets_get(
            "websets.get", webset_id, f"{self._websets}/{_segment(webset_id)}", timeout
        )

    def webset_items(
        self,
        webset_id: str,
        *,
        cursor: str | None = None,
        limit: int = 100,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": int(limit)}
        if cursor:
            params["cursor"] = cursor
        url = f"{self._websets}/{_segment(webset_id)}/items?{urlencode(params)}"
        return self._websets_get("websets.items", webset_id, url, timeout, int(limit))

    def ping(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self._websets_get("websets.list", "", f"{self._websets}?limit=1", timeout, 1)


def _segment(value: str) -> str:
    text = str(value or "").strip()
    if not text or not all(ch.isalnum() or ch in "-_" for ch in text):
        raise ValueError("a Webset id holds only letters, digits, '-' and '_'")
    return text


def page_of(hit: SearchHit) -> Page | None:
    passage = getattr(hit, "passage", "")
    if not passage:
        return None
    return Page(url=hit.url, title=hit.title, text=passage, read_at=time.time(), requested="exa")


class ExaSearch:
    name = "exa"

    def __init__(
        self,
        client: ExaClient,
        *,
        search_type: str = "auto",
        passages: bool = True,
        guard: Callable[[str, int], str | None] | None = None,
        over_cap_final: bool = False,
        timeout: float = 15.0,
    ) -> None:
        self._client = client
        self._type = search_type
        self._passages = passages
        self._guard = guard
        self._final = over_cap_final
        self._timeout = float(timeout)
        self.last_cost_micros: int | None = None

    def search(
        self,
        query: str,
        count: int = 6,
        *,
        time_range: str | None = None,
        since: date | None = None,
        until: date | None = None,
        domains: list[str] | None = None,
        category: str | None = None,
    ) -> list[SearchHit]:
        self.last_cost_micros = None
        reason = self._guard(self._type, int(count)) if self._guard is not None else None
        if reason:
            decision = egress.check(query, destination=SEARCH_DESTINATION, public=True)
            self._client.record(
                ExaCall(
                    "search",
                    decision.query if decision.allowed else "",
                    self._type,
                    "",
                    category or "",
                    int(count),
                    0,
                    None,
                    "none",
                    0,
                    "capped",
                    reason[:ERROR_CHARS],
                    "",
                )
            )
            raise ExaCapped(reason, final=self._final)
        result = self._client.search(
            query,
            count=count,
            search_type=self._type,
            category=category,
            domains=domains,
            since=since or since_for(time_range),
            until=until,
            passages=self._passages,
            timeout=self._timeout,
        )
        self.last_cost_micros = result.cost_micros
        if self._passages:
            return result.hits
        return [replace(hit, passage="") for hit in result.hits]
