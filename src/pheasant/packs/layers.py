from __future__ import annotations

import json
import threading
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pheasant.packs.container import CHUNKS, DOCUMENTS
from pheasant.packs.faults import Refused, Unverified

DOCUMENT_COLUMNS = {
    "n": "BIGINT",
    "source": "VARCHAR",
    "path": "VARCHAR",
    "type": "VARCHAR",
    "mime_type": "VARCHAR",
    "size_bytes": "BIGINT",
    "sha256": "VARCHAR",
    "mtime": "VARCHAR",
    "git_branch": "VARCHAR",
    "git_commit": "VARCHAR",
    "address": "VARCHAR",
    "masked": "BOOLEAN",
    "acl": "VARCHAR",
    "attributes": "VARCHAR",
}
CHUNK_COLUMNS = {
    "n": "BIGINT",
    "i": "BIGINT",
    "text": "VARCHAR",
    "heading_path": "VARCHAR",
    "start_line": "BIGINT",
    "end_line": "BIGINT",
    "page_start": "BIGINT",
    "page_end": "BIGINT",
}
WINDOW = 64
WINDOWS_HELD = 16
MAX_DOCUMENTS = 2_000_000
HASH_BYTES = 32


def _duckdb() -> Any:
    try:
        import duckdb
    except ModuleNotFoundError as exc:  # pragma: no cover - dep-gated
        raise Refused("packs need DuckDB: pip install 'pheasant-kb[analytics]'") from exc
    connection = duckdb.connect(":memory:")
    connection.execute("SET threads=2")
    return connection


def _literal(path: Path) -> str:
    return "'" + path.as_posix().replace("'", "''") + "'"


class LayerWriter:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._documents = (folder / "documents.jsonl").open("w", encoding="utf-8", newline="\n")
        self._chunks = (folder / "chunks.jsonl").open("w", encoding="utf-8", newline="\n")
        self.documents = 0
        self.chunks = 0
        self.characters = 0

    def add(self, document: dict[str, Any], chunks: list[dict[str, Any]]) -> None:
        number = self.documents
        self._documents.write(json.dumps({"n": number, **document}, ensure_ascii=False) + "\n")
        for chunk in chunks:
            self._chunks.write(json.dumps({"n": number, **chunk}, ensure_ascii=False) + "\n")
            self.characters += len(chunk["text"])
        self.documents += 1
        self.chunks += len(chunks)

    def close(self) -> list[Path]:
        self._documents.close()
        self._chunks.close()
        connection = _duckdb()
        try:
            made = []
            for name, columns, order in (
                (DOCUMENTS, DOCUMENT_COLUMNS, "n"),
                (CHUNKS, CHUNK_COLUMNS, "n, i"),
            ):
                rows = self.folder / name.replace(".parquet", ".jsonl")
                shape = ", ".join(f"'{key}': '{kind}'" for key, kind in columns.items())
                source = (
                    f"read_json({_literal(rows)}, format='newline_delimited', "
                    f"columns={{{shape}}}, maximum_object_size=1073741824)"
                )
                connection.execute(
                    f"COPY (SELECT * FROM {source} ORDER BY {order}) TO "
                    f"{_literal(self.folder / name)} "
                    "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 20480)"
                )
                rows.unlink()
                made.append(self.folder / name)
            return made
        finally:
            connection.close()


class VectorWriter:
    def __init__(self, folder: Path, number: int = 0) -> None:
        self.vectors = folder / f"vectors-{number}.f32"
        self.hashes = folder / f"vectors-{number}.sha"
        self._vectors = self.vectors.open("wb")
        self._hashes = self.hashes.open("wb")
        self._seen: set[bytes] = set()
        self.width: int | None = None

    def add(self, text_hash: str, vector: list[float]) -> None:
        key = bytes.fromhex(text_hash)
        if key in self._seen or not vector:
            return
        if self.width is None:
            self.width = len(vector)
        if len(vector) != self.width:
            return
        self._seen.add(key)
        self._hashes.write(key)
        self._vectors.write(_packed(vector))

    @property
    def count(self) -> int:
        return len(self._seen)

    def close(self) -> list[Path]:
        self._vectors.close()
        self._hashes.close()
        return [self.vectors, self.hashes]


def _packed(vector: list[float]) -> bytes:
    import numpy as np

    return np.asarray(vector, dtype="<f4").tobytes()


