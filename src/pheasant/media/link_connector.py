from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from pheasant.media import cards, choices, kinds
from pheasant.media.trouble import Later, Trouble, Unreadable
from pheasant.persistence import media_link_tables as links
from pheasant.persistence import media_tables as tables
from pheasant.sync.connectors import (
    ConnectorItem,
    ConnectorPayload,
    ItemNotModified,
    SourceConnector,
)
from pheasant.web import video_sites
from pheasant.web.media_fetch import Fetcher

logger = logging.getLogger(__name__)

LOOK_AGAIN_DAYS = 7


def document(row: dict[str, Any], taken: set[str]) -> str:
    ending = kinds.suffix_of(unquote(urlsplit(row["url"]).path)) if row["kind"] == "file" else ".md"
    name = cards.safe_name(row.get("title") or "", unquote(row["url"]))
    name = name.removesuffix(ending)
    path = f"{row['site']}/{name}{ending}"
    if path in taken:
        mark = hashlib.sha256(row["url"].encode()).hexdigest()[:6]
        path = f"{row['site']}/{name} {mark}{ending}"
    taken.add(path)
    return path


class MediaLinksConnector(SourceConnector):
    connector_type = "media_links"
    complete_listing = True
    empty_listing_is_true = True

    def list_items(self) -> list[ConnectorItem]:
        self._cards: dict[str, bytes] = {}
        taken: set[str] = set()
        items = []
        for row in links.links(self.state, self.source.name):
            path = document(row, taken)
            pages = links.pages_with(self.state, row["url"])
            metadata: dict[str, Any] = {"url": row["url"], "title": row["title"], "link": row}
            if row["kind"] == video_sites.FILE:
                kind = kinds.kind_of(path)
                if kind not in kinds.RECORDINGS_KINDS:
                    continue
                metadata |= {"media_kind": kind, "captions": row.get("captions")}
                items.append(
                    ConnectorItem(
                        identity=row["url"],
                        relative_path=path,
                        uri=row["url"],
                        mime_type=kinds.mime_of(path),
                        size_bytes=row.get("size_bytes"),
                        etag=row.get("etag"),
                        mtime=row["added_at"],
                        metadata=metadata,
                    )
                )
                continue
            notes = links.notes(self.state, self.source.name, row["url"])
            body = (cards.text(row, notes, pages) + (row.get("captions") or "")).encode()
            self._cards[path] = body
            found = video_sites.identify(row["url"])
            at = found.at if found is not None else (lambda _ms, url=row["url"]: url)
            metadata["card"] = cards.build(row, notes, pages, at)
            items.append(
                ConnectorItem(
                    identity=row["url"],
                    relative_path=path,
                    uri=row["url"],
                    mime_type="text/markdown",
                    size_bytes=len(body),
                    sha256=hashlib.sha256(body).hexdigest(),
                    mtime=row["added_at"],
                    metadata=metadata,
                )
            )
        return items

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        body = self._cards.get(item.relative_path, b"")
        return ConnectorPayload(
            item, body, "text/markdown", len(body), hashlib.sha256(body).hexdigest(), item.mtime
        )

    def _fetcher(self, row: dict[str, Any]) -> Fetcher:
        security = getattr(self.region_config, "security", None)
        everywhere = bool(getattr(security, "allow_agent_private_urls", False))
        return Fetcher(allow_private=everywhere or bool(row.get("private_ok")))

    def fetch_media(self, item: ConnectorItem, folder: Path) -> Path:
        row = item.metadata["link"]
        held = self.state.rows(
            "SELECT state, code FROM media_jobs WHERE source_id=? AND relative_path=?",
            (self.source.name, item.relative_path),
        )
        fetcher = self._fetcher(row)
        if held and held[0]["code"] == tables.GONE:
            held = []
        if held and held[0]["state"] != tables.APPLIED:
            raise ItemNotModified(item.relative_path)
        if held and self.sync_mode != "full":
            if tables.seconds_since(row.get("refreshed_at")) < LOOK_AGAIN_DAYS * 86_400:
                raise ItemNotModified(item.relative_path)
            try:
                seen = fetcher.look(row["url"])
            except Trouble as exc:
                logger.warning("%s could not be looked at again: %s", row["url"], exc.reason)
                raise ItemNotModified(item.relative_path) from exc
            links.change(self.state, self.source.name, row["url"], refreshed_at=tables.now())
            if (seen["etag"], seen["size_bytes"]) == (row.get("etag"), row.get("size_bytes")):
                raise ItemNotModified(item.relative_path)
        settings, _ = choices.for_source(self.region_config, self.state, self.source.name)
        name = hashlib.sha256(f"{self.source.name}\x1f{row['url']}".encode()).hexdigest()[:32]
        try:
            got = fetcher.keep(
                row["url"],
                folder,
                name + kinds.suffix_of(item.relative_path),
                settings.largest_download_mb << 20,
            )
        except (Unreadable, Later) as exc:
            links.change(self.state, self.source.name, row["url"], problem=exc.reason)
            raise
        links.change(
            self.state,
            self.source.name,
            row["url"],
            problem=None,
            refreshed_at=tables.now(),
            size_bytes=got.stat().st_size,
        )
        return got
