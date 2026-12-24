from __future__ import annotations

import hashlib
import mimetypes
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlparse

from pheasant.config.schema import (
    DEFAULT_INCLUDES,
    PLACEHOLDER_SOURCE_PATH,
    SourceConfig,
    SourceConnectorSettings,
    SourceType,
)
from pheasant.ingestion.html_text import looks_like_script_shell, looks_like_sign_in
from pheasant.ingestion.pipeline import _match_any, utc_now, within_max_depth
from pheasant.persistence import rescued_pages
from pheasant.persistence.state_store import StateStore
from pheasant.security.url_policy import require_public_urls
from pheasant.sync import web_bundles
from pheasant.sync.connectors import (
    FETCHABLE_SCHEMES,
    ConnectorItem,
    ConnectorPayload,
    ConnectorUnavailable,
    ItemNotModified,
    SourceConnector,
    _relative_url_path,
    _urlopen,
    is_fetchable_url,
    logger,
    require_fetchable_url,
    source_request_headers,
)
from pheasant.sync.web_adapters import SiteAdapter, adapter_for
from pheasant.sync.web_bundles import served_html as _served_html
from pheasant.sync.web_discovery import PAGE_ATTEMPTS, Crawl, normalized
from pheasant.sync.web_pacing import HostPacer


def _url_relative_path(url: str, index: int, seed_count: int, adapter: SiteAdapter | None) -> str:
    relative = _relative_url_path(
        url, index if index < seed_count else 0, adapter.suffix if adapter else None
    )
    if index >= seed_count:
        path = Path(relative)
        digest = hashlib.sha256(url.encode()).hexdigest()[:16]
        relative = path.with_name(f"{path.stem[:100]}-{digest}{path.suffix}").as_posix()
    return relative


def _url_item(url: str, relative: str, adapter: SiteAdapter | None) -> ConnectorItem:
    return ConnectorItem(
        identity=f"web:{url}",
        relative_path=relative,
        uri=url,
        mime_type=adapter.mime_type if adapter else mimetypes.guess_type(urlparse(url).path)[0],
        metadata={"url": url, **({"adapter": adapter.name} if adapter else {})},
    )


def seed_paths(source: SourceConfig) -> dict[str, str]:
    if source.connector.crawl:
        return {}
    urls = list(dict.fromkeys(source.urls))
    items = []
    for index, url in enumerate(urls):
        if not is_fetchable_url(url):
            continue
        adapter = adapter_for(url) if source.connector.site_adapters else None
        items.append(_url_item(url, _url_relative_path(url, index, len(urls), adapter), adapter))
    return {item.uri: item.relative_path for item in _distinct_paths(items)}


def registration_connector(source_type: str, connector: dict[str, Any] | None) -> dict[str, Any]:
    settings = dict(connector or {})
    if source_type == "web_collection":
        settings.setdefault("allow_experimental", True)
    return settings


class SignInRequired(RuntimeError):
    code = 401


RESCUE_REASONS = ("http_401", "http_403", "sign_in_page", "script_shell")


def _wall_clock() -> float:
    return time.time()


DEFAULT_WEB_REFRESH_SECONDS = 3600