class VectorReader:
    def __init__(self, folder: Path, space: dict[str, Any]) -> None:
        import numpy as np

        self.width = int(space.get("dimensions") or 0)
        number = int(space.get("layer") or 0)
        hashes = (folder / f"vectors-{number}.sha").read_bytes()
        data = folder / f"vectors-{number}.f32"
        count = len(hashes) // HASH_BYTES
        if not 0 < self.width <= 65_536 or data.stat().st_size != count * self.width * 4:
            raise Unverified(data.name, "its size does not match its passages")
        self._row = {
            hashes[at * HASH_BYTES : (at + 1) * HASH_BYTES].hex(): at for at in range(count)
        }
        self._vectors = (
            np.memmap(data, dtype="<f4", mode="r", shape=(count, self.width)) if count else None
        )

    def __len__(self) -> int:
        return len(self._row)

    def __contains__(self, text_hash: str) -> bool:
        return text_hash in self._row

    def matrix(self) -> tuple[list[str], Any]:
        import numpy as np

        order = sorted(self._row, key=lambda found: self._row[found])
        if self._vectors is None:
            return [], np.zeros((0, self.width), dtype="<f4")
        return order, np.array(self._vectors)

    def get(self, text_hash: str) -> list[float] | None:
        import numpy as np

        at = self._row.get(text_hash)
        if at is None or self._vectors is None:
            return None
        vector = self._vectors[at]
        return [float(v) for v in vector] if bool(np.isfinite(vector).all()) else None


class LayerReader:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._connection = _duckdb()
        self._connection.execute("SET memory_limit='1GB'")
        self._lock = threading.RLock()
        self._check(DOCUMENTS, DOCUMENT_COLUMNS)
        self._check(CHUNKS, CHUNK_COLUMNS)
        self._held: OrderedDict[int, dict[int, list[dict[str, Any]]]] = OrderedDict()

    def _table(self, name: str) -> str:
        return f"read_parquet({_literal(self.folder / name)})"

    def _check(self, name: str, columns: dict[str, str]) -> None:
        try:
            found = {
                str(row[0]): str(row[1])
                for row in self._connection.execute(
                    f"DESCRIBE SELECT * FROM {self._table(name)}"
                ).fetchall()
            }
        except Exception as exc:  # noqa: BLE001 - whatever the parser says, it is not a pack
            raise Refused(f"{name} cannot be read") from exc
        if found != columns:
            raise Refused(f"{name} does not have the columns a pack holds")

    def _rows(self, sql: str, params: list[Any]) -> list[dict[str, Any]]:
        with self._lock:
            cursor = self._connection.execute(sql, params)
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def documents(self, source: str) -> list[dict[str, Any]]:
        return self._rows(
            f"SELECT * FROM {self._table(DOCUMENTS)} WHERE source=? ORDER BY n", [source]
        )

    def counts(self) -> dict[str, int]:
        return {
            str(row["source"]): int(row["found"])
            for row in self._rows(
                f"SELECT source, count(*) AS found FROM {self._table(DOCUMENTS)} GROUP BY source",
                [],
            )
        }

    def chunks(self, number: int) -> list[dict[str, Any]]:
        window = number // WINDOW
        held = self._held.get(window)
        if held is None:
            held = {}
            for row in self._rows(
                f"SELECT * FROM {self._table(CHUNKS)} WHERE n >= ? AND n < ? ORDER BY n, i",
                [window * WINDOW, (window + 1) * WINDOW],
            ):
                held.setdefault(int(row["n"]), []).append(row)
            self._held[window] = held
            while len(self._held) > WINDOWS_HELD:
                self._held.popitem(last=False)
        else:
            self._held.move_to_end(window)
        return held.get(number, [])

    def every(self) -> Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]:
        last = self._rows(f"SELECT max(n) AS last FROM {self._table(DOCUMENTS)}", [])[0]["last"]
        for start in range(0, -1 if last is None else int(last) + 1, WINDOW):
            for document in self._rows(
                f"SELECT * FROM {self._table(DOCUMENTS)} WHERE n >= ? AND n < ? ORDER BY n",
                [start, start + WINDOW],
            ):
                yield document, self.chunks(int(document["n"]))

    def sample_texts(self, count: int) -> Iterator[str]:
        for row in self._rows(
            f"SELECT text FROM {self._table(CHUNKS)} USING SAMPLE reservoir({int(count)} ROWS) "
            "REPEATABLE (7)",
            [],
        ):
            yield str(row["text"])

    def close(self) -> None:
        self._connection.close()


def rename_sources(path: Path, named: dict[str, str]) -> None:
    connection = _duckdb()
    made = path.with_suffix(".renamed")
    try:
        connection.execute("CREATE TABLE names(held VARCHAR, given VARCHAR)")
        connection.executemany("INSERT INTO names VALUES (?, ?)", list(named.items()))
        connection.execute(
            "COPY (SELECT d.* REPLACE (names.given AS source) FROM "
            f"read_parquet({_literal(path)}) d "
            f"JOIN names ON names.held = d.source ORDER BY d.n) TO {_literal(made)} "
            "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 20480)"
        )
    finally:
        connection.close()
    made.replace(path)
