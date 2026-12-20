from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

READ_AT_LEAST: ContextVar[int | None] = ContextVar("pheasant_vectors_at_least", default=None)


@contextmanager
def reading_at_least(version: int | None) -> Iterator[None]:
    token = READ_AT_LEAST.set(int(version) if version is not None else None)
    try:
        yield
    finally:
        READ_AT_LEAST.reset(token)


COLUMNS = ["chunk_id", "payload_json", "vector", "source_id"]

INT8_BLOCK_ROWS = 8192

RELOAD_MIN_SECONDS = 10.0

DELTA_MAX_SHARE = 0.25

DELTA_FETCH_BATCH = 400

LOAD_NICENESS = 19

REFRESH_SECONDS = 10.0


SPARE_SHARE = 0.25
SPARE_MIN_ROWS = 4096

DEAD_MAX_SHARE = 0.10


def _available_memory(root: Path = Path("/sys/fs/cgroup")) -> int | None:
    for limit_file, used_file in (
        ("memory.max", "memory.current"),
        ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes"),
    ):
        try:
            limit = int((root / limit_file).read_text().strip())
            used = int((root / used_file).read_text().strip())
            if 0 < limit < 2**60:
                return max(0, limit - used - max(128 * 1024**2, limit // 10))
        except (OSError, ValueError):
            continue
    return None


class _Snapshot:
    __slots__ = (
        "version",
        "ids",
        "payloads",
        "matrix",
        "n",
        "alive",
        "position",
        "scales",
        "codes",
        "names",
    )

    def __init__(
        self,
        version: int,
        ids: list[str],
        payloads: list[str],
        matrix: np.ndarray,
        n: int | None = None,
        alive: np.ndarray | None = None,
        position: dict[str, int] | None = None,
        scales: np.ndarray | None = None,
        codes: np.ndarray | None = None,
        names: dict[str, int] | None = None,
    ):
        self.version = version
        self.scales = scales
        self.codes = codes
        self.names = names if names is not None else {}
        self.ids = ids
        self.payloads = payloads
        self.matrix = matrix
        self.n = len(ids) if n is None else n
        self.alive = alive
        self.position = (
            position if position is not None else {chunk_id: i for i, chunk_id in enumerate(ids)}
        )

    @property
    def live(self) -> int:
        return len(self.position)


class ResidentVectors:
    def __init__(
        self,
        max_bytes: int,
        *,
        background: bool = True,
        dtype: str = "float32",
        rescore: int = 4,
    ):
        self.max_bytes = int(max_bytes)
        self.background = background
        self.dtype = dtype if dtype in {"float32", "int8"} else "float32"
        self.rescore = max(1, int(rescore))
        self._snapshot: _Snapshot | None = None
        self._lock = threading.Lock()
        self._loading: int | None = None
        self._oversized: int | None = None
        self._last_load: float | None = None
        self._refresher: threading.Thread | None = None

    def _bytes_for(self, table: Any) -> int:
        width = getattr(table.schema.field("vector").type, "list_size", None) or 0
        if self.dtype == "int8":
            return int(table.count_rows()) * (int(width) + 4)
        return int(table.count_rows()) * int(width) * 4

    def _load(self, table: Any, version: int) -> None:
        if self.background:
            _yield_cpu()
        started = time.monotonic()
        try:
            vector_bytes = self._bytes_for(table)
            if vector_bytes > self.max_bytes:
                self._oversized = version
                with self._lock:
                    self._snapshot = None
                logger.info(
                    "Vector table v%s exceeds search.vector_store.resident_max_mb; "
                    "searching it on disk",
                    version,
                )
                return
            with self._lock:
                held = self._snapshot
            snapshot = _delta(table, version, held) if held is not None else None
            how = "updated" if snapshot is not None else "loaded"
            if snapshot is None:
                available = _available_memory()
                transit = (
                    int(table.count_rows())
                    * int(getattr(table.schema.field("vector").type, "list_size", None) or 0)
                    * 4
                )
                if available is not None and 6 * max(vector_bytes, transit // 2) > available:
                    self._oversized = version
                    with self._lock:
                        self._snapshot = None
                    logger.info(
                        "Resident vector reload exceeds container headroom; searching on disk"
                    )
                    return
                snapshot = _full(table, version, self.dtype)
            with self._lock:
                self._snapshot = snapshot
            logger.info(
                "Holding %d vectors resident (v%s, %.0f MB), %s in %.2fs",
                snapshot.live,
                version,
                snapshot.matrix[: snapshot.n].nbytes / 1e6,
                how,
                time.monotonic() - started,
            )
        except Exception:  # noqa: BLE001 - an optimisation; the disk scan still answers
            logger.warning("Loading resident vectors failed; searching on disk", exc_info=True)
        finally:
            with self._lock:
                self._loading = None

    def _ensure(self, table: Any) -> _Snapshot | None:
        version = int(table.version)
        now = time.monotonic()
        with self._lock:
            held = self._snapshot
            if held is not None and held.version == version:
                return held
            if self._oversized == version or self._loading is not None:
                return held
            if (
                self.background
                and held is not None
                and self._last_load is not None
                and now - self._last_load < RELOAD_MIN_SECONDS
            ):
                return held
            self._loading = version
            self._last_load = now
        if not self.background:
            self._load(table, version)
            with self._lock:
                return self._snapshot
        threading.Thread(
            target=self._load, args=(table, version), name="resident-vectors", daemon=True
        ).start()
        return held

    def warm(self, table_fn: Callable[[], Any]) -> None:
        if not self.background or self._refresher is not None:
            return

        def refresh() -> None:
            while True:
                try:
                    table = table_fn()
                    if table is not None:
                        self._ensure(table)
                except Exception:  # noqa: BLE001 - a missed beat costs one window
                    logger.debug("resident vector refresh failed", exc_info=True)
                time.sleep(REFRESH_SECONDS)

        self._refresher = threading.Thread(
            target=refresh, name="resident-vectors-refresh", daemon=True
        )
        self._refresher.start()

    def held_version(self) -> int | None:
        with self._lock:
            return None if self._snapshot is None else self._snapshot.version

    def catch_up(self, table: Any, version: int) -> bool:
        with self._lock:
            held = self._snapshot
            if held is not None and held.version >= version:
                return True
            if self._loading is not None or held is None:
                return False
            current = int(table.version)
            self._loading = current
            self._last_load = time.monotonic()
        threading.Thread(
            target=self._load, args=(table, current), name="resident-vectors", daemon=True
        ).start()
        return False

    def search(
        self, table: Any, query_vec: list[float], k: int, scope: Any = None
    ) -> list[tuple[str, float, dict[str, Any]]] | None:
        snapshot = self._ensure(table)
        if snapshot is None or not snapshot.live:
            return None
        floor = READ_AT_LEAST.get()
        if floor is not None and snapshot.version < floor:
            return None
        rows = snapshot.matrix[: snapshot.n]
        query = np.asarray(query_vec, dtype=np.float32)
        if query.shape[0] != rows.shape[1]:
            return None
        norm = float(np.linalg.norm(query))
        if norm == 0.0:
            return []
        unit = query / norm
        scores = _scores(snapshot, unit)
        if snapshot.alive is not None:
            scores[~snapshot.alive] = -np.inf
        candidates = snapshot.live
        if scope is not None:
            if snapshot.codes is None:
                return None
            admitted = _admitted_mask(snapshot, scope)
            scores[~admitted] = -np.inf
            if snapshot.alive is not None:
                admitted = admitted & snapshot.alive
            candidates = int(admitted.sum())
            if candidates == 0:
                return []
        wanted = min(k, candidates)
        if snapshot.scales is not None:
            wanted = min(candidates, k * self.rescore)
        top = np.argpartition(-scores, wanted - 1)[:wanted]
        top = top[np.argsort(-scores[top], kind="stable")]
        if snapshot.scales is not None:
            exact = _rescore(table, [snapshot.ids[i] for i in top], unit)
            if exact is not None:
                order = sorted(
                    range(len(top)),
                    key=lambda j: -exact.get(snapshot.ids[top[j]], float(scores[top[j]])),
                )
                top = top[order]
                scores = scores.copy()
                for i in top:
                    scores[i] = exact.get(snapshot.ids[i], float(scores[i]))
            top = top[: min(k, candidates)]
        return [
            (
                snapshot.ids[i],
                float(scores[i]),
                json.loads(snapshot.payloads[i] or "{}"),
            )
            for i in top
        ]


def _scores(snapshot: _Snapshot, unit: np.ndarray) -> np.ndarray:
    rows = snapshot.matrix[: snapshot.n]
    if snapshot.scales is None:
        return rows @ unit
    out = np.empty(snapshot.n, dtype=np.float32)
    for start in range(0, snapshot.n, INT8_BLOCK_ROWS):
        block = rows[start : start + INT8_BLOCK_ROWS].astype(np.float32)
        out[start : start + len(block)] = block @ unit
    out *= snapshot.scales[: snapshot.n]
    return out


def _admitted_mask(snapshot: _Snapshot, scope: Any) -> np.ndarray:
    codes = snapshot.codes[: snapshot.n]
    names = snapshot.names
    if scope.include is not None:
        wanted = [names[name] for name in scope.include if name in names]
        mask = np.isin(codes, np.asarray(wanted, dtype=codes.dtype))
    else:
        mask = np.ones(snapshot.n, dtype=bool)
    if scope.exclude:
        dropped = [names[name] for name in scope.exclude if name in names]
        if dropped:
            mask &= ~np.isin(codes, np.asarray(dropped, dtype=codes.dtype))
    return mask


def _rescore(table: Any, chunk_ids: list[str], unit: np.ndarray) -> dict[str, float] | None:
    if not chunk_ids:
        return {}
    try:
        exact: dict[str, float] = {}
        for start in range(0, len(chunk_ids), DELTA_FETCH_BATCH):
            batch = chunk_ids[start : start + DELTA_FETCH_BATCH]
            quoted = ", ".join("'" + chunk_id.replace("'", "''") + "'" for chunk_id in batch)
            arrow = (
                table.search()
                .where(f"chunk_id IN ({quoted})")
                .select(["chunk_id", "vector"])
                .limit(None)
            ).to_arrow()
            if not arrow.num_rows:
                continue
            rows = _unit_rows(arrow.column("vector").combine_chunks(), arrow.num_rows)
            for chunk_id, score in zip(
                arrow.column("chunk_id").to_pylist(), rows @ unit, strict=True
            ):
                exact[chunk_id] = float(score)
        return exact
    except Exception:  # noqa: BLE001 - the approximate order is still an answer
        logger.debug("int8 re-score failed; keeping the approximate order", exc_info=True)
        return None


def _quantize(matrix: np.ndarray, out: np.ndarray, scales: np.ndarray) -> None:
    for start in range(0, len(matrix), INT8_BLOCK_ROWS):
        block = matrix[start : start + INT8_BLOCK_ROWS]
        peak = np.abs(block).max(axis=1) if block.size else np.zeros(0, np.float32)
        peak[peak == 0.0] = 1.0
        factor = peak / 127.0
        out[start : start + len(block)] = np.rint(block / factor[:, None]).astype(np.int8)
        scales[start : start + len(block)] = factor


def _source_codes(sources: list[Any], names: dict[str, int], out: np.ndarray, at: int = 0) -> None:
    for offset, name in enumerate(sources):
        key = str(name or "")
        code = names.get(key)
        if code is None:
            code = names[key] = len(names)
        out[at + offset] = code


def _full(table: Any, version: int, dtype: str = "float32") -> _Snapshot:
    columns = COLUMNS if "source_id" in table.schema.names else COLUMNS[:3]
    arrow = table.search().select(columns).limit(None).to_arrow()
    ids = arrow.column("chunk_id").to_pylist()
    payloads = arrow.column("payload_json").to_pylist()
    spare = max(SPARE_MIN_ROWS, int(len(ids) * SPARE_SHARE))
    capacity = len(ids) + spare
    flat = arrow.column("vector").combine_chunks()
    codes = names = None
    if "source_id" in columns:
        names = {}
        codes = np.zeros(capacity, dtype=np.int32)
        _source_codes(arrow.column("source_id").to_pylist(), names, codes)
    if dtype == "int8":
        unit = _unit_rows(flat, len(ids))
        width = unit.shape[1] if unit.ndim == 2 else flat.type.list_size
        matrix = np.zeros((capacity, width), dtype=np.int8)
        scales = np.ones(capacity, dtype=np.float32)
        _quantize(unit, matrix, scales)
        del unit
        return _Snapshot(version, ids, payloads, matrix, scales=scales, codes=codes, names=names)
    matrix = _unit_rows(flat, len(ids), capacity=capacity)
    return _Snapshot(version, ids, payloads, matrix, codes=codes, names=names)


def _delta(table: Any, version: int, held: _Snapshot) -> _Snapshot | None:
    try:
        current = table.search().select(["chunk_id"]).limit(None).to_arrow()
        ids_now = current.column("chunk_id").to_pylist()
        now = set(ids_now)
        if len(now) != len(ids_now):
            return None
        removed = [chunk_id for chunk_id in held.position if chunk_id not in now]
        added = [chunk_id for chunk_id in ids_now if chunk_id not in held.position]
        if not removed and not added:
            return _Snapshot(
                version,
                held.ids,
                held.payloads,
                held.matrix,
                held.n,
                held.alive,
                held.position,
                held.scales,
                held.codes,
                held.names,
            )
        if len(removed) + len(added) > DELTA_MAX_SHARE * max(1, held.live):
            return None
        if held.n + len(added) > held.matrix.shape[0]:
            return None
        dead = held.n - held.live + len(removed)
        if dead > DEAD_MAX_SHARE * max(1, held.n + len(added)):
            return None
        new_ids: list[str] = []
        new_payloads: list[str] = []
        at = held.n
        columns = COLUMNS if held.codes is not None else COLUMNS[:3]
        names = dict(held.names)
        for start in range(0, len(added), DELTA_FETCH_BATCH):
            batch = added[start : start + DELTA_FETCH_BATCH]
            quoted = ", ".join("'" + chunk_id.replace("'", "''") + "'" for chunk_id in batch)
            arrow = (
                table.search().where(f"chunk_id IN ({quoted})").select(columns).limit(None)
            ).to_arrow()
            rows = _unit_rows(arrow.column("vector").combine_chunks(), arrow.num_rows)
            if held.scales is not None:
                _quantize(
                    rows,
                    held.matrix[at : at + arrow.num_rows],
                    held.scales[at : at + arrow.num_rows],
                )
            else:
                held.matrix[at : at + arrow.num_rows] = rows
            if held.codes is not None:
                _source_codes(arrow.column("source_id").to_pylist(), names, held.codes, at)
            at += arrow.num_rows
            new_ids.extend(arrow.column("chunk_id").to_pylist())
            new_payloads.extend(arrow.column("payload_json").to_pylist())
        if sorted(new_ids) != sorted(added):
            return None
        n = held.n + len(new_ids)
        alive = np.ones(n, dtype=bool)
        if held.alive is not None:
            alive[: held.n] = held.alive
        position = dict(held.position)
        for chunk_id in removed:
            alive[position.pop(chunk_id)] = False
        for offset, chunk_id in enumerate(new_ids):
            position[chunk_id] = held.n + offset
        return _Snapshot(
            version,
            held.ids + new_ids,
            held.payloads + new_payloads,
            held.matrix,
            n,
            alive if not alive.all() else None,
            position,
            held.scales,
            held.codes,
            names if held.codes is not None else None,
        )
    except Exception:  # noqa: BLE001 - the full read is always the answer
        logger.debug("resident vector delta failed; reading in full", exc_info=True)
        return None


def _yield_cpu() -> None:
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), LOAD_NICENESS)
    except (AttributeError, OSError):
        pass


def _unit_rows(flat: Any, rows: int, *, capacity: int | None = None) -> np.ndarray:
    width = flat.type.list_size
    values = flat.values.to_numpy(zero_copy_only=False)
    buffer = np.empty((max(rows, capacity or rows), width), dtype=np.float32)
    matrix = buffer[:rows]
    matrix[...] = values.reshape(rows, width)
    norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))
    norms[norms == 0.0] = 1.0
    matrix *= (1.0 / norms)[:, None]
    return buffer if capacity else matrix
