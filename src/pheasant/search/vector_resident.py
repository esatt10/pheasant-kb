"""An exact nearest-neighbour scan held in memory, for a LanceDB table that fits.

LanceDB with no ANN index answers a query by reading every vector from its
files: 280 ms p50 for 60,509 x 1536-d vectors on one core (the pheasant-kb
api tier), and compaction made it slower, not faster. The same top-k as one
float32 matrix-vector product is 34 ms with an identical result set, because
the matrix is already decoded and contiguous and BLAS reads it at memory
bandwidth. The price is residency -- 4 bytes x dimensions per vector, 372 MB
at that size -- which is why it is opt-in (``search.vector_store.resident``)
and capped (``resident_max_mb``): a region over the cap keeps the disk scan.

Exact, not approximate: the result is the same set LanceDB returns, so turning
this on changes latency and nothing else a caller can observe. The ANN index
(``vector_ann``) is the other trade, for a corpus too large to hold.

Freshness follows the table's version. A search on a newer version than the
one held starts a background reload and answers from the held copy until it
lands, so a write costs readers one stale answer window (seconds) rather than
a blocked request; the vector arm already skips hits whose chunk is gone.

**No query waits for a load.** The first version loaded the table inside
whichever request arrived first -- 37.9 s for one question on the lab, after
every restart -- and reloaded the whole table on every new version, which an
indexing source produces every few seconds, so back-to-back reloads competed
on the api tier's one core with the queries they were meant to speed up. Now:

* a serving process calls :meth:`ResidentVectors.warm` at boot, which loads in
  the background and then keeps the copy current from a refresher thread;
* until a copy exists, ``search`` returns ``None`` and the store answers from
  LanceDB (its ANN index when one is configured) rather than blocking;
* a newer version starts a reload at most every :data:`RELOAD_MIN_SECONDS`,
  so an indexing burst costs one reload per window, not one per write;
* the decode is a zero-copy view and an in-place normalise (`_unit_rows`).

**A new version is a delta, not a reload** (`_delta`). Chunk ids are
content-addressed -- the text's hash is part of the id -- so an id that is in
both versions names the same text and therefore the same vector, and the only
changes between two versions are ids added and ids removed. A refresh reads the
id column alone, diffs it against the held copy, fetches just the added rows
and drops the removed ones: the same rows a full read produces, for a fraction
of it. A change too large to be a delta (a new model, a rebuilt source) falls
back to the full read, as does anything unexpected. The loading thread also
lowers its own priority (`_yield_cpu`), so on a small api tier a refresh takes
the CPU only when a request is not using it.
"""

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

#: The oldest table version a search may answer from: a reader holding a
#: write token (`services/visibility.py`) sets it to the Lance version that
#: write's commit recorded, and a held copy older than that is not used --
#: the store reads the table itself, which is always current.
READ_AT_LEAST: ContextVar[int | None] = ContextVar("pheasant_vectors_at_least", default=None)


@contextmanager
def reading_at_least(version: int | None) -> Iterator[None]:
    """Searches inside read vectors no older than ``version``."""

    token = READ_AT_LEAST.set(int(version) if version is not None else None)
    try:
        yield
    finally:
        READ_AT_LEAST.reset(token)


#: The columns a resident copy holds. Never ``payload_json``'s parse: payloads
#: are ~180 bytes and only the top k are decoded per query.
COLUMNS = ["chunk_id", "payload_json", "vector", "source_id"]

#: Rows upcast per block when scoring an int8 copy: bounds the float32
#: scratch to ~50 MB at 1536-d whatever the table holds.
INT8_BLOCK_ROWS = 8192

#: The shortest gap between two reloads. While a source indexes, the table
#: gains a version every few seconds; reloading per version spent the api
#: tier's CPU on copies nobody read before the next one replaced them.
RELOAD_MIN_SECONDS = 10.0

#: A delta larger than this share of the held rows is read in full instead:
#: past it, fetching the added rows by id costs about what one scan does.
DELTA_MAX_SHARE = 0.25

