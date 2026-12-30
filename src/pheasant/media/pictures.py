from __future__ import annotations

import base64
import copy
import json
import logging
import struct
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pheasant.media import calls
from pheasant.telemetry import usage as metering

logger = logging.getLogger(__name__)

VOYAGE = "Voyage"
MOST_AT_ONCE = 8
PIXELS_IN_A_TOKEN = 560
MARK = "#"
FLOOR = 0.25
STILLS_OF_ONE_CHUNK = 2
SCOPED_AFTERWARDS = 4


def pack(vector: Sequence[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")


def unpack(held: str) -> list[float]:
    raw = base64.b64decode(held)
    return list(struct.unpack(f"<{len(raw) // 4}f", raw))


def cost(settings: Any, pixels: int, characters: int) -> int:
    return round(
        pixels / 1e9 * settings.dollars_per_billion_pixels * 1e6
        + characters / 4 / 1e6 * settings.dollars_per_million_tokens * 1e6
    )


class VoyagePictures:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.model = settings.model
        self.dimensions = settings.dimensions
        self.provider = "voyage"
        self.base_url = settings.base_url
        self.timeout = settings.query_timeout_seconds

    def _ask(self, contents: list[list[dict]], kind: str, micros: int, timeout: float) -> list:
        payload = {
            "inputs": [{"content": content} for content in contents],
            "model": self.model,
            "input_type": kind,
            "output_dimension": self.dimensions,
        }
        key = calls.key(self.settings.api_key_env, VOYAGE)
        with calls.bought(metering.EMBEDDING, self.model, micros):
            data = calls.post(
                VOYAGE,
                f"{self.base_url.rstrip('/')}/multimodalembeddings",
                json.dumps(payload).encode(),
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                timeout,
                tries=1 if kind == "query" else 3,
            )
        rows = sorted(data.get("data") or [], key=lambda row: int(row.get("index") or 0))
        if len(rows) != len(contents):
            raise calls.Down(VOYAGE, "it returned the wrong number of vectors")
        return [[float(v) for v in row["embedding"]] for row in rows]

    def pictures(self, rows: Sequence[tuple[Path, int, str]]) -> tuple[list[list[float]], int]:
        out: list[list[float]] = []
        spent = 0
        for at in range(0, len(rows), MOST_AT_ONCE):
            some = rows[at : at + MOST_AT_ONCE]
            contents = []
            for path, _pixels, text in some:
                held = base64.b64encode(path.read_bytes()).decode("ascii")
                shown = {"type": "image_base64", "image_base64": f"data:image/jpeg;base64,{held}"}
                contents.append([*([{"type": "text", "text": text}] if text else []), shown])
            micros = cost(self.settings, sum(r[1] for r in some), sum(len(r[2]) for r in some))
            out += self._ask(contents, "document", micros, self.settings.timeout_seconds)
            spent += micros
        return out, spent

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        micros = cost(self.settings, 0, sum(len(text) for text in texts))
        contents = [[{"type": "text", "text": text[:4000]}] for text in texts]
        return self._ask(contents, "query", micros, self.settings.query_timeout_seconds)

    embed = embed_queries


class StubPictures:
    def __init__(self, settings: Any) -> None:
        from pheasant.search.vector_store import StubEmbedder

        self.settings = settings
        self.inner = StubEmbedder(
            dim=min(64, int(settings.dimensions or 64)), model="stub-pictures"
        )
        self.model = self.inner.model
        self.dimensions = self.inner.dim
        self.provider = "stub"
        self.timeout = 5.0

    def pictures(self, rows: Sequence[tuple[Path, int, str]]) -> tuple[list[list[float]], int]:
        return self.inner.embed([text for _, _, text in rows]), 0

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        return self.inner.embed(texts)

    embed = embed_queries


def embedder(config: Any) -> VoyagePictures | StubPictures | None:
    settings = config.ingestion.media.pictures
    if settings.provider == "voyage":
        return VoyagePictures(settings)
    if settings.provider == "stub":
        return StubPictures(settings)
    return None


def open_store(config: Any) -> Any:
    from pheasant.search.vector_location import pictures_location
    from pheasant.search.vector_store import LanceDBVectorStore, NumpyVectorStore

    held = config.search.vector_store
    location = pictures_location(config)
    if (held.provider or "lancedb").lower() == "numpy":
        return NumpyVectorStore(Path(location))

    class PictureTable(LanceDBVectorStore):
        TABLE = "pictures"

    settings = copy.copy(held)
    settings.resident = False
    settings.ann_index = "none"
    return PictureTable(location, settings)


def vector_id(chunk_id: str, still: str) -> str:
    return f"{chunk_id}{MARK}{still}"


def chunk_of(held: str) -> tuple[str, str]:
    chunk, _, still = held.rpartition(MARK)
    return chunk, still


class PictureSearcher:
    def __init__(self, config: Any, state: Any) -> None:
        from pheasant.search.vector_store import VectorSearcher

        found = embedder(config)
        if found is None:
            raise ValueError("picture vectors are off")
        self.config = config
        self.state = state
        self.inner = VectorSearcher(found, open_store(config), state)
        self._sources: tuple[float, frozenset[str]] = (0.0, frozenset())
        self._lock = threading.Lock()

    def sources(self) -> frozenset[str]:
        with self._lock:
            at, held = self._sources
            if at and time.monotonic() - at < 15.0:
                return held
            rows = self.state.rows(
                "SELECT s.id FROM sources s WHERE EXISTS "
                "(SELECT 1 FROM chunk_places p WHERE p.source_id=s.id)"
            )
            found = frozenset(str(row["id"]) for row in rows)
            self._sources = (time.monotonic(), found)
            return found

    def search(
        self,
        query: str,
        *,
        max_results: int,
        source_name: str | None = None,
        source_names: list[str] | None = None,
        exclude_sources: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        from pheasant.search.text_store import _row_result
        from pheasant.search.vector_scope import VectorScope

        scope = VectorScope.from_criteria(source_name, source_names, exclude_sources)
        held = self.sources()
        if not held or not any(scope is None or scope.admits(name) for name in held):
            return []
        vector = self.inner.embed_query(query)
        try:
            hits = self.inner.store.search(vector, k=max_results * STILLS_OF_ONE_CHUNK, scope=scope)
        except TypeError:
            hits = self.inner.store.search(vector, k=max_results * SCOPED_AFTERWARDS)
        floor = self.config.ingestion.media.pictures.least_score or FLOOR
        best: dict[str, tuple[float, str]] = {}
        for held_id, likeness, payload in hits:
            chunk, still = chunk_of(held_id)
            admitted = scope is None or scope.admits(payload.get("source_id"))
            if likeness >= floor and admitted and chunk not in best:
                best[chunk] = (likeness, still)
        if not best:
            return []
        rows = self.state.rows(
            "SELECT chunks.id AS chunk_id, chunks.source_id, chunks.artifact_id, "
            "artifacts.relative_path AS relative_path, chunks.heading_path, chunks.text, "
            "chunks.start_line, chunks.end_line, artifacts.path AS absolute_path "
            "FROM chunks JOIN artifacts ON artifacts.id = chunks.artifact_id "
            "WHERE chunks.id = ANY(?::text[])",
            (list(best),),
        )
        by_id = {str(row["chunk_id"]): row for row in rows}
        out = []
        for chunk, (likeness, still) in best.items():
            if chunk in by_id and len(out) < max_results:
                hit = _row_result(by_id[chunk], len(out) + 1, (1 + likeness) / 2, "Picture match")
                out.append({**hit, "arm": "picture", "still": still})
        return out


def searcher(config: Any, state: Any) -> PictureSearcher | None:
    if embedder(config) is None:
        return None
    try:
        return PictureSearcher(config, state)
    except Exception:
        logger.warning("picture search could not start", exc_info=True)
        return None
