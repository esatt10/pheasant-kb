"""What a file-preparation worker produces, and the process worker's entry point.

The engine prepares files on a pool -- threads, processes or remote workers --
and commits them one at a time on the single coordinated writer. This module
is the half that crosses that boundary: `_PreparedItem` is the immutable
answer a worker hands back, and `_prepare_filesystem_item_process` is the
function a *process* worker runs, which is why it is a module-level function
reachable by qualified name rather than a method. Split out of `engine.py`
when it passed its size ceiling (`tests/test_module_budget.py`); nothing here
mutates authoritative state.
"""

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
    """Immutable worker output consumed by the single coordinated writer."""

    position: int
    item: ConnectorItem
    previous: dict[str, Any] | None
    parsed: ParsedArtifact | None = None
    fetched: bool = False
    skipped: bool = False
    transfer_skipped: bool = False
    #: The `readiness.corpus_denylist` pattern that refused this item. Separate
    #: from `skipped` because an unchanged file and a refused one are both "not
    #: indexed" and nothing like each other — a control folded into a routine
    #: counter is one nobody can see working.
    refused_by: str | None = None
    #: Why the connector could not read this item -- a page that timed out, a
    #: redirect loop, a file the process may not open. The item keeps whatever
    #: the index already holds for it and the sync carries on; before this one
    #: unreachable page failed the whole pass, and a queued sync of a large web
    #: collection was redelivered from its first page, forever.
    read_error: str | None = None
    #: The HTTP status the server answered the read with, when it did
    #: (`urllib`'s ``HTTPError.code``). Carried beside the message so a
    #: permanent refusal is told from a transient one without parsing text.
    read_status: int | None = None
    #: An image's bytes, or a fetched web page's HTML, carried to the single
    #: writer so it can store them in the media store (`ingestion.media`), under
    #: the store's size cap. Everything else is text the chunks already hold,
    #: or a file the viewer can read where it lies.
    media: bytes | None = None


def _media_bytes(parsed: ParsedArtifact | None, content: bytes) -> bytes | None:
    if stored_suffix(parsed) is None or len(content) > MAX_MEDIA_BYTES:
        return None
    return content


def _process_safe_text_path(path: str) -> bool:
    candidate = Path(path)
    return candidate.suffix.lower() not in {".html"} and is_text_file(candidate)


def _process_cpu_capacity() -> int:
    """CPU count visible to this process (affinity/cgroup aware where available)."""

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
    """Stateless process-worker entry point for ordinary filesystem text."""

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
    """How many preparation batches one source keeps in flight.

    Two per URL unless ``remote_worker_max_inflight_batches`` says otherwise.
    That rule is right for a list of individual workers and blind to a URL
    that is a load-balanced Service, which is why the setting exists; either
    way it never exceeds ``max_parallel_files`` or the number of batches.
    """

    per_fleet = configured if configured > 0 else urls * 2
    return max(1, min(workers, batches, per_fleet))


#: HTTP answers that a retry will not change.
PERMANENT_HTTP_STATUSES = frozenset({401, 403, 404, 410})


class ReadFailures:
    """The items one pass could not read, and what that means for the pass.

    One unreadable item is that item's failure: it keeps what the index holds,
    is reported with its path and error (the job's ``failures``, the sync's
    ``unreadable``), and is read again by the next sync. Before this one page
    that timed out failed a whole web collection, and a queued sync of 4,698
    pages was redelivered from its first page, forever. Every item failing is
    different -- the network or the mount is gone -- and still fails the pass,
    rather than recording one that saw nothing as healthy.
    """

    def __init__(self, source_name: str) -> None:
        self.source_name = source_name
        self.items: list[tuple[str, str]] = []
        self.uris: list[str | None] = []
        self.statuses: list[int | None] = []

    def __len__(self) -> int:
        return len(self.items)

    def note(self, prepared: _PreparedItem) -> list[dict[str, str]]:
        """Record ``prepared`` if it could not be read; its failures for the job."""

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
        """Every unreadable item was refused with a permanent HTTP status."""

        return bool(self.statuses) and all(s in PERMANENT_HTTP_STATUSES for s in self.statuses)

    def require_some_read(self, total_items: int) -> None:
        """Fail a pass that read nothing, unless every refusal is permanent.

        Retrying a 401/403/404/410 only repeats it (a task was redelivered five
        times and republished, forever), so that pass finishes ``degraded`` with
        the items listed unreadable. A timeout, connection error or 5xx may
        pass next time and still raises.
        """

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
            # Every item, path, URL and error, so a removal can take it out of
            # the source's health score before the next sync, and each file
            # can say why it is flagged (`sync/health.py`).
            "unreadable_all": [
                [path, uri, error[:MAX_ERROR_CHARS]]
                for (path, error), uri in zip(
                    self.items[:MAX_RECORDED_UNREADABLE], self.uris, strict=False
                )
            ],
        }
