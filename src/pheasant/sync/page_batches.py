from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future, wait
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from pheasant.sync import (
    artifact_projection,
    doc_timing,
    failures,
    graph_flush,
    meaning,
    post_sync,
)
from pheasant.telemetry.sync_trace import beat
from pheasant.telemetry.usage import METER as usage_meter

PAGES = 32
CHUNKS = 500
HELD_SECONDS = 1.0
IDLE_SECONDS = 0.25


def settled(future: Future, idle: Callable[[], None] | None) -> Any:
    if idle is not None and not wait([future], timeout=IDLE_SECONDS).done:
        idle()
    return future.result()


@dataclass
class Page:
    position: int
    identity: str
    parsed: Any
    metadata: Any
    artifact: dict[str, Any]
    chunks: list[dict[str, Any]]
    prepared_at: str


@dataclass
class PageBatches:
    engine: Any
    source: Any
    manifest: dict[str, Any]
    report: Callable[..., None]
    total: int
    embedding_progress: Callable[[int], None]
    fresh: bool = False
    pages: int = PAGES
    indexed: int = 0
    indexed_bytes: int = 0
    embedded_chunks: int = 0
    owed_chunks: int = 0
    skipped: int = 0
    changed_ids: set[str] = field(default_factory=set)
    _held: list[Page] = field(default_factory=list)
    _since: float = 0.0

    def add(self, page: Page) -> None:
        if self._held and (
            sum(len(held.chunks) for held in self._held) + len(page.chunks) > CHUNKS
            or any(held.parsed.id == page.parsed.id for held in self._held)
        ):
            self.commit()
        if not self._held:
            self._since = time.monotonic()
        self._held.append(page)
        if (
            len(self._held) >= self.pages
            or sum(len(held.chunks) for held in self._held) >= CHUNKS
            or time.monotonic() - self._since >= HELD_SECONDS
        ):
            self.commit()

    def discard(self) -> set[str]:
        dropped, self._held = self._held, []
        return {page.identity for page in dropped}

    def _progress(self, phase: str, page: Page, detail: str) -> None:
        self.report(
            phase,
            page.position,
            self.total,
            detail,
            indexed=self.indexed,
            skipped=self.skipped,
            bytes_done=self.indexed_bytes,
        )

    def commit(self) -> None:
        if not self._held:
            return
        pages, engine, source = self._held, self.engine, self.source
        failures.writing()
        engine.state.replace_documents(
            [(page.artifact, page.chunks) for page in pages], fresh=self.fresh, on_batch=beat
        )
        usage_meter.count(
            "chunks_indexed",
            sum(len(page.chunks) for page in pages),
            workspace=engine._metered_workspace(source.name),
        )
        enrichments = graph_flush.add_artifacts(engine, source, [page.parsed for page in pages])
        with engine._sync_mutex:
            engine.state.replace_enrichments(
                [
                    (page.parsed.id, page.parsed.source_id, added.terms, added.symbols)
                    for page, added in zip(pages, enrichments, strict=True)
                ]
            )
            for page in pages:
                parsed = page.parsed
                self.manifest["artifacts"][parsed.relative_path] = {
                    "sha256": parsed.sha256,
                    "artifact_id": parsed.id,
                    "last_indexed_at": page.artifact["last_indexed_at"],
                    "git_branch": parsed.git_branch,
                    "git_commit": parsed.git_commit,
                }
                self.changed_ids.add(parsed.id)
        self._held = []
        for page in pages:
            post_sync.note(engine, source.name, page.parsed, page.metadata)
            doc_timing.committed(page.parsed.relative_path, page.prepared_at)
        engine._maybe_checkpoint(
            source.name,
            self.manifest,
            on_attempt=partial(
                self._progress, "checkpointing", pages[-1], "saving indexed progress"
            ),
        )
        aside = meaning.later(engine)
        owed = 0
        for page in pages:
            parsed = page.parsed
            if engine.vectors is not None:
                embedded = engine.vectors.index_artifact(
                    source.name,
                    parsed.id,
                    page.chunks,
                    on_progress=self.embedding_progress,
                    later=aside,
                )
                owed += embedded if aside else 0
                self.embedded_chunks += 0 if aside else embedded
            artifact_projection.publish_item(
                engine, source.name, parsed.relative_path, parsed.sha256, self.manifest
            )
            self.indexed += 1
            self.indexed_bytes += int(parsed.size_bytes or 0)
            self._progress("committing", page, parsed.relative_path)
        self.owed_chunks += owed
        meaning.owe(engine, source.name, owed)