#: Ids per ``chunk_id IN (...)`` fetch of a delta's added rows.
DELTA_FETCH_BATCH = 400

#: The niceness a loading thread takes. Linux schedules each thread on its
#: own, so this ranks a refresh below the request threads within the
#: container's CPU quota, rather than splitting the quota with them.
LOAD_NICENESS = 19

#: How often the refresher started by :meth:`ResidentVectors.warm` looks for
#: a newer version. One ``table.version`` read; the reload itself is throttled.
REFRESH_SECONDS = 10.0


#: Spare rows a full load leaves after the live ones, as a share of them (and
#: at least SPARE_MIN_ROWS): what a delta appends into without copying.
SPARE_SHARE = 0.25
SPARE_MIN_ROWS = 4096

#: Dead rows -- removed by a delta, still occupying their slot -- past this
#: share of a snapshot make the next refresh a full load, which compacts.
DEAD_MAX_SHARE = 0.10


def _available_memory(root: Path = Path("/sys/fs/cgroup")) -> int | None:
    """Container headroom, including a reserve for requests and other threads."""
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
    """One table version, decoded: unit-norm rows, ids and raw payloads.

    ``matrix`` is a buffer with spare capacity, of which rows ``[:n]`` belong to
    this snapshot; ``alive`` marks which of those are still in the table (None:
    all of them) and ``position`` maps each live id to its row. A delta appends
    into ``matrix[n:]`` and hands the next snapshot the same buffer, so a query
    still holding this one -- which reads only ``[:n]`` -- never sees a row it
    did not load, and no update copies the rows it keeps.
    """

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
        #: int8 copies only: each row's dequantization factor (row = q * scale).
        self.scales = scales
        #: Each row's source as a small integer, and the name -> code table, so
        #: a scoped query masks rows rather than filtering a top-k afterwards.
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
    """A per-process exact cosine top-k over one LanceDB table, or nothing.

    ``search`` returns ``None`` whenever it cannot answer -- disabled, over the
    cap, not loaded yet in a non-blocking caller -- and the store falls back to
    its own scan. It never answers from a table it has not read.
    """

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
        #: ``int8`` holds a quarter of the bytes; its top candidates are
        #: re-scored on the table's own float32 vectors (``rescore`` x k).
        self.dtype = dtype if dtype in {"float32", "int8"} else "float32"
        self.rescore = max(1, int(rescore))
        self._snapshot: _Snapshot | None = None
        self._lock = threading.Lock()
        self._loading: int | None = None
        #: The version known to exceed the cap, so it is not re-read per query.
        self._oversized: int | None = None
        #: Monotonic start of the last load, for the reload throttle.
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
                    self._snapshot = None  # an older, smaller copy is not this table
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
                # The configured cap bounds raw vectors, not peak RSS. A full
                # read also holds Arrow batches, a combined column, the spare
                # matrix, native buffers and metadata. Leave those allocations
                # off a constrained API tier; its configured disk/ANN path can
                # answer without risking the entire process for this cache.
                available = _available_memory()
                # A full read transits float32 whatever is kept (the Arrow
                # column), so headroom is judged on float32 bytes.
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
                return held  # throttled; the refresher reloads once the window passes
            self._loading = version
            self._last_load = now
        if not self.background:
            self._load(table, version)
            with self._lock:
                return self._snapshot
        threading.Thread(
            target=self._load, args=(table, version), name="resident-vectors", daemon=True
        ).start()
        # Never the request's wait: with nothing held yet the store answers
        # from LanceDB, and otherwise from the held copy, until this lands.
        return held

    def warm(self, table_fn: Callable[[], Any]) -> None:
        """Load in the background now, and keep the copy current from then on.

        ``table_fn`` returns the table as it is now, or ``None`` while it does
        not exist; the refresher calls it off the request path. Started once
        per process, by a role that serves searches, at boot.
        """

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
        """The table version the held copy answers from, or None."""

        with self._lock:
            return None if self._snapshot is None else self._snapshot.version

    def catch_up(self, table: Any, version: int) -> bool:
        """Start loading now if the held copy is older than ``version``.

        The reload throttle exists for an indexing burst; a reader who has
        just been told a write is searchable is the one case worth one load
        out of turn. True when the held copy already covers ``version``.
        """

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
            return None  # older than a write the caller holds a token for
        rows = snapshot.matrix[: snapshot.n]
        query = np.asarray(query_vec, dtype=np.float32)
        if query.shape[0] != rows.shape[1]:
            return None  # a dimension change is mid-flight; the store's own scan knows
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
                return None  # a copy without sources cannot scope; the disk prefilter can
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
    """Cosine of every held row against a unit query (approximate for int8)."""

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
    """Which held rows the scope admits, from the per-row source codes."""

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
    """Exact cosines for an int8 copy's candidates, read from the table.

    ``None`` when the read fails: the approximate order then stands, which
    is still a ranked answer from vectors this process read.
    """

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
    """Unit float32 rows into int8 ``out`` with per-row ``scales``, blockwise."""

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
    """``held`` brought to ``version`` by its added and removed ids, or ``None``.

    Chunk ids are content-addressed, so an id in both versions is the same
    vector and the change is exactly the ids added and removed. The added rows
    are written into the spare capacity after ``held.n`` and the removed ones
    marked dead; nothing ``held`` keeps is copied. The first version compacted
    the whole matrix on every delta, and on the lab that copy alone -- 320 MB
    into freshly faulted pages, 83k of them -- was 2.6 to 10.6 s of a 5-6 s
    refresh, where appending a refresh's rows took 0.2 ms.

    ``None`` means "read it in full": the change is too large, the spare
    capacity is spent, dead rows have reached DEAD_MAX_SHARE (a full read
    compacts), the ids are not unique, a fetch did not return what the id
    column promised, or anything raised.
    """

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
            return None  # the spare capacity is spent: a full read sizes a new buffer
        dead = held.n - held.live + len(removed)
        if dead > DEAD_MAX_SHARE * max(1, held.n + len(added)):
            return None
        new_ids: list[str] = []
        new_payloads: list[str] = []
        at = held.n
        columns = COLUMNS if held.codes is not None else COLUMNS[:3]
        # A writer the readers have not seen yet: the next snapshot's table.
        names = dict(held.names)
        for start in range(0, len(added), DELTA_FETCH_BATCH):
            batch = added[start : start + DELTA_FETCH_BATCH]
            quoted = ", ".join("'" + chunk_id.replace("'", "''") + "'" for chunk_id in batch)
            arrow = (
                table.search().where(f"chunk_id IN ({quoted})").select(columns).limit(None)
            ).to_arrow()
            rows = _unit_rows(arrow.column("vector").combine_chunks(), arrow.num_rows)
            # Beyond `held.n`: no reader of `held` looks here.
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
            return None  # the table moved under the fetch; a full read settles it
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
    """Lower this thread's scheduling priority, where the platform allows it."""

    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), LOAD_NICENESS)
    except (AttributeError, OSError):  # not Linux, or not permitted: no matter
        pass


def _unit_rows(flat: Any, rows: int, *, capacity: int | None = None) -> np.ndarray:
    """The vectors as one writable float32 matrix of unit rows.

    With ``capacity``, a buffer of that many rows whose first ``rows`` are the
    vectors (the rest uninitialised spare, see `_Snapshot`). A zero-copy view
    of Arrow's buffer is copied once into memory this process owns, then
    normalised in place: ``np.array(flat.values)`` walked the values one by one
    (4.3 s for 52k x 1536 on one core) and ``np.linalg.norm`` plus a divide
    added 7.3 s. A zero row stays zero.
    """

    width = flat.type.list_size
    values = flat.values.to_numpy(zero_copy_only=False)
    buffer = np.empty((max(rows, capacity or rows), width), dtype=np.float32)
    matrix = buffer[:rows]
    matrix[...] = values.reshape(rows, width)
    norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))
    norms[norms == 0.0] = 1.0
    matrix *= (1.0 / norms)[:, None]
    return buffer if capacity else matrix
