from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

COPY_ROWS = 5_000
TEXT = {".py", ".md", ".txt", ".rst", ".json", ".toml", ".yaml"}
COUNTS = {
    "documents": "artifacts",
    "passages": "chunks",
    "searchable": "chunks_fts",
    "nodes": "graph_nodes",
    "links": "graph_edges",
    "terms": "artifact_terms",
    "symbols": "symbols",
}


def corpus(target: Path, megabytes: float) -> dict[str, Any]:
    share, written, files = int(megabytes * 1024**2 / 2), 0, 0
    roots = [Path(sysconfig.get_path("stdlib")), Path(sysconfig.get_path("purelib"))]
    seen: set[Path] = set()
    for index, root in enumerate(roots):
        wanted = share * (index + 1)
        for path in sorted(root.rglob("*")):
            if written >= wanted:
                break
            if path in seen or path.suffix not in TEXT or not path.is_file():
                continue
            seen.add(path)
            size = path.stat().st_size
            if not 200 <= size <= 400_000:
                continue
            place = target / root.name / path.relative_to(root)
            place.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, place)
            written, files = written + size, files + 1
    return {"megabytes": round(written / 1024**2, 1), "files": files}


def _escaped(value: Any) -> str:
    if value is None:
        return "\\N"
    text = str(value)
    if "\\" in text:
        text = text.replace("\\", "\\\\")
    return text.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def _stream(rows: list[Any], fixed: tuple[Any, ...]) -> Iterator[bytes]:
    held: list[str] = []
    size = 0
    for row in rows:
        line = "\t".join(_escaped(value) for value in (*row, *fixed)) + "\n"
        held.append(line)
        size += len(line)
        if size > 256 * 1024:
            yield "".join(held).encode()
            held, size = [], 0
    if held:
        yield "".join(held).encode()


class Writes:
    def __init__(self, arm: str) -> None:
        from pheasant.persistence import batches

        self.arm, self.seconds, self.rows = arm, 0.0, 0
        self.by_table: dict[str, float] = {}
        self.arrays = batches.bulk
        batches.bulk = self

    def __call__(self, conn: Any, table: str, columns: Any, rows: Any, **options: Any) -> int:
        held = rows if isinstance(rows, list) else list(rows)
        started = time.perf_counter()
        try:
            if self.arm == "copy" and held and not options.get("conflict"):
                return self.copy(conn, table, columns, held, **options)
            return self.arrays(conn, table, columns, held, **options)
        finally:
            spent = time.perf_counter() - started
            self.seconds += spent
            self.rows += len(held)
            self.by_table[table] = self.by_table.get(table, 0.0) + spent

    def copy(self, conn: Any, table: str, columns: Any, rows: list[Any], **options: Any) -> int:
        constants = options.get("constants") or {}
        fixed = tuple(
            conn.execute(f"SELECT {expression}", values).fetchone()[0]
            for expression, values in constants.values()
        )
        conn.execute("SELECT 1")
        raw = conn._backend._conn()._raw
        names = ",".join((*columns, *constants))
        for start in range(0, len(rows), COPY_ROWS):
            raw.execute_unnamed(
                f"COPY {table}({names}) FROM STDIN",
                stream=_stream(rows[start : start + COPY_ROWS], fixed),
            )
            if options.get("on_batch"):
                options["on_batch"]()
        conn._backend._local.dirty = True
        return len(rows)


def database(dsn: str, name: str, *, make: bool) -> str:
    from pheasant.persistence import pg_driver

    with pg_driver.connect(dsn, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        if make:
            admin.execute(f'CREATE DATABASE "{name}"')
    return urlunsplit(urlsplit(dsn)._replace(path=f"/{name}"))


def _peak() -> int | None:
    try:
        import resource
    except ImportError:
        return None
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


def _config(root: Path, workspace: Path, sources: dict[str, Path]) -> Any:
    from pheasant.config.schema import PheasantConfig

    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "load",
                "defaults": "standalone",
                "state_path": str(root / "state"),
                "exports_path": str(root / "exports"),
                "workspace_root": str(workspace),
            },
            "storage": {
                "dsn_env": "PHEASANT_BENCHMARK_DSN",
                "graph_snapshots": False,
                "keep_tsvector_index": False,
            },
            "sources": [
                {
                    "name": name,
                    "type": "document_folder",
                    "path": str(path),
                    "include": ["**/*"],
                }
                for name, path in sources.items()
            ],
            "sync": {"source_processing": {"chunk_strategy": "auto"}},
        }
    )


QUERIES = (
    "open a file for reading",
    "parse command line arguments",
    "thread pool executor shutdown",
    "socket timeout error",
    "decode json string",
    "regular expression match groups",
    "date and time formatting",
    "compress data with zlib",
)


def ask(root: Path, seconds: float) -> int:
    from pheasant.persistence.state_store import StateStore
    from pheasant.search.text_store import SearchStore

    state = StateStore.from_config(_config(root, root, {}))
    store, spent = SearchStore(state), []
    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        query = QUERIES[len(spent) % len(QUERIES)]
        started = time.perf_counter()
        store.search(query, max_results=10)
        spent.append(time.perf_counter() - started)
        time.sleep(0.05)
    spent.sort()
    print(
        json.dumps(
            {
                "searches": len(spent),
                "p50_ms": round(1000 * spent[len(spent) // 2], 1),
                "p95_ms": round(1000 * spent[int(len(spent) * 0.95)], 1),
            }
        )
    )
    return 0


def _asking(root: Path, seconds: float) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, __file__, "--ask", str(root), "--seconds", str(seconds)],
        stdout=subprocess.PIPE,
        text=True,
    )


