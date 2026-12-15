"""The web-page connector: listed URLs, fetched and kept fresh per page.

Split out of ``connectors.py`` because it had grown its own concerns — which
listed URLs to take, how a served content type decides extraction, and a
per-URL revalidation schedule — and the module budget is right that they read
better as one unit of their own. ``connectors.py`` re-exports the public names.
"""

from __future__ import annotations

import hashlib
import mimetypes
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pheasant.config.schema import (
    DEFAULT_INCLUDES,
    PLACEHOLDER_SOURCE_PATH,
    SourceConfig,
    SourceConnectorSettings,
    SourceType,
)
from pheasant.ingestion.html_text import looks_like_script_shell
from pheasant.ingestion.pipeline import _match_any, utc_now, within_max_depth
from pheasant.persistence.state_store import StateStore
from pheasant.security.url_policy import require_public_urls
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
from pheasant.sync.web_discovery import PAGE_ATTEMPTS, Crawl, normalized
from pheasant.sync.web_pacing import HostPacer


def _url_relative_path(url: str, index: int, seed_count: int, adapter: SiteAdapter | None) -> str:
    """The path a listed URL is indexed under, before shared paths are told apart."""

    # An adapted page's format is known before it is fetched, so its
    # path says so (``….md``) and it chunks and renders as what it is.
    relative = _relative_url_path(
        url, index if index < seed_count else 0, adapter.suffix if adapter else None
    )
    if index >= seed_count:
        # A newly discovered alias cannot rename an already indexed page.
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
    """Where each listed URL of a collection that does not crawl will be indexed.

    The same names ``list_items`` gives, worked out without a request, so a
    caller that just added pages (web research keeping what an answer cited)
    can point at the documents before the sync that writes them has run.
    """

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
    """The connector settings a source registered at runtime starts with.

    Registering a *web collection* — from the UI's "Web pages" form or an
    agent's ``register_source`` — is itself the request to fetch those URLs,
    so it carries the experimental opt-in unless the caller set the flag
    either way. Without this the form saved a source whose first sync was
    refused, and the only fix was hand-writing connector JSON. Every other
    type is returned unchanged: its opt-in stays an explicit act.
    """

    settings = dict(connector or {})
    if source_type == "web_collection":
        settings.setdefault("allow_experimental", True)
    return settings


def _wall_clock() -> float:
    """Wall time, because a page's schedule has to survive a restart.

    A module function so a test can move time instead of sleeping.
    """

    return time.time()


#: A web page's first revalidation interval when its source sets no
#: ``sync.interval_seconds``. One hour: a page being actively edited shows up
#: within the hour, and one that is not backs off from there.
DEFAULT_WEB_REFRESH_SECONDS = 3600


