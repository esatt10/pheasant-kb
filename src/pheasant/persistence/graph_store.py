from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.persistence.graph_rows import GraphRowStore

logger = logging.getLogger(__name__)

SNAPSHOT_PATTERN = re.compile(r"^graph\.(?P<ts>.+)\.json\.zst$")


def _ts_for_filename(utc_ts: str) -> str:
    return utc_ts.replace(":", "-")


def _tmp_for(path: Path) -> Path:
    return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def generation_id(compressed: bytes) -> str:
    return hashlib.sha256(compressed).hexdigest()[:16]


GRAPH_FORMATS = ("rows",)


class GraphStore:
    def __init__(
        self,
        root: str | Path,
        state: Any = None,
        graph_format: str = "rows",
    ):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        if graph_format not in GRAPH_FORMATS:
            raise ValueError(
                f"storage.graph_format {graph_format!r} is not supported: the graph is "
                "stored as rows (`rows`). The whole-file node_link_json backend was "
                "removed in 2.0; delete the setting."
            )
        self.graph_format = graph_format
        self.state = state
        self.rows = GraphRowStore(state) if state is not None else None
        self.on_publish: Any = None
        self._write_lock = threading.Lock()

    def kb_dir(self, kb_id: str) -> Path:
        path = self.root / kb_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def graph_path(self, kb_id: str) -> Path:
        return self.kb_dir(kb_id) / "graph.latest.json.zst"

    def legacy_graph_path(self, kb_id: str) -> Path:
        return self.kb_dir(kb_id) / "graph.latest.json"

    def _require_rows(self) -> GraphRowStore:
        if self.rows is None:
            raise ValueError("the published graph lives in the state database; pass state=")
        return self.rows

    def save(
        self,
        kb_id: str,
        graph: SimpleMultiDiGraph,
        source: str | None = None,
        *,
        limit: int | None = None,
        only: set[Any] | None = None,
    ) -> None:
        self._require_rows()
        self._save_rows(kb_id, graph, source, limit, only)

    def _save_rows(
        self,
        kb_id: str,
        graph: SimpleMultiDiGraph,
        source: str | None = None,
        limit: int | None = None,
        only: set[Any] | None = None,
    ) -> None:
        delta = graph.graph_delta(source, limit, only)
        self.rows.apply_delta(
            kb_id,
            node_upserts=delta["node_upserts"],
            node_removals=delta["node_removals"],
            edge_upserts=delta["edge_upserts"],
            edge_removals=delta["edge_removals"],
        )
        graph.clear_graph_delta(delta)
        if limit is not None or only is not None:
            return
        metadata = self.rows.publish(kb_id)
        self._announce(kb_id, metadata)

    def publication_stamp(self, kb_id: str) -> Any:
        record = self._require_rows().published_generation(kb_id)
        return record["generation_id"] if record else None

    def serving_graph(self, kb_id: str) -> Any:
        self._require_rows()
        from pheasant.graph.sql import SqlGraph

        return SqlGraph(self.state, kb_id)

    def import_persisted_file(self, kb_id: str) -> dict[str, int] | None:
        if self.rows is None:
            return None
        if self.rows.counts(kb_id)[0]:
            return None
        path, legacy = self.graph_path(kb_id), self.legacy_graph_path(kb_id)
        if not path.exists() and not legacy.exists():
            return None
        graph = self._load_file(kb_id)
        if not len(graph):
            return None
        graph.mark_all_pending()
        delta = graph.graph_delta()
        written = self.rows.apply_delta(
            kb_id,
            node_upserts=delta["node_upserts"],
            edge_upserts=delta["edge_upserts"],
        )
        self.rows.publish(kb_id)
        for original in (path, legacy):
            if original.exists():
                try:
                    original.rename(original.with_suffix(original.suffix + ".migrated"))
                except OSError:  # pragma: no cover - best effort, never fails a boot
                    logger.warning("Could not park the migrated graph file %s", original)
        logger.info(
            "Imported the persisted graph into %s: %d nodes, %d edges",
            "graph_nodes/graph_edges",
            written["nodes"],
            written["edges"],
        )
        return written

    def _announce(self, kb_id: str, metadata: dict[str, object]) -> None:
        hook = self.on_publish
        if hook is None:
            return
        try:
            hook(kb_id, dict(metadata))
        except Exception:  # noqa: BLE001 - a notification is not a commit
            logger.warning("Could not announce a graph generation", exc_info=True)

    def published_generation(self, kb_id: str) -> dict[str, object] | None:
        return self._require_rows().published_generation(kb_id)

    def counts(self, kb_id: str) -> tuple[int, int]:
        return self._require_rows().counts(kb_id)

    @staticmethod
    def _sweep_stale_tmp(directory: Path, max_age_s: float = 3600.0) -> None:
        cutoff = time.time() - max_age_s
        for stale in directory.glob("*.tmp"):
            try:
                if stale.stat().st_mtime < cutoff:
                    stale.unlink()
            except OSError:  # pragma: no cover - racing another writer is fine
                pass

    def load(self, kb_id: str) -> SimpleMultiDiGraph:
        rows = self._require_rows()
        return SimpleMultiDiGraph.from_stored(rows.iter_nodes(kb_id), rows.iter_edges(kb_id))

    def _load_file(self, kb_id: str) -> SimpleMultiDiGraph:
        import zstandard as zstd

        path = self.graph_path(kb_id)
        if path.exists():
            raw = zstd.ZstdDecompressor().decompress(path.read_bytes())
            return SimpleMultiDiGraph.from_node_link(json.loads(raw))
        legacy = self.legacy_graph_path(kb_id)
        if legacy.exists():
            return SimpleMultiDiGraph.from_node_link(json.loads(legacy.read_bytes()))
        return SimpleMultiDiGraph()

    def snapshot_path(self, kb_id: str, utc_ts: str) -> Path:
        return self.kb_dir(kb_id) / f"graph.{_ts_for_filename(utc_ts)}.json.zst"

    def write_snapshot(self, kb_id: str, graph: SimpleMultiDiGraph, utc_ts: str) -> Path:
        return self.write_snapshot_payload(kb_id, graph.to_node_link(), utc_ts)

    def write_snapshot_payload(self, kb_id: str, node_link: dict, utc_ts: str) -> Path:
        import zstandard as zstd

        path = self.snapshot_path(kb_id, utc_ts)
        tmp = _tmp_for(path)
        payload = json.dumps(node_link, sort_keys=True, separators=(",", ":")).encode("utf-8")
        compressed = zstd.ZstdCompressor(level=3).compress(payload)
        try:
            with self._write_lock:
                with tmp.open("wb") as fh:
                    fh.write(compressed)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        self._fsync_dir(path.parent)
        return path

    def snapshot_current(
        self, kb_id: str, utc_ts: str, resident: SimpleMultiDiGraph | None = None
    ) -> Path:
        self._require_rows()
        node_link = resident.settled_node_link() if resident is not None else None
        if node_link is None:
            from pheasant.graph.sql import SqlGraph

            node_link = SqlGraph(self.state, kb_id).to_node_link()
        return self.write_snapshot_payload(kb_id, node_link, utc_ts)

    def read_snapshot(self, path: str | Path) -> SimpleMultiDiGraph:
        import zstandard as zstd

        with Path(path).open("rb") as raw, zstd.ZstdDecompressor().stream_reader(raw) as reader:
            return SimpleMultiDiGraph.from_node_link(json.load(reader))

    def list_snapshots(self, kb_id: str) -> list[Path]:
        kb_dir = self.root / kb_id
        if not kb_dir.exists():
            return []
        live = self.graph_path(kb_id).name
        snapshots = [
            p for p in kb_dir.iterdir() if p.name != live and SNAPSHOT_PATTERN.match(p.name)
        ]
        snapshots.sort(key=lambda p: (p.name, p.stat().st_mtime))
        return snapshots

    def enforce_retention(self, kb_id: str, max_bytes: int) -> list[Path]:
        if max_bytes <= 0:
            return []
        snapshots = self.list_snapshots(kb_id)
        total = sum(p.stat().st_size for p in snapshots)
        evicted: list[Path] = []
        for path in snapshots[:-1]:
            if total <= max_bytes:
                break
            size = path.stat().st_size
            path.unlink()
            total -= size
            evicted.append(path)
        if evicted:
            self._fsync_dir(self.root / kb_id)
        return evicted

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:  # pragma: no cover - platform-dependent best effort
            pass