def _said(asking: subprocess.Popen[str]) -> dict[str, Any]:
    output, _ = asking.communicate()
    return json.loads(output.strip().splitlines()[-1])


def beside(dsn: str, files: Path, seconds: float, name: str) -> dict[str, Any]:
    from pheasant.sync.engine import SyncEngine

    os.environ["PHEASANT_BENCHMARK_DSN"] = database(dsn, name, make=True)
    folders = sorted(path for path in files.iterdir() if path.is_dir())
    halves = {f"half_{index}": path for index, path in enumerate(folders)}
    small: dict[str, Path] = {}
    pool = [path for path in sorted(folders[0].rglob("*")) if path.is_file()][:300]
    for index in range(10):
        folder = files.parent / "small" / str(index)
        for path in pool[index * 30 : index * 30 + 30]:
            place = folder / path.relative_to(folders[0])
            place.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, place)
        small[f"small_{index}"] = folder
    with tempfile.TemporaryDirectory(prefix="first-load-") as folder:
        root = Path(folder)
        engine = SyncEngine(
            _config(root, files.parent, {**halves, **small}), defer_persisted_graph_load=True
        )
        first, second = list(halves)[:2]
        engine.sync_source(first, "full")
        _said(_asking(root, 5))
        idle = _said(_asking(root, seconds))
        asking = _asking(root, seconds)
        started = time.perf_counter()
        engine.sync_source(second, "full")
        loading = time.perf_counter() - started
        busy = _said(asking)
        for source in small:
            engine.sync_source(source, "incremental")
        started = time.perf_counter()
        for source in small:
            engine.sync_source(source, "incremental")
        unchanged = time.perf_counter() - started
        engine.state.close()
    database(dsn, name, make=False)
    return {
        "search_idle": idle,
        "search_during_load": busy,
        "load_seconds": round(loading, 1),
        "search_covered_seconds": seconds,
        "ten_unchanged_sources_seconds": round(unchanged, 1),
    }


def load(dsn: str, files: Path, arm: str, name: str) -> dict[str, Any]:
    from pheasant.persistence import pg_driver
    from pheasant.sync.engine import SyncEngine

    os.environ["PHEASANT_BENCHMARK_DSN"] = database(dsn, name, make=True)
    watching = threading.Event()
    marks: dict[str, float] = {}
    with tempfile.TemporaryDirectory(prefix="first-load-") as folder:
        root = Path(folder)
        config = _config(root, files, {"files": files})
        engine = SyncEngine(config, defer_persisted_graph_load=True)
        writes = Writes(arm)
        started = time.perf_counter()

        def watch() -> None:
            with pg_driver.connect(os.environ["PHEASANT_BENCHMARK_DSN"], autocommit=True) as reader:
                while not watching.wait(0.25):
                    count = int(reader.execute("SELECT COUNT(*) FROM chunks_fts").rows[0][0])
                    now = round(time.perf_counter() - started, 1)
                    if count:
                        marks.setdefault("first_passages_seconds", now)
                    if count >= 10_000:
                        marks.setdefault("ten_thousand_passages_seconds", now)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            result = engine.sync_source("files", "full")
        finally:
            seconds = time.perf_counter() - started
            watching.set()
            watcher.join()
        counts = {
            label: int(engine.state.rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"])
            for label, table in COUNTS.items()
        }
        engine.state.close()
    from pheasant.persistence import batches

    batches.bulk = writes.arrays
    database(dsn, name, make=False)
    return {
        "arm": arm,
        "status": str(getattr(result, "status", result)),
        "seconds": round(seconds, 1),
        "passages_per_second": round(counts["passages"] / seconds, 1),
        "write_seconds": round(writes.seconds, 1),
        "write_share": round(writes.seconds / seconds, 3),
        "write_seconds_by_table": {k: round(v, 1) for k, v in writes.by_table.items()},
        "peak_mb": _peak(),
        **marks,
        "counts": counts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Time a first load, arrays against COPY.")
    parser.add_argument("--dsn", default=os.environ.get("PHEASANT_TEST_POSTGRES_DSN"))
    parser.add_argument("--megabytes", type=float, default=60)
    parser.add_argument("--arms", nargs="+", default=["arrays", "copy"])
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--beside", action="store_true", help="Time searches during a load.")
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--ask", type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.ask:
        return ask(options.ask, options.seconds)
    if not options.dsn:
        parser.error("--dsn or PHEASANT_TEST_POSTGRES_DSN is needed")
    with tempfile.TemporaryDirectory(prefix="first-load-corpus-") as folder:
        files = Path(folder) / "files"
        print(json.dumps({"corpus": corpus(files, options.megabytes)}), flush=True)
        if options.beside:
            for run in range(options.runs):
                name = f"first_load_{os.getpid()}_{run}_beside"
                print(json.dumps(beside(options.dsn, files, options.seconds, name)), flush=True)
            return 0
        for run in range(options.runs):
            order = options.arms if run % 2 == 0 else options.arms[::-1]
            for arm in order:
                name = f"first_load_{os.getpid()}_{run}_{arm}"
                print(json.dumps(load(options.dsn, files, arm, name)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