class WebCollectionConnector(SourceConnector):
    connector_type = "web_collection"
    experimental = True
    complete_listing = True

    @classmethod
    def is_public_page(cls, relative_path: str) -> bool:
        return True

    def __init__(self, source: SourceConfig, state: StateStore):
        super().__init__(source, state)
        self._seen_validators: dict[str, dict[str, Any]] = {}
        self.revalidated = 0
        self.deferred = 0
        self.rendered = 0
        self.script_shells: list[str] = []
        self.rescue_reasons: dict[str, str] = {}
        self.rescued = 0
        self._rescued: dict[str, rescued_pages.RescuedPage] | None = None
        self._adapter_cache: dict[str, Any] = {}
        self._pacer = HostPacer(source, self._robots_text)
        self._over_budget: set[str] = set()
        self._crawl: Crawl | None = None
        self._crawl_attempts: dict[str, float] = {}
        self._bundles = web_bundles.Bundles(self)
        self._unfinished: set[str] = set()

    def begin_sync(self, mode: str = "incremental") -> None:
        super().begin_sync(mode)
        self._seen_validators = {}
        self.revalidated = 0
        self.deferred = 0
        self.rendered = 0
        self.script_shells = []
        self.rescue_reasons = {}
        self.rescued = 0
        self._rescued = None
        self._adapter_cache = {}
        self._crawl = None
        self._over_budget = set()
        self._crawl_attempts = {}
        if self.source.connector.crawl:
            settings = self.source.connector
            if settings.headers or settings.connection:
                raise ConnectorUnavailable("Web crawl requires an unauthenticated web collection")
            self._crawl = Crawl(
                self.source.urls,
                settings,
                ((self.get_checkpoint() or {}).get("cursor") or {}).get("crawl"),
            )
        known = (self._previous_cursor or {}).get("robots") if mode == "incremental" else None
        self._pacer = HostPacer(self.source, self._robots_text, known=known)

    def _robots_text(self, url: str) -> str | None:
        if self._crawl is not None:
            return self._crawl.robots_text(url)
        response = _urlopen(
            url,
            headers=self.source.connector.headers,
            timeout=self.source.connector.request_timeout_seconds,
        )
        return bytes(response.get("content") or b"").decode("utf-8", "replace")

    def _adapter(self, url: str) -> SiteAdapter | None:
        return adapter_for(url) if self.source.connector.site_adapters and not self._crawl else None

    def list_items(self) -> list[ConnectorItem]:
        if self.source.connector.crawl and self._crawl is None:
            self.begin_sync("validate_only")
        github_tree_urls = [
            url
            for url in self.source.urls
            if (urlparse(url).hostname or "").lower().removeprefix("www.") == "github.com"
            and "/tree/" in urlparse(url).path
        ]
        if github_tree_urls:
            raise ConnectorUnavailable(
                f"source {self.source.name} was registered as a web collection, but its URL is "
                "a GitHub repository path. Remove this source and add the GitHub /tree/ URL "
                "again so pheasant can clone the repository and index its subfolder."
            )
        self._require_experimental_enabled()
        urls = list(dict.fromkeys(self.source.urls))
        seed_count = len(urls)
        if self._crawl is not None:
            if self.sync_mode != "validate_only":
                self._crawl.inventory(self._pacer)
            urls.extend(sorted(self._crawl.pages, key=self._crawl.pages.__getitem__))
        items: list[ConnectorItem] = []
        bundled: list[ConnectorItem] = []
        self._bundles = web_bundles.Bundles(self)
        for index, url in enumerate(urls):
            if not is_fetchable_url(url):
                logger.warning(
                    "source %s: skipping non-fetchable URL %r (only %s are fetched)",
                    self.source.name,
                    url,
                    "/".join(sorted(FETCHABLE_SCHEMES)),
                )
                continue
            adapter = self._adapter(url)
            relative = _url_relative_path(url, index, seed_count, adapter)
            if not self._allows_url(relative):
                logger.warning(
                    "source %s: skipping %s - %s does not match the source's include patterns %s",
                    self.source.name,
                    url,
                    relative,
                    self.source.include,
                )
                continue
            item = _url_item(url, relative, adapter)
            if self._splits(url, adapter):
                bundled.extend(self._bundles.list(item))
                continue
            items.append(item)
        ordered = sorted(_distinct_paths(items), key=self._last_checked)
        due = [item.uri for item in ordered if self._due(self._cached_validators(item.uri))]
        if self._crawl is not None and self.sync_mode != "full":
            self._over_budget = set(due[PAGE_ATTEMPTS:]) | self._pacer.plan(due[:PAGE_ATTEMPTS])
        elif self._crawl is None:
            self._over_budget = self._pacer.plan(due)
        kept = [item for item in bundled if self._allows_page(item)]
        return [*kept, *ordered] if kept else ordered

    def _splits(self, url: str, adapter: SiteAdapter | None) -> bool:
        return (
            self._crawl is None
            and adapter is None
            and self.sync_mode in {"incremental", "full", "repair"}
            and web_bundles.is_bundle(url)
            and url not in self._rescued_pages()
        )

    def _allows_page(self, item: ConnectorItem) -> bool:
        return "bundle" not in item.metadata or not _match_any(
            item.relative_path, self.source.exclude
        )

    def _fetch_page(self, url: str, cached: dict[str, Any]) -> dict[str, Any]:
        self._pacer.admit(url)
        try:
            return _urlopen(
                url,
                headers=source_request_headers(self.source),
                timeout=self.source.connector.request_timeout_seconds,
                etag=cached.get("etag"),
                last_modified=cached.get("last_modified"),
            )
        except HTTPError as exc:
            if exc.code in (401, 403):
                self.rescue_reasons[url] = f"http_{exc.code}"
            raise

    def _entry(self, cached: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
        digest = hashlib.sha256(response["content"]).hexdigest()
        changed = cached.get("sha256") != digest
        return {
            "etag": response.get("etag"),
            "last_modified": response["last_modified"],
            "sha256": digest,
            **self._schedule(
                cached, changed=changed, max_age=_max_age(response.get("headers") or {})
            ),
            "status": 200,
            "changed_at": _wall_clock() if changed else cached.get("changed_at"),
        }

    def _last_checked(self, item: ConnectorItem) -> float:
        checked = self._cached_validators(item.uri).get("checked_at")
        if self._crawl is not None:
            return max(float(checked or -1), self._crawl.attempts.get(item.uri, -1))
        return float(checked) if isinstance(checked, int | float) else -1.0

    def _allows_url(self, relative: str) -> bool:
        if list(self.source.include) != list(DEFAULT_INCLUDES):
            return self._allows_relative_path(relative)
        if not within_max_depth(relative, self.source.max_depth):
            return False
        return not _match_any(relative, self.source.exclude)

    def _min_refresh(self) -> float:
        configured = self.source.sync.interval_seconds
        return float(DEFAULT_WEB_REFRESH_SECONDS if configured is None else configured)

    def _max_refresh(self) -> float:
        return max(float(self.source.connector.max_refresh_seconds), self._min_refresh())

    def _due(self, cached: dict[str, Any]) -> bool:
        if self.sync_mode != "incremental" or self._min_refresh() <= 0:
            return True
        checked_at = cached.get("checked_at")
        if not isinstance(checked_at, int | float):
            return True
        interval = cached.get("interval") or self._min_refresh()
        return _wall_clock() >= float(checked_at) + float(interval)

    def _schedule(
        self, cached: dict[str, Any], *, changed: bool, max_age: float | None
    ) -> dict[str, Any]:
        low, high = self._min_refresh(), self._max_refresh()
        previous = float(cached.get("interval") or low)
        interval = low if changed else min(previous * 2, high)
        if max_age is not None:
            interval = max(interval, min(max_age, high))
        return {"checked_at": _wall_clock(), "interval": max(low, interval)}

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        self._require_experimental_enabled()
        if "bundle" in item.metadata:
            return self._bundles.read(item)
        whole = self._bundles.whole(item.uri)
        cached = self._cached_validators(item.uri)
        rescued = self._rescued_pages().get(item.uri)
        if rescued is not None:
            return self._rescued_payload(item, rescued, cached)
        if whole is None and not self._due(cached):
            self._seen_validators[item.uri] = cached
            self.deferred += 1
            raise ItemNotModified(f"not due for revalidation: {item.uri}")
        if whole is None and item.uri in self._over_budget:
            self._seen_validators[item.uri] = cached
            self.deferred += 1
            raise ItemNotModified(f"deferred to the next run (crawl budget): {item.uri}")
        self.revalidated += whole is None
        adapter = self._adapter(item.uri)
        if whole is not None:
            response = whole
        elif self._crawl is not None:
            self._crawl_attempts[item.uri] = _wall_clock()
            response = self._crawl.fetch(
                item.uri,
                self._pacer,
                etag=cached.get("etag"),
                last_modified=cached.get("last_modified"),
            )
        else:
            if adapter is not None:
                self._pacer.admit(item.uri)
                response = adapter.fetch(item.uri, self._fetch, self._adapter_cache)
            else:
                response = self._fetch_page(item.uri, cached)
        if response.get("not_modified"):
            self._seen_validators[item.uri] = {
                **cached,
                **self._schedule(cached, changed=False, max_age=None),
                "status": 304,
            }
            raise ItemNotModified(f"not modified (HTTP 304): {item.uri}")
        content = response["content"]
        if self._crawl is not None and _served_html(response):
            self._crawl.discover(normalized(item.uri), response["url"], content)
        if adapter is None and _served_html(response) and looks_like_script_shell(content):
            rendered = self._rendered(item.uri)
            if rendered is not None:
                response = {**response, **rendered}
                content = response["content"]
        if adapter is None and _served_html(response) and looks_like_sign_in(content):
            self.rescue_reasons[item.uri] = "sign_in_page"
            raise SignInRequired(f"the server answered with a sign-in page: {item.uri}")
        if adapter is None and _served_html(response) and looks_like_script_shell(content):
            self.script_shells.append(item.uri)
            self.rescue_reasons[item.uri] = "script_shell"
            logger.warning(
                "source %s: %s is a JavaScript application shell - its server sent no "
                "page content, and pheasant does not run page scripts. Index the "
                "site's documentation source or API instead.",
                self.source.name,
                item.uri,
            )
        entry = self._entry(cached, {**response, "content": content})
        self._seen_validators[item.uri] = entry
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type=response["mime_type"] or item.mime_type,
            size_bytes=len(content),
            sha256=entry["sha256"],
            mtime=response["last_modified"],
            metadata={
                "url": item.uri,
                "headers": response["headers"],
                **({"adapter": adapter.name, "api_url": response["api_url"]} if adapter else {}),
            },
        )

    def _rescued_pages(self) -> dict[str, rescued_pages.RescuedPage]:
        if self._rescued is None:
            try:
                self._rescued = rescued_pages.for_source(self.state, self.source.name)
            except Exception as exc:  # noqa: BLE001 - the live site is still read
                logger.warning("source %s: rescued pages unreadable: %s", self.source.name, exc)
                self._rescued = {}
        return self._rescued

    def _rescued_payload(
        self, item: ConnectorItem, page: rescued_pages.RescuedPage, cached: dict[str, Any]
    ) -> ConnectorPayload:
        changed = cached.get("sha256") != page.sha256
        self._seen_validators[item.uri] = {
            "etag": None,
            "last_modified": None,
            "sha256": page.sha256,
            **self._schedule(cached, changed=changed, max_age=None),
            "status": "rescued",
            "rescued_job": page.job_id,
            "changed_at": _wall_clock() if changed else cached.get("changed_at"),
        }
        self.rescued += 1
        return ConnectorPayload(
            item=item,
            content=page.content,
            mime_type=page.mime_type,
            size_bytes=len(page.content),
            sha256=page.sha256,
            mtime=None,
            metadata={"url": item.uri, "rescued_job": page.job_id},
        )

    def rescue_details(self, items: list[ConnectorItem]) -> dict[str, Any]:
        if not self.rescue_reasons:
            return {}
        paths = {item.uri: item.relative_path for item in items}
        return {
            "rescue_reasons": [
                [paths.get(url, url), url, reason] for url, reason in self.rescue_reasons.items()
            ]
        }

    def _rendered(self, url: str) -> dict[str, Any] | None:
        if getattr(self.source.sync, "fetch", "direct") != "rendered":
            return None
        from pheasant.extensions import page_renderer

        render = page_renderer()
        if render is None:
            return None
        try:
            final_url, content_type, html = render(url)
            require_fetchable_url(final_url)
        except Exception as exc:  # noqa: BLE001 - the fetched page stands
            logger.warning("source %s: rendering %s failed: %s", self.source.name, url, exc)
            return None
        if urlparse(final_url).hostname != urlparse(url).hostname:
            return None
        self.rendered += 1
        return {
            "content": html.encode("utf-8"),
            "mime_type": (content_type or "text/html").split(";")[0].strip() or "text/html",
            "url": final_url,
        }

    def _fetch(self, url: str) -> dict[str, Any]:
        return _urlopen(
            url,
            headers=source_request_headers(self.source),
            timeout=self.source.connector.request_timeout_seconds,
        )

    def checkpoint_from_items(
        self,
        items: list[ConnectorItem],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        urls = [item.uri for item in items]
        previous = (self._previous_cursor or {}).get("validators") or {}
        validators: dict[str, dict[str, Any]] = {}
        for item in items:
            if "bundle" in item.metadata:
                continue
            entry = self._seen_validators.get(item.uri) or previous.get(item.uri)
            if entry:
                validators[item.uri] = entry
        bundles, bundle_validators = self._bundles.checkpoint(self._unfinished)
        validators.update(bundle_validators)
        if self._crawl is not None:
            prior = self._crawl.attempts
            self._crawl.attempts = {
                url: self._crawl_attempts.get(url, prior.get(url))
                for url in urls
                if url in self._crawl_attempts or url in prior
            }
        return (
            {
                "item_count": len(items),
                "last_url": urls[-1] if urls else None,
                "validators": validators,
                "robots": self._pacer.robots_state(),
                **({"bundles": bundles} if bundles else {}),
                **({"crawl": self._crawl.checkpoint()} if self._crawl else {}),
            },
            {
                "item_count": len(items),
                "urls": urls,
                "listed_at": utc_now(),
                "revalidated": self.revalidated,
                "deferred": self.deferred,
                "script_shells": list(self.script_shells),
                **({"rescued": self.rescued} if self.rescued else {}),
                **({"crawl_discovered": len(self._crawl.pages)} if self._crawl else {}),
                **self._pacer.report(),
            },
        )

    def partial_checkpoint_from_items(
        self,
        items: list[ConnectorItem],
        processed: set[str],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        finished = {
            item.uri: self._seen_validators[item.uri]
            for item in items
            if item.identity in processed and item.uri in self._seen_validators
        }
        saved, self._seen_validators = self._seen_validators, finished
        self._unfinished = {
            item.metadata["bundle"]
            for item in items
            if "bundle" in item.metadata and item.identity not in processed
        }
        try:
            return self.checkpoint_from_items(items)
        finally:
            self._seen_validators = saved
            self._unfinished = set()

    def _cached_validators(self, url: str) -> dict[str, Any]:
        validators = (self._previous_cursor or {}).get("validators") or {}
        cached = validators.get(url)
        return cached if isinstance(cached, dict) else {}


def _max_age(headers: dict[str, Any]) -> float | None:
    value = next((str(v) for k, v in headers.items() if str(k).lower() == "cache-control"), "")
    directives = [part.strip().lower() for part in value.split(",")]
    if any(d in {"no-cache", "no-store"} for d in directives):
        return 0.0
    for directive in directives:
        if directive.startswith("max-age="):
            try:
                return max(0.0, float(directive.split("=", 1)[1]))
            except ValueError:
                return None
    return None


def web_source_for_agent(
    *,
    name: str,
    urls: list[str],
    path: str,
    allow_private: bool,
) -> SourceConfig:
    if not urls:
        raise ValueError("a web_collection source needs at least one URL in `urls`")
    for url in urls:
        try:
            require_fetchable_url(url)
        except ConnectorUnavailable as exc:
            raise ValueError(str(exc)) from exc
    if not allow_private:
        require_public_urls(urls)
    return SourceConfig(
        name=name,
        type=SourceType.web_collection,
        path=Path(path.strip() or PLACEHOLDER_SOURCE_PATH),
        urls=urls,
        connector=SourceConnectorSettings(**registration_connector("web_collection", None)),
    )


def _distinct_paths(items: list[ConnectorItem]) -> list[ConnectorItem]:
    shared = {path for path, n in Counter(item.relative_path for item in items).items() if n > 1}
    if not shared:
        return items
    distinct: list[ConnectorItem] = []
    for item in items:
        if item.relative_path in shared:
            digest = hashlib.sha256(item.uri.encode("utf-8")).hexdigest()[:8]
            path = Path(item.relative_path)
            relative = path.with_name(f"{path.stem}-{digest}{path.suffix}").as_posix()
            item = replace(item, relative_path=relative)
        distinct.append(item)
    return distinct
