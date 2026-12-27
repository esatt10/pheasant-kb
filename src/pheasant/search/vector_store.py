from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import logging
import os
import re
import struct
import threading
import time
from collections.abc import Callable, Collection
from concurrent.futures import Future
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import numpy as np

from pheasant.search.embedding_client import (
    _ACTIVE_QUERY_EMBEDDING_METRICS,
    OpenAISpecEmbedder,
)
from pheasant.search.embedding_client import (
    QueryEmbeddingMetrics as QueryEmbeddingMetrics,
)
from pheasant.search.embedding_client import (
    collect_query_embedding_metrics as collect_query_embedding_metrics,
)
from pheasant.search.embedding_reuse import chunk_donors
from pheasant.search.ranking import DEFAULT_FILTER_OVERFETCH
from pheasant.search.text_store import _row_result
from pheasant.search.vector_indexer import VectorIndexer
from pheasant.upkeep import pressure

if TYPE_CHECKING:
    from pheasant.config.schema import EmbeddingsSettings, PheasantConfig
    from pheasant.persistence.state_store import StateStore

logger = logging.getLogger(__name__)


DEFAULT_STUB_SYNONYMS: dict[str, str] = {
    "automobile": "car",
    "vehicle": "car",
    "physician": "doctor",
    "clinician": "doctor",
    "k8s": "kubernetes",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")


@runtime_checkable
class Embedder(Protocol):
    model: str
    calls: int
    texts_embedded: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@runtime_checkable
class VectorStore(Protocol):
    def upsert(
        self,
        chunk_ids: list[str],
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
    ) -> None: ...

    def delete(
        self,
        chunk_ids: list[str] | None = None,
        artifact_id: str | None = None,
    ) -> int: ...

    def search(
        self, query_vec: list[float], k: int, scope: Any = None
    ) -> list[tuple[str, float, dict[str, Any]]]: ...

    def count(self) -> int: ...

    def dimensions(self) -> int | None: ...

    def existing_ids(self, chunk_ids: list[str]) -> set[str]: ...

    def source_chunk_ids(self, source_id: str) -> set[str]: ...

    def reset(self) -> int: ...

    def flush(self) -> None: ...


class StubEmbedder:
    def __init__(
        self,
        dim: int = 64,
        model: str = "stub-embed",
        synonyms: dict[str, str] | None = None,
    ):
        self.dim = max(8, int(dim or 64))
        self.model = model
        self.synonyms = dict(DEFAULT_STUB_SYNONYMS if synonyms is None else synonyms)
        self.calls = 0
        self.texts_embedded = 0
        self._counter_lock = threading.Lock()
        self._directions: dict[str, np.ndarray] = {}

    def embed(self, texts: list[str]) -> list[list[float]]:
        with self._counter_lock:
            self.calls += 1
            self.texts_embedded += len(texts)
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vector = np.zeros(self.dim, dtype=np.float64)
        tokens = _TOKEN_RE.findall((text or "").lower())
        for token in tokens:
            vector += self._direction(self.synonyms.get(token, token))
        norm = float(np.linalg.norm(vector))
        if norm > 0.0:
            vector /= norm
        return [float(value) for value in vector]

    def _direction(self, token: str) -> np.ndarray:
        cached = self._directions.get(token)
        if cached is not None:
            return cached
        values = []
        for i in range(self.dim):
            digest = hashlib.blake2b(f"{token}:{i}".encode(), digest_size=8).digest()
            values.append(int.from_bytes(digest, "big") / 2**63 - 1.0)
        direction = np.array(values, dtype=np.float64)
        direction /= float(np.linalg.norm(direction)) or 1.0
        self._directions[token] = direction
        return direction


class NumpyVectorStore:
    def __init__(self, directory: str | Path, *, flush_interval_seconds: float = 20.0):
        self.directory = Path(directory)
        self.path = self.directory / "index.json"
        self._cache: dict[str, dict[str, Any]] | None = None
        self._cache_sig: tuple[int, int] | None = None
        self._version = 0
        self._dirty = False
        self._flush_interval = max(1.0, float(flush_interval_seconds))
        self._last_flush = time.monotonic()
        self._last_flush_seconds = 0.0
        self._matrix_cache: tuple[list[str], Any, Any] | None = None
        self._matrix_sig: int | None = None
        self._matrix_lock = threading.Lock()

    def _signature(self) -> tuple[int, int] | None:
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _items(self) -> dict[str, dict[str, Any]]:
        if self._dirty:
            return self._cache if self._cache is not None else {}
        signature = self._signature()
        if signature is None:
            self._cache, self._cache_sig = {}, None
            return {}
        if self._cache is None or signature != self._cache_sig:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            self._cache = payload.get("items", {})
            self._cache_sig = signature
            self._version += 1
        return self._cache

    def _save(self, items: dict[str, dict[str, Any]]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump({"format": "pheasant-vectors-v1", "items": items}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)
        self._cache = items
        self._cache_sig = self._signature()

    def _maybe_flush(self, *, force: bool = False) -> None:
        if not self._dirty:
            return
        interval = max(self._flush_interval, self._last_flush_seconds * 10)
        if not force and time.monotonic() - self._last_flush < interval:
            return
        started = time.monotonic()
        self._save(self._cache or {})
        self._last_flush_seconds = time.monotonic() - started
        self._last_flush = time.monotonic()
        self._dirty = False

    def flush(self) -> None:
        self._maybe_flush(force=True)

    @staticmethod
    def _encode(vector: list[float]) -> str:
        return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")

    @staticmethod
    def _decode(blob: str) -> np.ndarray:
        raw = base64.b64decode(blob.encode("ascii"))
        return np.frombuffer(raw, dtype="<f4").astype(np.float64)

    def upsert(
        self,
        chunk_ids: list[str],
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
    ) -> None:
        items = dict(self._items())
        for chunk_id, vector, payload in zip(chunk_ids, vectors, payloads, strict=True):
            items[chunk_id] = {"v": self._encode(vector), "payload": payload}
        self._cache = items
        self._version += 1
        self._dirty = True
        self._maybe_flush()

    def delete(
        self,
        chunk_ids: list[str] | None = None,
        artifact_id: str | None = None,
    ) -> int:
        items = dict(self._items())
        doomed = set(chunk_ids or [])
        if artifact_id is not None:
            doomed.update(
                chunk_id
                for chunk_id, item in items.items()
                if item.get("payload", {}).get("artifact_id") == artifact_id
            )
        removed = 0
        for chunk_id in doomed:
            if items.pop(chunk_id, None) is not None:
                removed += 1
        if removed:
            self._cache = items
            self._version += 1
            self._dirty = True
            self._maybe_flush()
        return removed

    def _decoded_matrix(self) -> tuple[list[str], Any, Any] | None:
        items = self._items()
        if not items:
            return None
        cached = self._matrix_cache
        if cached is not None and self._matrix_sig == self._version:
            return cached
        with self._matrix_lock:
            if self._matrix_cache is not None and self._matrix_sig == self._version:
                return self._matrix_cache
            ids = list(items)
            matrix = np.stack([self._decode(items[chunk_id]["v"]) for chunk_id in ids])
            norms = np.linalg.norm(matrix, axis=1)
            norms[norms == 0.0] = 1.0
            built = (ids, matrix, norms)
            self._matrix_cache = built
            self._matrix_sig = self._version
            return built

    def search(
        self, query_vec: list[float], k: int, scope: Any = None
    ) -> list[tuple[str, float, dict[str, Any]]]:
        decoded = self._decoded_matrix()
        if decoded is None or k < 1:
            return []
        ids, matrix, norms = decoded
        query = np.asarray(query_vec, dtype=np.float64)
        query_norm = float(np.linalg.norm(query))
        if query_norm == 0.0:
            return []
        if matrix.shape[1] != query.shape[0]:
            raise ValueError(
                f"Vector dimension mismatch: index has {matrix.shape[1]}, query has "
                f"{query.shape[0]}. Re-sync with mode=full after changing embedding settings."
            )
        similarities = (matrix @ query) / (norms * query_norm)
        if scope is not None:
            items = self._items()
            admitted = np.fromiter(
                (
                    scope.admits(items.get(chunk_id, {}).get("payload", {}).get("source_id"))
                    for chunk_id in ids
                ),
                dtype=bool,
                count=len(ids),
            )
            similarities = np.where(admitted, similarities, -np.inf)
            k = min(k, int(admitted.sum()))
        order = np.argsort(-similarities)[:k]
        items = self._items()
        return [
            (ids[i], float(similarities[i]), dict(items.get(ids[i], {}).get("payload", {})))
            for i in order
        ]

    def count(self) -> int:
        return len(self._items())

    def dimensions(self) -> int | None:
        items = self._items()
        if not items:
            return None
        blob = str(next(iter(items.values())).get("v") or "")
        if not blob:
            return None
        return len(base64.b64decode(blob.encode("ascii"))) // 4

    def chunk_ids(self) -> set[str]:
        return set(self._items())

    def existing_ids(self, chunk_ids: list[str]) -> set[str]:
        items = self._items()
        return {chunk_id for chunk_id in chunk_ids if chunk_id in items}

    def vectors_for(self, chunk_ids: list[str]) -> dict[str, list[float]]:
        items = self._items()
        return {c: list(self._decode(items[c]["v"])) for c in chunk_ids if c in items}

    def source_chunk_ids(self, source_id: str) -> set[str]:
        return {
            chunk_id
            for chunk_id, item in self._items().items()
            if item.get("payload", {}).get("source_id") == source_id
        }

    def reset(self) -> int:
        removed = len(self._items())
        self._cache = {}
        self._version += 1
        self._dirty = True
        self._matrix_cache = None
        self._matrix_sig = None
        self._maybe_flush(force=True)
        return removed

    def all_vectors(self) -> list[tuple[str, list[float]]]:
        return [
            (chunk_id, list(self._decode(item["v"]))) for chunk_id, item in self._items().items()
        ]


class LanceDBVectorStore:
    TABLE = "chunks"

    COMPACT_AT_SMALL_FRAGMENTS = 64
    WARMUP_MAX_VECTORS = 10_000

    CLEANUP_OLDER_THAN = timedelta(hours=1)

    def __init__(self, directory: str | Path, settings: Any = None):
        from pheasant.config.schema import VectorStoreSettings
        from pheasant.search.vector_location import is_remote
        from pheasant.search.vector_resident import ResidentVectors

        self.remote = is_remote(directory)
        self.location = str(directory)
        self.directory = Path(directory) if not self.remote else None
        self.settings = settings if settings is not None else VectorStoreSettings()
        from pheasant.search import vector_ann

        vector_ann.configured(self.settings.ann_index)
        self._resident = (
            ResidentVectors(
                int(self.settings.resident_max_mb) * 1024 * 1024,
                dtype=getattr(self.settings, "resident_dtype", "float32"),
                rescore=int(getattr(self.settings, "resident_rescore", 4) or 4),
            )
            if self.settings.resident
            else None
        )
        self.maintenance: Any = None
        self._reconciled = False
        self._db = None
        self._handle: Any = None
        self._hold = True
        self._id_cache: set[str] | None = None
        self._id_cache_lock = threading.RLock()
        self._mutated = False

    def _database(self):
        if self._db is None:
            try:
                import lancedb
            except ModuleNotFoundError as exc:  # pragma: no cover - exercised w/o extra
                raise ModuleNotFoundError(
                    "search.vector_store.provider='lancedb' requires the optional "
                    "extra: pip install 'pheasant-kb[vector]'"
                ) from exc
            from pheasant.search.vector_location import storage_options

            if self.directory is not None:
                self.directory.mkdir(parents=True, exist_ok=True)
            options = storage_options(self.location)
            extra = {"storage_options": options} if options else {}
            try:
                self._db = lancedb.connect(
                    self.location, read_consistency_interval=timedelta(0), **extra
                )
            except TypeError:
                self._db = lancedb.connect(self.location, **extra)
                self._hold = False
        return self._db

    def _table(self):
        held = self._handle
        if held is not None:
            return held
        db = self._database()
        if self.TABLE not in db.table_names():
            return None
        try:
            table = db.open_table(self.TABLE)
        except Exception:
            if not self._park_torn_manifests():
                raise
            logger.warning(
                "LanceDB table %r had a torn (empty) version manifest; it was "
                "parked as *.torn and the table opened at its last complete "
                "version. Vectors that version lacks are re-embedded by the "
                "next sync.",
                self.TABLE,
            )
            table = db.open_table(self.TABLE)
        if self._hold:
            self._handle = table
        return table

    def _park_torn_manifests(self) -> bool:
        if self.directory is None:
            return False
        versions = self.directory / f"{self.TABLE}.lance" / "_versions"
        parked = False
        try:
            torn = [path for path in versions.glob("*.manifest") if path.stat().st_size == 0]
            for path in torn:
                path.rename(path.with_name(path.name + ".torn"))
                parked = True
        except OSError:
            logger.debug("Could not park torn LanceDB manifests in %s", versions, exc_info=True)
        return parked

    @staticmethod
    def _quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def _rows(self, columns: list[str], where: str | None = None) -> list[dict[str, Any]]:
        table = self._table()
        if table is None:
            return []
        try:
            query = table.search().select(columns)
            if where is not None:
                query = query.where(where)
            return query.limit(None).to_arrow().select(columns).to_pylist()
        except (AttributeError, TypeError, NotImplementedError):
            if where is not None:
                raise
            return table.to_arrow().select(columns).to_pylist()

    def upsert(
        self,
        chunk_ids: list[str],
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
    ) -> None:
        if not chunk_ids:
            return
        rows = [
            {
                "chunk_id": chunk_id,
                "vector": [float(value) for value in vector],
                "source_id": str(payload.get("source_id") or ""),
                "artifact_id": str(payload.get("artifact_id") or ""),
                "payload_json": json.dumps(payload, sort_keys=True, default=str),
            }
            for chunk_id, vector, payload in zip(chunk_ids, vectors, payloads, strict=True)
        ]
        self._mutated = True
        table = self._table()
        if table is None:
            created = self._database().create_table(self.TABLE, data=rows)
            self._handle = created if self._hold else None
            with self._id_cache_lock:
                self._id_cache = set(chunk_ids)
            return
        replaced = self.existing_ids(chunk_ids)
        if replaced:
            self.delete(chunk_ids=sorted(replaced))
        table.add(rows)
        with self._id_cache_lock:
            if self._id_cache is None:
                self._id_cache = set(chunk_ids)
            else:
                self._id_cache.update(chunk_ids)

    def delete(
        self,
        chunk_ids: list[str] | None = None,
        artifact_id: str | None = None,
    ) -> int:
        table = self._table()
        if table is None:
            return 0
        self._mutated = True
        before = table.count_rows()
        ids = list(chunk_ids or [])
        for start in range(0, len(ids), 500):
            quoted = ", ".join(self._quote(chunk_id) for chunk_id in ids[start : start + 500])
            table.delete(f"chunk_id IN ({quoted})")
        if artifact_id is not None:
            table.delete(f"artifact_id = {self._quote(artifact_id)}")
        removed = before - table.count_rows()
        with self._id_cache_lock:
            if artifact_id is not None:
                self._id_cache = None
            elif self._id_cache is not None:
                self._id_cache.difference_update(ids)
        return removed

    def search(
        self, query_vec: list[float], k: int, scope: Any = None
    ) -> list[tuple[str, float, dict[str, Any]]]:
        if k < 1:
            return []
        if scope is not None and scope.empty:
            return []
        held = self._handle
        try:
            return self._search(self._table(), query_vec, k, scope)
        except Exception:
            if held is None:
                raise
            self._handle = None
            return self._search(self._table(), query_vec, k, scope)

    def _search(
        self, table: Any, query_vec: list[float], k: int, scope: Any = None
    ) -> list[tuple[str, float, dict[str, Any]]]:
        if table is None:
            return []
        if self._resident is not None and not pressure.vectors_from_disk():
            held = self._resident.search(table, query_vec, k, scope)
            if held is not None:
                return held
        from pheasant.search import vector_ann

        where = scope.where() if scope is not None else None
        hits = vector_ann.query_table(table, query_vec, k, self.settings, where=where)
        return [
            (
                hit["chunk_id"],
                1.0 - float(hit.get("_distance") or 0.0),
                json.loads(hit.get("payload_json") or "{}"),
            )
            for hit in hits
        ]

    def warm(self) -> bool:
        if self._resident is not None:

            def current() -> Any:
                try:
                    return self._table()
                except Exception:  # noqa: BLE001 - not created yet, or mid re-create
                    return None

            self._resident.warm(current)
        table = self._table()
        if table is None:
            return False
        rows = table.count_rows()
        if rows <= 0 or rows > self.WARMUP_MAX_VECTORS:
            return False
        width = getattr(table.schema.field("vector").type, "list_size", None)
        if not width:
            return False
        probe = [0.0] * int(width)
        probe[0] = 1.0
        table.search(probe).distance_type("cosine").limit(1).to_list()
        return True

    def count(self) -> int:
        table = self._table()
        return 0 if table is None else table.count_rows()

    def dimensions(self) -> int | None:
        table = self._table()
        if table is None:
            return None
        vector_type = table.schema.field("vector").type
        width = getattr(vector_type, "list_size", None)
        return int(width) if width is not None else None

    def chunk_ids(self) -> set[str]:
        return {str(row["chunk_id"]) for row in self._rows(["chunk_id"])}

    def existing_ids(self, chunk_ids: list[str]) -> set[str]:
        with self._id_cache_lock:
            if self._id_cache is None:
                self._id_cache = {row["chunk_id"] for row in self._rows(["chunk_id"])}
            return set(chunk_ids).intersection(self._id_cache)

    def vectors_for(self, chunk_ids: list[str]) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        for start in range(0, len(chunk_ids), 500):
            quoted = ", ".join(self._quote(c) for c in chunk_ids[start : start + 500])
            for row in self._rows(["chunk_id", "vector"], where=f"chunk_id IN ({quoted})"):
                found[row["chunk_id"]] = [float(value) for value in row["vector"]]
        return found

    def source_chunk_ids(self, source_id: str) -> set[str]:
        try:
            rows = self._rows(["chunk_id"], where=f"source_id = {self._quote(source_id)}")
        except (AttributeError, TypeError, NotImplementedError):
            return {
                row["chunk_id"]
                for row in self._rows(["chunk_id", "source_id"])
                if row["source_id"] == source_id
            }
        return {row["chunk_id"] for row in rows}

    def reset(self) -> int:
        table = self._table()
        if table is None:
            return 0
        removed = table.count_rows()
        self._handle = None
        self._database().drop_table(self.TABLE)
        with self._id_cache_lock:
            self._id_cache = set()
        return removed

    def version(self) -> int | None:
        table = self._table()
        return None if table is None else int(table.version)

    def covers(self, version: int | None) -> bool:
        if version is None or self._resident is None:
            return True
        held = self._resident.held_version()
        if held is None:
            return True
        table = self._table()
        return table is None or self._resident.catch_up(table, int(version))

    def index_backlog(self) -> int | None:
        from pheasant.search import vector_ann

        table = self._table()
        index = vector_ann._vector_index(table) if table is not None else None
        stats = table.index_stats(index.name) if index is not None else None
        return int(getattr(stats, "num_unindexed_rows", 0) or 0) if stats else None

    def flush(self) -> None:
        if self.maintenance is not None:
            if self._mutated or not self._reconciled:
                if self._table() is not None:
                    self.maintenance.request()
                    self._mutated, self._reconciled = False, True
            return
        mutated, self._mutated = self._mutated, False
        if not mutated and self._reconciled:
            return
        table = self._table()
        if table is None:
            return
        if mutated:
            self._compact(table)
        from pheasant.search import vector_ann

        vector_ann.reconcile(table, self.settings)
        self._reconciled = True

    def _compact(self, table: Any) -> None:
        try:
            stats = table.stats()
            fragments = (stats.get("fragment_stats") or {}) if isinstance(stats, dict) else {}
            small = int(fragments.get("num_small_fragments") or 0)
            if small < self.COMPACT_AT_SMALL_FRAGMENTS:
                return
            started = time.monotonic()
            table.optimize(cleanup_older_than=self.CLEANUP_OLDER_THAN)
            logger.info(
                "Compacted the vector store: %d small fragments in %.2fs",
                small,
                time.monotonic() - started,
            )
        except Exception:  # noqa: BLE001 - maintenance must not fail a sync
            logger.warning("Vector store compaction failed; continuing", exc_info=True)

    def all_vectors(self) -> list[tuple[str, list[float]]]:
        return [
            (row["chunk_id"], [float(value) for value in row["vector"]])
            for row in self._rows(["chunk_id", "vector"])
        ]


class VectorSearcher:
    _QUERY_CACHE_SIZE = 256
    _QUERY_INFLIGHT_MAX = 256

    def __init__(self, embedder: Embedder, store: VectorStore, state: StateStore):
        self.embedder = embedder
        self.store = store
        self.state = state
        self._query_cache: dict[tuple, list[float]] = {}
        self._query_inflight: dict[tuple, Future[list[float]]] = {}
        self._query_cache_lock = threading.RLock()

    def embedding_identity(self) -> tuple:
        embedder = self.embedder
        return (
            str(getattr(embedder, "provider", type(embedder).__name__)),
            str(getattr(embedder, "base_url", "")),
            str(getattr(embedder, "model", type(embedder).__name__)),
            getattr(embedder, "dimensions", getattr(embedder, "dim", None)),
        )

    def cached_query_vector(self, query: str) -> list[float] | None:
        with self._query_cache_lock:
            return self._query_cache.get(self._query_key(query))

    def seed_query_vector(self, query: str, vector: list[float]) -> None:
        with self._query_cache_lock:
            key = self._query_key(query)
            if key not in self._query_cache and len(self._query_cache) >= self._QUERY_CACHE_SIZE:
                self._query_cache.pop(next(iter(self._query_cache)), None)
            self._query_cache[key] = list(vector)

    def _query_key(self, query: str) -> tuple:
        provider, base_url, model, dimensions = self.embedding_identity()
        return (provider, base_url, model, query, dimensions)

    def embed_query(self, query: str) -> list[float]:
        return self.embed_queries([query])[0]

    def embed_queries(self, queries: list[str]) -> list[list[float]]:
        started = time.perf_counter()
        try:
            return self._embed_query_batch(queries)
        finally:
            from pheasant.request_budget import record_active_timing

            record_active_timing(
                "query_embedding",
                time.perf_counter() - started,
                query_count=len(queries),
            )

    def _embed_query_batch(self, queries: list[str]) -> list[list[float]]:
        if not queries:
            return []

        unique = list(dict.fromkeys(queries))
        keys = {query: self._query_key(query) for query in unique}
        metrics = _ACTIVE_QUERY_EMBEDDING_METRICS.get()
        if metrics is not None:
            prior = next(
                (metrics.prior_failure(keys[q]) for q in unique if metrics.prior_failure(keys[q])),
                None,
            )
            if prior is not None:
                raise prior
        with self._query_cache_lock:
            vectors = {
                query: self._query_cache[keys[query]]
                for query in unique
                if keys[query] in self._query_cache
            }
            owners: list[str] = []
            waiting: dict[str, Future[list[float]]] = {}
            untracked_owners: set[str] = set()
            for query in unique:
                if query in vectors:
                    continue
                future = self._query_inflight.get(keys[query])
                if future is None:
                    if len(self._query_inflight) < self._QUERY_INFLIGHT_MAX:
                        future = Future()
                        self._query_inflight[keys[query]] = future
                    else:
                        untracked_owners.add(query)
                    owners.append(query)
                else:
                    waiting[query] = future
        if metrics is not None:
            metrics.add("cache_hits", len(vectors))
            metrics.add("fresh_misses", len(owners))
            metrics.add("singleflight_waits", len(waiting))
        if owners:
            started = time.perf_counter()
            try:
                embed = getattr(self.embedder, "embed_queries", None) or self.embedder.embed
                embedded = embed(owners)
                if len(embedded) != len(owners):
                    raise ValueError(
                        "Embedding provider returned an unexpected number of query vectors"
                    )
                with self._query_cache_lock:
                    for query, vector in zip(owners, embedded, strict=True):
                        key = keys[query]
                        if len(self._query_cache) >= self._QUERY_CACHE_SIZE:
                            self._query_cache.pop(next(iter(self._query_cache)), None)
                        self._query_cache[key] = vector
                        vectors[query] = vector
                        future = self._query_inflight.pop(key, None)
                        if future is not None:
                            future.set_result(vector)
            except BaseException as exc:
                if metrics is not None:
                    metrics.add("failed", len(owners))
                    metrics.remember_failure([keys[query] for query in owners], exc)
                with self._query_cache_lock:
                    for query in owners:
                        future = self._query_inflight.pop(keys[query], None)
                        if future is not None:
                            future.set_exception(exc)
                raise
            finally:
                if metrics is not None:
                    metrics.add("elapsed_seconds", time.perf_counter() - started)
        wait_timeout = float(getattr(self.embedder, "timeout", 30.0) or 30.0)
        for query, future in waiting.items():
            from concurrent.futures import TimeoutError as FutureTimeoutError

            from pheasant.request_budget import DeadlineExceeded, remaining_seconds

            remaining = remaining_seconds()
            timeout = wait_timeout if remaining is None else min(wait_timeout, remaining)
            if timeout <= 0:
                raise DeadlineExceeded("assistant request deadline exceeded")
            try:
                vectors[query] = future.result(timeout=timeout)
            except FutureTimeoutError as exc:
                remaining = remaining_seconds()
                if remaining is not None and remaining <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded") from exc
                raise TimeoutError(
                    "shared query embedding did not finish before its timeout"
                ) from exc
        return [vectors[query] for query in queries]

    def search(
        self,
        query: str,
        source_name: str | None = None,
        max_results: int = 10,
        *,
        overfetch: float = DEFAULT_FILTER_OVERFETCH,
        source_names: list[str] | None = None,
        exclude_sources: list[str] | None = None,
        keep: Callable[[list[str]], Collection[str]] | None = None,
    ) -> list[dict[str, Any]]:
        if not (query or "").strip():
            return []
        held = copy.copy(self)
        query_vec = held.embed_query(query)
        if not any(query_vec):
            return []
        from pheasant.search.vector_scope import VectorScope

        scope = VectorScope.from_criteria(source_name, source_names, exclude_sources)
        if scope is None:
            hits = held.store.search(query_vec, k=max_results)
        elif scope.empty:
            return []
        else:
            try:
                hits = held.store.search(query_vec, k=max_results, scope=scope)
            except TypeError:
                fetch = max(max_results, int(max_results * overfetch))
                hits = held.store.search(query_vec, k=fetch)
            hits = [hit for hit in hits if scope.admits(hit[2].get("source_id"))]
        hits = hits[:max_results]
        if keep is not None:
            admitted = {"", *keep([str(hit[2].get("artifact_id") or "") for hit in hits])}
            hits = [hit for hit in hits if str(hit[2].get("artifact_id") or "") in admitted]
        if not hits:
            return []
        placeholders = ",".join("?" for _ in hits)
        rows = self.state.rows(
            f"""SELECT chunks.id AS chunk_id, chunks.source_id, chunks.artifact_id,
                       artifacts.relative_path AS relative_path, chunks.heading_path,
                       chunks.text, chunks.start_line, chunks.end_line,
                       artifacts.path AS absolute_path
                FROM chunks JOIN artifacts ON artifacts.id = chunks.artifact_id
                WHERE chunks.id IN ({placeholders})""",
            tuple(chunk_id for chunk_id, _, _ in hits),
        )
        by_id = {row["chunk_id"]: row for row in rows}
        results: list[dict[str, Any]] = []
        for chunk_id, similarity, _payload in hits:
            row = by_id.get(chunk_id)
            if row is None:
                continue
            score = max(0.0, min(1.0, (1.0 + similarity) / 2.0))
            results.append(_row_result(row, len(results) + 1, score, "Vector similarity"))
        return results


def build_embedder(settings: EmbeddingsSettings) -> Embedder:
    provider = (settings.provider or "").lower()
    if provider == "stub":
        return StubEmbedder(dim=settings.dimensions, model=settings.model)
    if provider in {"openai-spec", "openai"}:
        return OpenAISpecEmbedder(
            base_url=settings.base_url,
            model=settings.model,
            api_key_env=settings.api_key_env,
            dimensions=settings.dimensions,
            batch_size=settings.batch_size,
            timeout=float(getattr(settings, "timeout_seconds", 30.0)),
            max_retries=getattr(settings, "max_retries", 4),
            retry_backoff_seconds=getattr(settings, "retry_backoff_seconds", 1.0),
            rate_limit_max_wait_seconds=getattr(settings, "rate_limit_max_wait_seconds", 300.0),
        )
    raise ValueError(
        f"Unsupported search.embeddings.provider {settings.provider!r}; "
        "expected 'openai-spec' or 'stub'"
    )


def build_vector_store(config: PheasantConfig) -> VectorStore:
    from pheasant.search.vector_location import space_for

    store = _open_store(config)
    store.space = space_for(config)
    return store


def _open_store(config: PheasantConfig) -> VectorStore:
    from pheasant.search.vector_location import location_for

    settings = config.search.vector_store
    provider = (settings.provider or "lancedb").lower()
    location = location_for(config)
    if provider == "numpy":
        if not isinstance(location, Path):
            raise ValueError(
                "search.vector_store.uri needs provider 'lancedb'; the numpy store is a local file"
            )
        return NumpyVectorStore(location)
    if provider == "lancedb":
        return LanceDBVectorStore(location, settings)
    raise ValueError(
        f"Unsupported search.vector_store.provider {settings.provider!r}; "
        "expected 'lancedb' or 'numpy'"
    )


VECTOR_STORE_PROVIDERS: tuple[tuple[str, str, str | None], ...] = (
    ("numpy", "Flat file (numpy)", None),
    ("lancedb", "LanceDB", "pip install 'pheasant-kb[vector]'"),
)


def vector_store_available(provider: str) -> bool:
    name = (provider or "").lower()
    if name == "numpy":
        return True
    if name == "lancedb":
        try:
            return importlib.util.find_spec("lancedb") is not None
        except (ImportError, ValueError):
            return False
    return False


def vector_indexer_from_config(
    config: PheasantConfig, *, background: bool = False, state: StateStore | None = None
) -> VectorIndexer | None:
    settings = config.search.embeddings
    if not settings.enabled:
        return None
    try:
        store = build_vector_store(config)
        if state and isinstance(store, LanceDBVectorStore) and config.sync.queue.enabled:
            from pheasant.search.vector_maintenance import Maintenance

            store.maintenance = Maintenance(state, store)
        return VectorIndexer(
            build_embedder(settings),
            store,
            max_parallel_embeddings=getattr(config.sync.concurrency, "max_parallel_embeddings", 1),
            background=background,
            donors=chunk_donors(state) if state is not None and settings.reuse_vectors else None,
        )
    except ValueError as exc:
        logger.warning("Vector search disabled: %s", exc)
        return None


def vector_searcher_from_config(
    config: PheasantConfig,
    state: StateStore,
) -> VectorSearcher | None:
    indexer = vector_indexer_from_config(config)
    if indexer is None:
        return None
    settings = config.search.embeddings
    query_settings = replace(
        settings,
        timeout_seconds=(settings.query_timeout_seconds or settings.timeout_seconds),
        max_retries=(
            settings.query_max_retries
            if settings.query_max_retries is not None
            else settings.max_retries
        ),
        rate_limit_max_wait_seconds=(
            settings.query_rate_limit_max_wait_seconds
            if settings.query_rate_limit_max_wait_seconds is not None
            else settings.rate_limit_max_wait_seconds
        ),
    )
    return VectorSearcher(build_embedder(query_settings), indexer.store, state)