class WebCollectionConnector(SourceConnector):
    connector_type = "web_collection"
    experimental = True
    #: Every configured URL is listed, due or not (freshness is decided at read
    #: time), so a URL taken out of ``urls`` is a page the source dropped.
    complete_listing = True

    def __init__(self, source: SourceConfig, state: StateStore):
        super().__init__(source, state)
        self._seen_validators: dict[str, dict[str, Any]] = {}
        self.revalidated = 0
        self.deferred = 0
        #: Pages read through a page renderer (`sync.fetch: rendered`), this sync.
        self.rendered = 0
        #: Pages whose server sent a JavaScript shell and no content, this sync.
        self.script_shells: list[str] = []
        #: What site adapters fetched once and share across pages, this sync.
        self._adapter_cache: dict[str, Any] = {}
        #: Each host's pace and this run's budget (`web_pacing`).
        self._pacer = HostPacer(source, self._robots_text)
        self._over_budget: set[str] = set()
        self._crawl: Crawl | None = None
        self._crawl_attempts: dict[str, float] = {}

    def begin_sync(self, mode: str = "incremental") -> None:
        super().begin_sync(mode)
        self._seen_validators = {}
        self.revalidated = 0
        self.deferred = 0
        self.rendered = 0
        self.script_shells = []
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
        # Validation lists and samples items without entering the engine's sync pass.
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
        for index, url in enumerate(urls):
            if not is_fetchable_url(url):
                # Drop it here rather than at read time, so one unfetchable
                # URL (a `file://` that would have read the host filesystem)
                # is a skipped item and not a failed sync for every other URL
                # in the collection.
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
                # Say so: the operator named this URL, and a page dropped
                # without a word reads as a page that was indexed and has
                # nothing in it.
                logger.warning(
                    "source %s: skipping %s - %s does not match the source's include patterns %s",
                    self.source.name,
                    url,
                    relative,
                    self.source.include,
                )
                continue
            items.append(_url_item(url, relative, adapter))
        # Most in need first: a page never read, then the one checked longest
        # ago. A run with a budget (`web_pacing`) then always moves the
        # collection forward rather than re-reading its first pages forever.
        # Paths were named before this, so the order renames nothing.
        ordered = sorted(_distinct_paths(items), key=self._last_checked)
        due = [item.uri for item in ordered if self._due(self._cached_validators(item.uri))]
        if self._crawl is not None and self.sync_mode != "full":
            self._over_budget = set(due[PAGE_ATTEMPTS:]) | self._pacer.plan(due[:PAGE_ATTEMPTS])
        elif self._crawl is None:
            self._over_budget = self._pacer.plan(due)
        return ordered

    def _last_checked(self, item: ConnectorItem) -> float:
        checked = self._cached_validators(item.uri).get("checked_at")
        if self._crawl is not None:
            return max(float(checked or -1), self._crawl.attempts.get(item.uri, -1))
        return float(checked) if isinstance(checked, int | float) else -1.0

    def _allows_url(self, relative: str) -> bool:
        """Depth and excludes always apply; ``include`` only when it was chosen.

        The stock ``include`` is code, Markdown and config globs - written for
        a folder walk, where it decides which files to take. A web collection
        has no walk: every URL was listed on purpose, so filtering the list
        through those globs silently dropped every ``.html`` (and ``.pdf``)
        URL while an extensionless one slipped through as ``.txt``. An
        ``include`` the operator actually set still applies.
        """

        if list(self.source.include) != list(DEFAULT_INCLUDES):
            return self._allows_relative_path(relative)
        if not within_max_depth(relative, self.source.max_depth):
            return False
        return not _match_any(relative, self.source.exclude)

    # -- freshness ---------------------------------------------------------
    #
    # The scheduler beat (`sync.scheduler.interval_seconds`, 15 minutes by
    # default) is the same for every source, and a web page is somebody
    # else's server: asking every listed URL on every beat is 96 requests a
    # day per page, most of them for pages that change monthly. So each URL
    # carries its own schedule in the checkpoint. It is checked when it is
    # due and not before; each check that finds it unchanged doubles the wait,
    # up to `connector.max_refresh_seconds`; a change resets it to the minimum,
    # so a page that is being edited is watched closely and one that is not
    # costs a request every few days. A `max-age` the server sends is honoured
    # as a floor. `full` ignores the schedule — it is the "check everything
    # now" switch — and a URL with no history is fetched immediately.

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
            # Written before schedules existed: no evidence of when it was
            # last looked at, so look now and start its schedule.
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
        cached = self._cached_validators(item.uri)
        if not self._due(cached):
            # Not due: no request at all. The engine keeps the artifact it
            # already holds, exactly as it does for a 304.
            self._seen_validators[item.uri] = cached
            self.deferred += 1
            raise ItemNotModified(f"not due for revalidation: {item.uri}")
        if item.uri in self._over_budget:
            # Past this run's budget for a paced site: left as it is and due
            # on the next run, exactly like a page that is not due yet.
            self._seen_validators[item.uri] = cached
            self.deferred += 1
            raise ItemNotModified(f"deferred to the next run (crawl budget): {item.uri}")
        self.revalidated += 1
        adapter = self._adapter(item.uri)
        if self._crawl is not None:
            self._crawl_attempts[item.uri] = _wall_clock()
            response = self._crawl.fetch(
                item.uri,
                self._pacer,
                etag=cached.get("etag"),
                last_modified=cached.get("last_modified"),
            )
        else:
            self._pacer.admit(item.uri)
            if adapter is not None:
                response = adapter.fetch(item.uri, self._fetch, self._adapter_cache)
            else:
                response = _urlopen(
                    item.uri,
                    headers=source_request_headers(self.source),
                    timeout=self.source.connector.request_timeout_seconds,
                    etag=cached.get("etag"),
                    last_modified=cached.get("last_modified"),
                )
        if response.get("not_modified"):
            # Carry validators forward so the next sync stays conditional.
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
        if adapter is None and _served_html(response) and looks_like_script_shell(content):
            # Indexed anyway -- it is what the server sent -- but said, so a
            # page that holds "please enable JavaScript" is not mistaken for
            # one that was read.
            self.script_shells.append(item.uri)
            logger.warning(
                "source %s: %s is a JavaScript application shell - its server sent no "
                "page content, and pheasant does not run page scripts. Index the "
                "site's documentation source or API instead.",
                self.source.name,
                item.uri,
            )
        digest = hashlib.sha256(content).hexdigest()
        changed = cached.get("sha256") != digest
        self._seen_validators[item.uri] = {
            "etag": response.get("etag"),
            "last_modified": response["last_modified"],
            "sha256": digest,
            **self._schedule(
                cached, changed=changed, max_age=_max_age(response.get("headers") or {})
            ),
            # For the Syncs page's document ledger: what the server said last,
            # and when the content last changed.
            "status": 200,
            "changed_at": _wall_clock() if changed else cached.get("changed_at"),
        }
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type=response["mime_type"] or item.mime_type,
            size_bytes=len(content),
            sha256=digest,
            mtime=response["last_modified"],
            metadata={
                "url": item.uri,
                "headers": response["headers"],
                **({"adapter": adapter.name, "api_url": response["api_url"]} if adapter else {}),
            },
        )

    def _rendered(self, url: str) -> dict[str, Any] | None:
        """``url`` run by a page renderer when this source asks for one.

        Only for ``sync.fetch: rendered``, only for a page the server sent as
        a script shell, and only through an extension's renderer, which runs
        the page in its own container: nothing here executes page scripts. A
        result for another address, or a renderer that fails, leaves the
        shell the server sent, said as it always was.
        """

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
        """An unconditional GET with this source's headers and timeout, for adapters."""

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
            entry = self._seen_validators.get(item.uri) or previous.get(item.uri)
            if entry:
                validators[item.uri] = entry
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
                **({"crawl": self._crawl.checkpoint()} if self._crawl else {}),
            },
            {
                "item_count": len(items),
                "urls": urls,
                "listed_at": utc_now(),
                # What this pass cost the sites it lists: requests made, and
                # URLs left alone because they were not due.
                "revalidated": self.revalidated,
                "deferred": self.deferred,
                # Pages whose server sent only a JavaScript shell.
                "script_shells": list(self.script_shells),
                **({"crawl_discovered": len(self._crawl.pages)} if self._crawl else {}),
                # Each site's pace and what this run asked of it (`web_pacing`).
                **self._pacer.report(),
            },
        )

    def partial_checkpoint_from_items(
        self,
        items: list[ConnectorItem],
        processed: set[str],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Keep what a cancelled pass learned about the pages it finished.

        Only those: the engine reads ahead of what it commits, so a page can
        have been fetched -- and its validators and schedule updated here --
        without its new text ever reaching the index. Saving that entry would
        mark the page "checked, not due" and the next incremental sync would
        never read it again. Every other URL keeps the entry the previous
        checkpoint had, so the next pass is exactly as conditional as this one
        would have been.
        """

        finished = {
            item.uri: self._seen_validators[item.uri]
            for item in items
            if item.identity in processed and item.uri in self._seen_validators
        }
        saved, self._seen_validators = self._seen_validators, finished
        try:
            return self.checkpoint_from_items(items)
        finally:
            self._seen_validators = saved

    def _cached_validators(self, url: str) -> dict[str, Any]:
        validators = (self._previous_cursor or {}).get("validators") or {}
        cached = validators.get(url)
        return cached if isinstance(cached, dict) else {}


def _served_html(response: dict[str, Any]) -> bool:
    mime = str(response.get("mime_type") or "").split(";", 1)[0].strip().lower()
    return mime in {"text/html", "application/xhtml+xml"}


def _max_age(headers: dict[str, Any]) -> float | None:
    """``Cache-Control: max-age`` in seconds, or ``None``; ``no-cache`` means 0."""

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
    """A web collection an agent asked for, or a ``ValueError`` saying why not.

    Each refusal is a ``ValueError`` so the MCP boundary forwards its text; a
    ``ConnectorUnavailable`` there reads as a bare "Error executing tool".
    """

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
    """Give every URL its own path, changing only the paths two URLs share.

    A page's path is its artifact id and the prefix of its chunk ids, so two
    URLs on one path are one artifact rewritten by each in turn: its text flips
    between two pages on every sync, and a ``full`` sync -- which inserts into
    a source it has just emptied -- fails on the duplicate chunk id. Two URLs
    meet on one path in two ways, both found in one boomi.com sitemap: a page
    listed with and without its trailing slash, and titles in a script the path
    sanitiser reduces to ``_`` (three Japanese titles all became ``item.txt``).

    Each URL on a shared path gets ``-<8 hex of its own URL's sha256>`` before
    the suffix. Every other path is unchanged, so no stored id moves except the
    ones that never named one page; the old shared artifact is not in the
    listing any more and the next sync removes it (``complete_listing``).
    Deterministic and order-free: the suffix depends on the URL alone, never on
    which of the two was listed first.
    """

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
