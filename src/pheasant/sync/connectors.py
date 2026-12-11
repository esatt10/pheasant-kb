from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

from pheasant.config.schema import PheasantConfig, SourceConfig
from pheasant.ingestion.media import MediaStore
from pheasant.ingestion.pipeline import _match_any, utc_now, within_max_depth
from pheasant.ingestion.walk import WalkBudget, walk_source
from pheasant.persistence.state_store import StateStore

logger = logging.getLogger(__name__)


class ConnectorUnavailable(RuntimeError):
    """Raised when a connector is configured but cannot run in this environment."""


class ItemNotModified(RuntimeError):
    """Raised by ``read_item`` when validators report an unchanged remote item.

    The sync engine treats this as a skip: no body was transferred, the
    persisted artifact stays untouched (Synapse step 21.3).
    """


@dataclass(frozen=True)
class ConnectorItem:
    identity: str
    relative_path: str
    uri: str
    mime_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    mtime: str | None = None
    etag: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConnectorPayload:
    item: ConnectorItem
    content: bytes
    mime_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    mtime: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # An installed connector that has already isolated and parsed a publisher's
    # page may supply index text separately from the bytes used by the viewer.
    normalized_text: str | None = None


@dataclass(frozen=True)
class ConnectorHealth:
    ok: bool
    status: str
    item_count: int
    checked_items: int
    errors: list[str] = field(default_factory=list)
    checkpoint: dict[str, Any] | None = None


