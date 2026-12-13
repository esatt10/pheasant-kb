"""``type: live``: the connector that indexes what was kept from a live source.

A live source's own content stays where it is and is searched live; only the
items someone kept are listed here, each as one Markdown document. The listing
is complete (a forgotten item is removed by the next incremental sync). In
``sync_selected`` mode a sync fetches each kept item again before listing it,
so the indexed copy follows the original.
"""

from __future__ import annotations

import hashlib
import logging

from pheasant.sync.connectors import ConnectorItem, ConnectorPayload, SourceConnector

logger = logging.getLogger(__name__)


def document(row: dict) -> str:
    lines = [f"# {row.get('title') or row['item_id']}", ""]
    if row.get("url"):
        lines += [f"Source: {row['url']}", ""]
    lines += [str(row.get("content") or "")]
    return "\n".join(lines).rstrip() + "\n"


class LiveConnector(SourceConnector):
    connector_type = "live"
    complete_listing = True
    #: The listing is rows in the state store, not a mount that can vanish, so
    #: forgetting the last kept item empties the source (``sync/vanished.py``).
    empty_listing_is_true = True

    def _refresh(self, rows: list[dict]) -> list[dict]:
        from pheasant.federation import keep

        settings = getattr(self.source, "live", None)
        if settings is None or settings.mode != "sync_selected" or self.region_config is None:
            return rows
        fresh = []
        for row in rows:
            try:
                item = keep.fetch(self.state, self.region_config, self.source, row["item_id"])
                kb_id = self.region_config.knowledge_base_id
                keep.store(
                    self.state, kb_id, self.source.name, item, row.get("kept_by"), refresh=True
                )
                row = {**row, **item}
            except Exception as exc:  # keep the copy it has; the next sync tries again
                logger.warning(
                    "live source %s: could not refresh %s: %s",
                    self.source.name,
                    row["item_id"],
                    exc,
                )
            fresh.append(row)
        return fresh

    def list_items(self) -> list[ConnectorItem]:
        from pheasant.federation import keep

        self._rows = {}
        items = []
        for row in self._refresh(keep.kept(self.state, self.source.name)):
            text = document(row).encode("utf-8")
            path = keep.relative_path(row["item_id"], row.get("title") or "")
            self._rows[path] = text
            items.append(
                ConnectorItem(
                    identity=f"live:{self.source.name}:{row['item_id']}",
                    relative_path=path,
                    uri=row.get("url") or f"live://{self.source.name}/{row['item_id']}",
                    mime_type="text/markdown",
                    size_bytes=len(text),
                    sha256=hashlib.sha256(text).hexdigest(),
                    mtime=row.get("kept_at"),
                    metadata={"live_item_id": row["item_id"], "kept_by": row.get("kept_by")},
                )
            )
        return items

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        rows = getattr(self, "_rows", None) or {}
        content = rows.get(item.relative_path)
        if content is None:
            self.list_items()
            content = self._rows.get(item.relative_path, b"")
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type="text/markdown",
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            mtime=item.mtime,
        )
