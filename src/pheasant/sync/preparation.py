from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pheasant.config.schema import SourceConfig
from pheasant.ingestion.content_types import is_text_file
from pheasant.ingestion.media import MAX_MEDIA_BYTES, stored_suffix
from pheasant.ingestion.pipeline import ParsedArtifact, parse_connector_payload, sha256_bytes
from pheasant.sync.connectors import ConnectorItem, ConnectorPayload

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from pheasant.sync.engine import SyncMode


@dataclass(frozen=True)
class _PreparedItem:
    position: int
    item: ConnectorItem
    previous: dict[str, Any] | None
    parsed: ParsedArtifact | None = None
    fetched: bool = False
    skipped: bool = False
    transfer_skipped: bool = False
    refused_by: str | None = None
    read_error: str | None = None
    read_status: int | None = None
    media: bytes | None = None


def _media_bytes(parsed: ParsedArtifact | None, content: bytes) -> bytes | None:
    if stored_suffix(parsed) is None or len(content) > MAX_MEDIA_BYTES:
        return None
    return content


def _process_safe_text_path(path: str) -> bool:
    candidate = Path(path)
    return candidate.suffix.lower() not in {".html"} and is_text_file(candidate)


def _process_cpu_capacity() -> int:
    process_cpu_count = getattr(os, "process_cpu_count", None)
    if process_cpu_count is not None:
        return max(1, int(process_cpu_count() or 1))
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except AttributeError:
        return max(1, int(os.cpu_count() or 1))


def _prepare_filesystem_item_process(
    source: SourceConfig,
    mode: SyncMode,
    git_metadata: tuple[str | None, str | None, bool] | None,
    position: int,
    item: ConnectorItem,
    previous: dict[str, Any] | None,
) -> _PreparedItem:
    if (
        mode == "incremental"
        and previous is not None
        and item.sha256 is not None
        and previous.get("sha256") == item.sha256
    ):
        return _PreparedItem(
            position,
            item,
            previous,
            skipped=True,
            transfer_skipped=True,
        )
    path = Path(str(item.metadata["path"]))
    content = path.read_bytes()
    content_hash = sha256_bytes(content)
    if mode == "incremental" and previous and previous.get("sha256") == content_hash:
        return _PreparedItem(
            position,
            item,
            previous,
            fetched=True,
            skipped=True,
        )
    payload = ConnectorPayload(
        item=item,
        content=content,
        mime_type=item.mime_type,
        size_bytes=item.size_bytes,
        sha256=content_hash,
        mtime=item.mtime,
        metadata={"path": str(path)},
    )
    parsed = parse_connector_payload(source, item, payload, git_metadata)
    if parsed is None:
        return _PreparedItem(position, item, previous, fetched=True)
    if mode == "incremental" and previous and previous.get("sha256") == parsed.sha256:
        return _PreparedItem(
            position,
            item,
            previous,
            parsed=parsed,
            fetched=True,
            skipped=True,
        )
    return _PreparedItem(
        position, item, previous, parsed=parsed, fetched=True, media=_media_bytes(parsed, content)
    )


def _remote_inflight_batches(workers: int, batches: int, urls: int, configured: int) -> int:
    per_fleet = configured if configured > 0 else urls * 2
    return max(1, min(workers, batches, per_fleet))


PERMANENT_HTTP_STATUSES = frozenset({401, 403, 404, 410})


class ReadFailures:
    def __init__(self, source_name: str) -> None:
        self.source_name = source_name
        self.items: list[tuple[str, str]] = []
        self.uris: list[str | None] = []
        self.statuses: list[int | None] = []

    def __len__(self) -> int:
        return len(self.items)

    def note(self, prepared: _PreparedItem) -> list[dict[str, str]]:
        if not prepared.read_error:
            return []
        path = prepared.item.relative_path
        self.items.append((path, prepared.read_error))
        self.uris.append(prepared.item.uri)
        self.statuses.append(prepared.read_status)
        logger.warning(
            "%s: could not read %s (%s); keeping what the index holds",
            self.source_name,
            path,
            prepared.read_error,
        )
        return [{"path": path, "error": prepared.read_error}]

    def all_permanent(self) -> bool:
        return bool(self.statuses) and all(s in PERMANENT_HTTP_STATUSES for s in self.statuses)

    def require_some_read(self, total_items: int) -> None:
        if self.items and len(self.items) == total_items and not self.all_permanent():
            path, error = self.items[0]
            raise RuntimeError(
                f"could not read any of the {total_items} item(s) of {self.source_name} "
                f"(first: {path}: {error})"
            )

    def details(self) -> dict[str, Any]:
        if not self.items:
            return {}
        from pheasant.sync.health import MAX_ERROR_CHARS, MAX_RECORDED_UNREADABLE

        return {
            "unreadable_items": len(self.items),
            "unreadable": [{"path": p, "error": e} for p, e in self.items[:25]],
            "unreadable_all": [
                [path, uri, error[:MAX_ERROR_CHARS]]
                for (path, error), uri in zip(
                    self.items[:MAX_RECORDED_UNREADABLE], self.uris, strict=False
                )
            ],
        }