class SourceConnector(ABC):
    connector_type = "base"
    experimental = False
    #: ``list_items`` returns *everything* the source currently holds, so an
    #: item indexed before and absent now was deleted, and an incremental sync
    #: removes it. Off by default: a plugin that lists only what changed
    #: (a mailbox's new messages, a feed's latest page) would otherwise read as
    #: having deleted everything else. A connector opts in by saying so.
    complete_listing = False

    def __init__(self, source: SourceConfig, state: StateStore):
        self.source = source
        self.state = state
        self.media_store: MediaStore | None = None
        self.region_config: PheasantConfig | None = None
        self.sync_mode: str | None = None
        self.listing_progress: Callable[[str, int, int | None, str], None] | None = None
        #: The region's search over what is already indexed, set by the engine:
        #: a callable returning a ``HybridSearch`` (text and vector arms).
        self.region_searcher: Callable[[], Any] | None = None
        #: Set during a pass when some item can be finished only from what this
        #: pass commits (GTM describes a company from its indexed pages). The
        #: engine then runs one incremental pass more, and never chains them.
        self.follow_up = False
        #: True on the pass the engine ran because the previous one asked.
        self.following_up = False
        self._previous_cursor: dict[str, Any] | None = None
        self._previous_watermark: dict[str, Any] | None = None

    def begin_sync(self, mode: str = "incremental") -> None:
        """Prepare one sync pass: load the previous checkpoint (Synapse 21.3).

        Connectors only consult their checkpoint in ``incremental`` mode —
        ``full`` and ``repair`` always re-fetch. Checkpoints written before
        21.3 simply lack the newer cursor fields and degrade gracefully to
        "no validator cached", i.e. a normal fetch.
        """
        self.sync_mode = mode
        self.follow_up = False
        self._previous_cursor = None
        self._previous_watermark = None
        if mode != "incremental":
            return
        checkpoint = self.get_checkpoint()
        if checkpoint:
            self._previous_cursor = checkpoint.get("cursor") or {}
            self._previous_watermark = checkpoint.get("high_watermark") or {}

    @abstractmethod
    def list_items(self) -> list[ConnectorItem]:
        """Return source items that may be indexed."""

    @abstractmethod
    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        """Read one item payload."""

    def get_checkpoint(self) -> dict[str, Any] | None:
        return self.state.get_source_checkpoint(self.source.name)

    def set_checkpoint(
        self,
        cursor: dict[str, Any],
        high_watermark: dict[str, Any],
        status: str = "healthy",
    ) -> None:
        self.state.set_source_checkpoint(
            self.source.name,
            self.connector_type,
            cursor,
            high_watermark,
            utc_now(),
            status,
        )

    def resolve_identity(self, item: ConnectorItem) -> str:
        return item.identity

    def validate(self) -> ConnectorHealth:
        errors: list[str] = []
        try:
            items = self.list_items()
        except Exception as exc:
            return ConnectorHealth(
                ok=False,
                status="unhealthy",
                item_count=0,
                checked_items=0,
                errors=[str(exc)],
                checkpoint=self.get_checkpoint(),
            )
        checked = 0
        for item in items[:20]:
            try:
                self.read_item(item)
                checked += 1
            except Exception as exc:
                errors.append(f"{item.relative_path}: {exc}")
        return ConnectorHealth(
            ok=not errors,
            status="healthy" if not errors else "unhealthy",
            item_count=len(items),
            checked_items=checked,
            errors=errors,
            checkpoint=self.get_checkpoint(),
        )

    def checkpoint_from_items(
        self,
        items: list[ConnectorItem],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        identities = [item.identity for item in items]
        mtimes = [item.mtime for item in items if item.mtime]
        cursor = {
            "item_count": len(items),
            "last_identity": identities[-1] if identities else None,
        }
        high_watermark = {
            "item_count": len(items),
            "max_mtime": max(mtimes) if mtimes else None,
            "listed_at": utc_now(),
        }
        return cursor, high_watermark

    def partial_checkpoint_from_items(
        self,
        items: list[ConnectorItem],
        processed: set[str],
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """The checkpoint to keep after a pass that stopped part-way, or ``None``.

        ``processed`` holds the identities of the items the engine finished
        (committed or skipped); the rest of ``items`` were listed and never
        reached. ``None`` -- keep the previous checkpoint -- is the safe answer
        and the default: a connector whose checkpoint is a change token
        ("everything up to here was seen") would otherwise have every item the
        pass never reached skipped by each later incremental sync. A connector
        whose checkpoint is per item overrides this.
        """

        return None

    def _require_experimental_enabled(self) -> None:
        if self.experimental and not self.source.connector.allow_experimental:
            raise ConnectorUnavailable(
                f"{self.connector_type} connector for source {self.source.name} is experimental. "
                "Set sources[].connector.allow_experimental=true to enable it."
            )

    def _allows_relative_path(self, relative_path: str) -> bool:
        if not within_max_depth(relative_path, self.source.max_depth):
            return False
        if _match_any(relative_path, self.source.exclude):
            return False
        return not self.source.include or _match_any(relative_path, self.source.include)


class FilesystemConnector(SourceConnector):
    connector_type = "filesystem"
    complete_listing = True  # a walk of the whole tree, ZIP members included

    def list_items(self) -> list[ConnectorItem]:
        root = self.source.path
        if not root.exists():
            return []
        # Pruning, budgeted walk (see ingestion/walk.py). The previous
        # `rglob("*")` materialized the whole tree before applying excludes,
        # so excluding node_modules cost more than not excluding it — and a
        # source pointed at a home directory had no upper bound at all.
        from pheasant.ingestion.walk import SyncBudgetExceeded, budget_message

        budget = WalkBudget.from_settings(self.source.limits)
        # The include globs select members, not just the archive. Let the walk
        # discover archives (ZIP and tar) even when only inner extensions match.
        from pheasant.sync.zip_archive import ARCHIVE_GLOBS

        include = [*self.source.include, *ARCHIVE_GLOBS]
        report = walk_source(
            root,
            include=include,
            exclude=self.source.exclude,
            max_depth=self.source.max_depth,
            budget=budget,
            follow_symlinks=bool(getattr(self.source.limits, "follow_symlinks", False)),
        )
        if report.limit_hit:
            raise SyncBudgetExceeded(budget_message(self.source.name, report, budget), report)
        items: list[ConnectorItem] = []
        archives: list[dict[str, Any]] = []
        # What each archive turned into, for the sync's details (`sync_events`,
        # `describe_source`'s last_sync): the documents that appear cannot show
        # what did not, and a sync child's INFO lines reach no log.
        self.listing_details: dict[str, Any] = {}
        expanded_total = report.total_bytes
        for path in report.files:
            relative = path.relative_to(root if root.is_dir() else root.parent).as_posix()
            stat = path.stat()
            from pheasant.sync.zip_archive import archive_mime, is_archive

            if is_archive(path.name):
                from pheasant.sync.zip_archive import MAX_ARCHIVE_MEMBER_BYTES, ArchiveError, scan

                archive_selected = _match_any(
                    relative.lower(), [pattern.lower() for pattern in self.source.include]
                )
                try:
                    listing = scan(path)
                except ArchiveError as exc:
                    # The archive itself, listed so the sync names it unreadable
                    # with the reason; a damaged upload used to fail the listing.
                    logger.warning("%s: cannot list %s: %s", self.source.name, relative, exc)
                    items.append(
                        ConnectorItem(
                            identity=f"filesystem:{self.source.name}:{relative}",
                            relative_path=relative,
                            uri=_path_uri(path),
                            mime_type=archive_mime(path.name),
                            size_bytes=stat.st_size,
                            mtime=_timestamp(stat.st_mtime),
                            metadata={"path": str(path), "archive_error": str(exc)},
                        )
                    )
                    continue
                listed = 0
                for member_name, info in listing.members:
                    virtual = f"{relative}/{member_name}"
                    if not within_max_depth(virtual, self.source.max_depth):
                        continue
                    if _match_any(virtual, self.source.exclude) or _match_any(
                        member_name, self.source.exclude
                    ):
                        continue
                    # A nested archive that could not be opened is reported like the
                    # archive it is in, which the walk finds whatever `include`
                    # says: its members are unknown, so no pattern can rule on it.
                    if (
                        self.source.include
                        and not info.error
                        and not (
                            archive_selected
                            or _match_any(virtual, self.source.include)
                            or _match_any(member_name, self.source.include)
                        )
                    ):
                        continue
                    if info.error:
                        listed += 1
                        items.append(
                            ConnectorItem(
                                identity=f"filesystem:{self.source.name}:{virtual}",
                                relative_path=virtual,
                                uri=f"{_path_uri(path)}#{quote(member_name, safe='/')}",
                                mime_type=archive_mime(member_name),
                                size_bytes=info.file_size,
                                mtime=_timestamp(stat.st_mtime),
                                metadata={"archive_path": str(path), "archive_error": info.error},
                            )
                        )
                        continue
                    max_bytes = min(
                        budget.max_file_size_bytes or MAX_ARCHIVE_MEMBER_BYTES,
                        MAX_ARCHIVE_MEMBER_BYTES,
                    )
                    if info.file_size > max_bytes:
                        report.oversized.append((virtual, info.file_size))
                        continue
                    if budget.max_files is not None and len(items) >= budget.max_files:
                        report.limit_hit = "max_files"
                        raise SyncBudgetExceeded(
                            budget_message(self.source.name, report, budget), report
                        )
                    if (
                        budget.max_total_bytes is not None
                        and expanded_total + info.file_size > budget.max_total_bytes
                    ):
                        report.limit_hit = "max_total_mb"
                        report.total_bytes = expanded_total
                        raise SyncBudgetExceeded(
                            budget_message(self.source.name, report, budget), report
                        )
                    expanded_total += info.file_size
                    metadata = {
                        "archive_path": str(path),
                        "archive_member": member_name,
                        "archive_entry_name": info.filename,
                    }
                    listed += 1
                    items.append(
                        ConnectorItem(
                            identity=f"filesystem:{self.source.name}:{virtual}",
                            relative_path=virtual,
                            uri=f"{_path_uri(path)}#{quote(member_name, safe='/')}",
                            mime_type=mimetypes.guess_type(member_name)[0],
                            size_bytes=info.file_size,
                            mtime=_timestamp(stat.st_mtime),
                            metadata=metadata,
                        )
                    )
                archives.append(
                    {
                        "archive": relative,
                        "members": listed,
                        "nested_archives": listing.nested,
                        "could_not_open": [name for name, _ in listing.unreadable][:20],
                        "skipped_by_type": dict(listing.skipped.most_common(20)),
                    }
                )
                left_out = bool(listing.skipped or listing.unreadable)
                logger.log(
                    logging.WARNING if left_out else logging.INFO,
                    "%s: archive %s: %d member(s) listed, %d nested archive(s) opened, "
                    "%d could not be opened, skipped %s",
                    self.source.name,
                    relative,
                    listed,
                    listing.nested,
                    len(listing.unreadable),
                    dict(listing.skipped.most_common()) or "nothing",
                )
                continue
            if not self._allows_relative_path(relative):
                continue
            if budget.max_files is not None and len(items) >= budget.max_files:
                report.limit_hit = "max_files"
                raise SyncBudgetExceeded(budget_message(self.source.name, report, budget), report)
            items.append(
                ConnectorItem(
                    identity=f"filesystem:{self.source.name}:{relative}",
                    relative_path=relative,
                    uri=_path_uri(path),
                    mime_type=mimetypes.guess_type(path.name)[0],
                    size_bytes=stat.st_size,
                    mtime=_timestamp(stat.st_mtime),
                    metadata={"path": str(path)},
                )
            )
        if archives:
            self.listing_details = {"archives": archives[:50]}
        return items

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        if item.metadata.get("archive_error"):
            from pheasant.sync.zip_archive import ArchiveError

            raise ArchiveError(f"{item.relative_path}: {item.metadata['archive_error']}")
        if "archive_member" in item.metadata:
            from pheasant.sync.zip_archive import MAX_ARCHIVE_MEMBER_BYTES, read_member

            limit = WalkBudget.from_settings(self.source.limits).max_file_size_bytes
            content = read_member(
                Path(item.metadata["archive_path"]),
                item.metadata.get("archive_entry_name", item.metadata["archive_member"]),
                min(limit or MAX_ARCHIVE_MEMBER_BYTES, MAX_ARCHIVE_MEMBER_BYTES),
            )
            return ConnectorPayload(
                item=item,
                content=content,
                mime_type=item.mime_type,
                size_bytes=len(content),
                mtime=item.mtime,
            )
        path = Path(item.metadata["path"])
        content = path.read_bytes()
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type=item.mime_type,
            size_bytes=item.size_bytes,
            sha256=item.sha256,
            mtime=item.mtime,
            metadata={"path": str(path)},
        )

    def validate(self) -> ConnectorHealth:
        if not self.source.path.exists():
            return ConnectorHealth(
                ok=False,
                status="unhealthy",
                item_count=0,
                checked_items=0,
                errors=[f"path does not exist: {self.source.path}"],
                checkpoint=self.get_checkpoint(),
            )
        return super().validate()


class APIConnector(SourceConnector):
    connector_type = "api"
    experimental = True
    complete_listing = True  # one request for the whole item list

    def __init__(self, source: SourceConfig, state: StateStore):
        super().__init__(source, state)
        self._read_hashes: dict[str, str] = {}

    def begin_sync(self, mode: str = "incremental") -> None:
        super().begin_sync(mode)
        self._read_hashes = {}

    def list_items(self) -> list[ConnectorItem]:
        self._require_experimental_enabled()
        endpoint = self.source.connector.api_endpoint or (
            self.source.urls[0] if self.source.urls else None
        )
        if not endpoint:
            raise ConnectorUnavailable(
                f"api connector for source {self.source.name} requires "
                "connector.api_endpoint or urls[0]"
            )
        response = _urlopen(
            endpoint,
            headers=source_request_headers(self.source),
            timeout=self.source.connector.request_timeout_seconds,
        )
        payload = json.loads(response["content"].decode("utf-8"))
        raw_items = payload.get(self.source.connector.api_items_field, payload)
        if not isinstance(raw_items, list):
            raise ConnectorUnavailable(
                "API item listing must be a JSON list or contain a list field"
            )
        items: list[ConnectorItem] = []
        for index, raw in enumerate(raw_items):
            if not isinstance(raw, dict):
                continue
            item_id = str(raw.get("id") or raw.get("path") or raw.get("url") or index)
            item_url = raw.get("url") or raw.get("href")
            relative = str(raw.get("path") or raw.get("name") or item_id)
            relative = _ensure_text_suffix(_safe_path(relative))
            if not self._allows_relative_path(relative):
                continue
            uri = str(item_url or f"api://{self.source.name}/{item_id}")
            identity = f"api:{self.source.name}:{item_id}"
            mtime = raw.get("updated_at") or raw.get("mtime")
            sha256 = raw.get("sha256")
            content_value = raw.get(self.source.connector.api_content_field)
            if sha256 is None and content_value is not None:
                # Inline content already arrived with the listing — hashing it
                # here is free and lets the engine skip before "reading".
                sha256 = hashlib.sha256(str(content_value).encode("utf-8")).hexdigest()
            if sha256 is None:
                sha256 = self._cached_sha256(identity, mtime)
            items.append(
                ConnectorItem(
                    identity=identity,
                    relative_path=relative,
                    uri=uri,
                    mime_type=raw.get("mime_type"),
                    sha256=sha256,
                    mtime=mtime,
                    metadata=raw,
                )
            )
        return items

    def _cached_sha256(self, identity: str, mtime: str | None) -> str | None:
        """Reuse the content hash from the checkpoint cursor when the item's
        last-modified marker is unchanged (Synapse 21.3 cursor consultation)."""
        if not mtime:
            return None
        cached = ((self._previous_cursor or {}).get("items") or {}).get(identity)
        if isinstance(cached, dict) and cached.get("mtime") == mtime:
            return cached.get("sha256")
        return None

    def checkpoint_from_items(
        self,
        items: list[ConnectorItem],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cursor, high_watermark = super().checkpoint_from_items(items)
        item_state: dict[str, dict[str, Any]] = {}
        for item in items:
            sha256 = item.sha256 or self._read_hashes.get(item.identity)
            if sha256:
                item_state[item.identity] = {"sha256": sha256, "mtime": item.mtime}
        cursor["items"] = item_state
        return cursor, high_watermark

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        self._require_experimental_enabled()
        content_value = item.metadata.get(self.source.connector.api_content_field)
        if content_value is not None:
            content = str(content_value).encode("utf-8")
            digest = hashlib.sha256(content).hexdigest()
            self._read_hashes[item.identity] = digest
            return ConnectorPayload(
                item=item,
                content=content,
                mime_type=item.mime_type or "text/plain",
                size_bytes=len(content),
                sha256=digest,
                mtime=item.mtime,
                metadata=item.metadata,
            )
        if not item.uri.startswith(("http://", "https://")):
            raise ConnectorUnavailable(
                f"API item {item.identity} has no readable URL or content field"
            )
        response = _urlopen(
            item.uri,
            headers=source_request_headers(self.source),
            timeout=self.source.connector.request_timeout_seconds,
        )
        content = response["content"]
        digest = hashlib.sha256(content).hexdigest()
        self._read_hashes[item.identity] = digest
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type=response["mime_type"] or item.mime_type,
            size_bytes=len(content),
            sha256=digest,
            mtime=response["last_modified"] or item.mtime,
            metadata=item.metadata,
        )


def connector_for_source(source: SourceConfig, state: StateStore) -> SourceConnector:
    from pheasant.extensions import extension_sources

    contribution = extension_sources().get(source.type.value)
    if contribution is not None:
        return contribution.connector(source, state)
    if source.connector.runtime == "sandboxed":
        # Synapse Step 34.1+: opt-in per source, checked before the
        # source.type dispatch below so it takes precedence. Default
        # "native" leaves every existing source byte-identical to pre-34.1.
        from pheasant.sandbox.connector import SandboxedConnector

        return SandboxedConnector(source, state)
    if source.type.value in {
        "repository",
        "markdown_folder",
        "document_folder",
        "single_file",
        "memory",
        "artifact",
    }:
        return FilesystemConnector(source, state)
    if source.type.value == "web_collection":
        from pheasant.sync.web_connector import WebCollectionConnector

        return WebCollectionConnector(source, state)
    if source.type.value == "api":
        return APIConnector(source, state)
    from pheasant.sync.connector_registry import get_connector_class, list_connector_types

    plugin_class = get_connector_class(source.type.value)
    if plugin_class is not None:
        return plugin_class(source, state)
    from pheasant.config.retired import REMOVED_SOURCE_TYPES

    if source.type.value in REMOVED_SOURCE_TYPES:
        raise ConnectorUnavailable(
            f"Source {source.name!r} uses removed type {source.type.value!r}: "
            f"{REMOVED_SOURCE_TYPES[source.type.value]}"
        )
    installed = ", ".join(list_connector_types()) or "none"
    raise ConnectorUnavailable(
        f"No connector registered for source type: {source.type.value} "
        f"(installed connector plugins: {installed})"
    )


def _timestamp(timestamp: float) -> str:
    return (
        datetime.fromtimestamp(timestamp, UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _path_uri(path: Path) -> str:
    try:
        return path.resolve().as_uri()
    except ValueError:
        return str(path)


#: Schemes the web/API connectors may fetch. ``urlopen`` also speaks
#: ``file://`` and ``ftp://``; leaving those reachable turns a "web
#: collection" source into an arbitrary local-file reader that indexes
#: whatever it finds (``file:///proc/self/environ``, private keys) and
#: serves it straight back out of ``/search``. Fetching remote documents is
#: the feature; reading the host filesystem through the same door is not —
#: local content has its own connector, with its own path policy.
FETCHABLE_SCHEMES = frozenset({"http", "https"})


def is_fetchable_url(url: str) -> bool:
    """Whether the connectors may fetch ``url`` at all."""
    return urlparse(url).scheme.lower() in FETCHABLE_SCHEMES


def source_request_headers(source: Any) -> dict[str, str]:
    """``connector.headers``, plus the token of the connection the source names.

    A source with no ``connector.connection`` gets its headers unchanged, so
    every source registered before connections existed requests what it did.
    """

    from pheasant import connections
    from pheasant.connections.google import GoogleAuthError

    try:
        return connections.request_headers(source)
    except (connections.ConnectionUnavailable, GoogleAuthError) as exc:
        raise ConnectorUnavailable(f"source {source.name}: {exc}") from exc


def require_fetchable_url(url: str) -> str:
    """Reject any URL whose scheme the connectors must not fetch."""
    scheme = urlparse(url).scheme.lower()
    if not is_fetchable_url(url):
        raise ConnectorUnavailable(
            f"refusing to fetch {url!r}: only "
            f"{'/'.join(sorted(FETCHABLE_SCHEMES))} URLs may be fetched "
            f"(got scheme {scheme or 'none'!r}). Index local content with a "
            f"filesystem source instead."
        )
    return url


#: SEC EDGAR answers an undeclared client with HTTP 403 and asks for a
#: User-Agent naming who is asking ("Company admin@company.example"). The region
#: states one; the GTM extension's variable is the same contact.
SEC_USER_AGENT_ENV = ("PHEASANT_SEC_USER_AGENT", "PHEASANT_GTM_SEC_USER_AGENT")


def declared_agent(url: str) -> str | None:
    """The region's declared contact for a host that requires one, else ``None``.

    Only sec.gov: the contact was given for EDGAR and is sent nowhere else.
    """

    host = (urlparse(url).hostname or "").lower()
    if host != "sec.gov" and not host.endswith(".sec.gov"):
        return None
    return next((value for name in SEC_USER_AGENT_ENV if (value := os.environ.get(name))), None)


def _urlopen(
    url: str,
    headers: dict[str, str],
    timeout: int,
    etag: str | None = None,
    last_modified: str | None = None,
) -> dict[str, Any]:
    require_fetchable_url(url)
    request_headers = {"User-Agent": declared_agent(url) or "pheasant/0.1"}
    request_headers.update(headers)
    if etag:
        request_headers["If-None-Match"] = etag
    if last_modified:
        request_headers["If-Modified-Since"] = last_modified
    request = Request(url, headers=request_headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            content = response.read()
            info = response.info()
            mime_type = info.get_content_type() if hasattr(info, "get_content_type") else None
            return {
                "not_modified": False,
                "content": content,
                "mime_type": mime_type,
                "etag": info.get("ETag"),
                "last_modified": info.get("Last-Modified"),
                "headers": dict(info.items()),
            }
    except HTTPError as exc:
        if exc.code == 304 and (etag or last_modified):
            exc.close()
            return {
                "not_modified": True,
                "content": b"",
                "mime_type": None,
                "etag": etag,
                "last_modified": last_modified,
                "headers": {},
            }
        raise


def _relative_url_path(url: str, index: int, suffix: str | None = None) -> str:
    """A URL's artifact path; ``suffix`` is appended when the format is known up front.

    Appended rather than substituted: a Terraform guide's slug
    ``3.0-upgrade-guide`` already "has" the suffix ``.0-upgrade-guide``.
    """

    parsed = urlparse(url)
    host = _safe_segment(parsed.netloc or parsed.scheme or "url")
    path = unquote(parsed.path or "").strip("/")
    if suffix:
        return f"{host}/{_safe_path(path or f'index-{index}')}{suffix}"
    if not path:
        path = f"index-{index}.html"
    relative = f"{host}/{_safe_path(path)}"
    return _ensure_text_suffix(relative)


def _safe_segment(value: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return sanitized.strip("._") or "item"


def _safe_path(value: str) -> str:
    return "/".join(_safe_segment(part) for part in value.replace("\\", "/").split("/") if part)


def _ensure_text_suffix(relative: str) -> str:
    if Path(relative).suffix:
        return relative
    return f"{relative}.txt"
