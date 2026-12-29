from __future__ import annotations

import csv
import io
import json
import logging
import os
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pheasant.persistence.schema import columns_of, primary_key_of

logger = logging.getLogger(__name__)

BATCH = 1_000

_DUCKDB_TYPES = {"TEXT": "VARCHAR", "INTEGER": "BIGINT", "REAL": "DOUBLE"}

EXPORT_SUBDIR = "parquet"

MANIFEST_NAME = "export.json"

EXPORT_FORMAT_VERSION = 1

_ROW_GROUP_SIZE = 5_000

_MEMORY_LIMIT = "512MB"

_TEMP_DIRNAME = ".pheasant-export-tmp"

SQL_TABLES: dict[str, str] = {
    "sources": "One row per configured source: type, path, enabled, last sync status.",
    "artifacts": "One row per indexed file: path, sha256, size, mime type, git branch/commit.",
    "chunks": "The indexed text itself, with heading path and line span. The big one.",
    "symbols": "Code symbols: language, kind, qualified name, signature, line span.",
    "memory_records": "Agent-memory records: scope, subject, validity window, supersedes.",
    "memory_compactions": "Compaction audit trail: each near-duplicate cluster's medoid promotion.",
    "sync_events": "Sync run history: what ran, when, and how it ended.",
    "saved_artifacts": (
        "Kept artifacts: who, when, which conversation and channel, archived or not; "
        "payload_json holds the files, citations and trace (confidence, steps)."
    ),
    "artifact_terms": "Legacy enrichment terms. Large, and mostly historical concept rows.",
}

GRAPH_TABLES: dict[str, str] = {
    "graph_nodes": "One row per graph node: id, type, label, owning source, timestamps.",
    "graph_edges": "One row per graph edge: endpoints, relation type, confidence.",
}

EXPORTABLE: dict[str, str] = {**SQL_TABLES, **GRAPH_TABLES}

DEFAULT_TABLES: tuple[str, ...] = (
    "sources",
    "artifacts",
    "chunks",
    "symbols",
    "memory_records",
    "memory_compactions",
    "sync_events",
    "saved_artifacts",
    "graph_nodes",
    "graph_edges",
)

_GRAPH_NODE_COLUMNS: list[tuple[str, str]] = [
    ("node_id", "TEXT"),
    ("type", "TEXT"),
    ("label", "TEXT"),
    ("source_id", "TEXT"),
    ("artifact_id", "TEXT"),
    ("created_at", "TEXT"),
    ("updated_at", "TEXT"),
    ("attributes", "TEXT"),
]

_GRAPH_EDGE_COLUMNS: list[tuple[str, str]] = [
    ("from_node", "TEXT"),
    ("to_node", "TEXT"),
    ("type", "TEXT"),
    ("confidence", "REAL"),
    ("created_at", "TEXT"),
    ("attributes", "TEXT"),
]

_PROMOTED_NODE_KEYS = frozenset(
    {"id", "type", "label", "source_id", "artifact_id", "created_at", "updated_at"}
)
_PROMOTED_EDGE_KEYS = frozenset({"type", "confidence", "created_at"})


class AnalyticsUnavailable(RuntimeError): ...


class StateUnavailable(RuntimeError): ...


class QueryError(RuntimeError): ...


def duckdb_module() -> Any:
    try:
        import duckdb
    except ModuleNotFoundError as exc:  # pragma: no cover - dep-gated
        raise AnalyticsUnavailable(
            "Parquet export needs DuckDB. Install pheasant with the analytics "
            "extra: pip install 'pheasant-kb[analytics]'"
        ) from exc
    return duckdb


def open_state(config: Any) -> Any:
    from pheasant.persistence.secrets import DsnUnavailable
    from pheasant.persistence.state_store import StateStore

    try:
        state = StateStore.from_config(config)
    except DsnUnavailable as exc:
        raise StateUnavailable(str(exc)) from exc
    try:
        state.backend.rows("SELECT 1 AS ok")
    except Exception as exc:
        state.close()
        raise StateUnavailable(f"could not read the state database: {exc}") from exc
    if not state.backend.table_columns("sources"):
        state.close()
        raise StateUnavailable(
            "the state database has no pheasant tables yet. Run `pheasant sync` first."
        )
    return state


@dataclass(frozen=True)
class TableExport:
    table: str
    path: Path
    rows: int
    bytes_: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "file": self.path.name,
            "rows": self.rows,
            "bytes": self.bytes_,
        }


def resolve_tables(requested: list[str] | tuple[str, ...] | None) -> list[str]:
    if not requested:
        return list(DEFAULT_TABLES)
    unknown = [name for name in requested if name not in EXPORTABLE]
    if unknown:
        raise ValueError(
            f"Unknown table(s): {', '.join(sorted(unknown))}. "
            f"Exportable: {', '.join(sorted(EXPORTABLE))}"
        )
    return [name for name in EXPORTABLE if name in set(requested)]


FOREIGN_KEYS: dict[tuple[str, str], str] = {
    ("artifacts", "source_id"): "sources.id",
    ("chunks", "artifact_id"): "artifacts.id",
    ("chunks", "source_id"): "sources.id",
    ("symbols", "artifact_id"): "artifacts.id",
    ("symbols", "source_id"): "sources.id",
    ("memory_records", "artifact_id"): "artifacts.id",
    ("memory_records", "source_id"): "sources.id",
    ("memory_records", "supersedes"): "memory_records.record_id",
    ("memory_records", "subsumed_by"): "memory_records.record_id",
    ("memory_compactions", "member_id"): "memory_records.record_id",
    ("memory_compactions", "canonical_id"): "memory_records.record_id",
    ("artifact_terms", "artifact_id"): "artifacts.id",
    ("artifact_terms", "node_id"): "graph_nodes.node_id",
    ("sync_events", "source_id"): "sources.id",
    ("graph_nodes", "source_id"): "sources.id",
    ("graph_nodes", "artifact_id"): "artifacts.id",
    ("graph_edges", "from_node"): "graph_nodes.node_id",
    ("graph_edges", "to_node"): "graph_nodes.node_id",
}


def schema_of(table: str, state: Any = None) -> list[tuple[str, str]]:
    if table == "graph_nodes":
        columns = _GRAPH_NODE_COLUMNS
    elif table == "graph_edges":
        columns = _GRAPH_EDGE_COLUMNS
    elif state is not None:
        columns = export_columns(state, table)
    else:
        columns = columns_of(table)
    return [(name, _DUCKDB_TYPES[kind]) for name, kind in columns]


def export_schema(state: Any = None) -> dict[str, dict[str, Any]]:
    report: dict[str, dict[str, Any]] = {}
    for table, description in EXPORTABLE.items():
        columns = schema_of(table, state)
        report[table] = {
            "description": description,
            "file": f"{table}.parquet",
            "primary_key": primary_key_of(table) if table in SQL_TABLES else None,
            "columns": [
                {
                    "name": name,
                    "type": kind,
                    "references": FOREIGN_KEYS.get((table, name)),
                }
                for name, kind in columns
            ],
        }
    return report


def render_schema(report: dict[str, dict[str, Any]]) -> str:
    lines: list[str] = []
    for spec in report.values():
        key = f"  (primary key: {spec['primary_key']})" if spec["primary_key"] else ""
        lines.append(f"{spec['file']}{key}")
        lines.append(f"  {spec['description']}")
        width = max(len(column["name"]) for column in spec["columns"])
        for column in spec["columns"]:
            arrow = f"  -> {column['references']}" if column["references"] else ""
            lines.append(f"    {column['name'].ljust(width)}  {column['type']:<8}{arrow}")
        lines.append("")
    return "\n".join(lines).rstrip()


def export_dir_for(exports_path: str | Path, kb_id: str) -> Path:
    return Path(exports_path) / EXPORT_SUBDIR / kb_id


def _sql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _quote(identifier: str) -> str:
    if '"' in identifier:  # pragma: no cover - no such column exists
        raise ValueError(f"Refusing to quote identifier containing a double quote: {identifier!r}")
    return f'"{identifier}"'


def export_columns(state: Any, table: str) -> list[tuple[str, str]]:
    declared = columns_of(table)
    if not declared:  # pragma: no cover - EXPORTABLE only names core tables
        raise ValueError(f"{table} is not part of the shared schema")
    live = state.backend.table_columns(table)
    if not live:
        return declared
    known = {name for name, _ in declared}
    kept = [(name, kind) for name, kind in declared if name in live]
    kept.extend((name, "TEXT") for name in sorted(live - known))
    return kept


SHOWN_ONLY = {
    "saved_artifacts": (
        "NOT EXISTS (SELECT 1 FROM wiki_pages p LEFT JOIN wiki_work k ON k.kb_id=p.kb_id "
        "WHERE p.artifact_id=saved_artifacts.id AND (k.hidden_at IS NOT NULL "
        "OR p.state NOT IN ('published', 'held')))"
    )
}


def _stream_table(
    state: Any, table: str, columns: list[tuple[str, str]], batch: int
) -> Iterator[list[tuple]]:
    key = primary_key_of(table)
    if key is None:  # pragma: no cover - every exportable table has one
        raise ValueError(f"{table} has no single-column primary key to paginate on")
    projection = ", ".join(_quote(name) for name, _ in columns)
    quoted_key = _quote(key)
    after: Any = None
    shown = SHOWN_ONLY.get(table, "TRUE")
    while True:
        if after is None:
            page = state.rows(
                f"SELECT {projection} FROM {_quote(table)} WHERE {shown} "
                f"ORDER BY {quoted_key} LIMIT ?",
                (batch,),
            )
        else:
            page = state.rows(
                f"SELECT {projection} FROM {_quote(table)} WHERE {shown} AND {quoted_key} > ? "
                f"ORDER BY {quoted_key} LIMIT ?",
                (after, batch),
            )
        if not page:
            return
        yield [tuple(row[name] for name, _ in columns) for row in page]
        after = page[-1][key]
        if len(page) < batch:
            return


def _graph_node_pages(graph: Any, batch: int) -> Iterator[list[tuple]]:
    page: list[tuple] = []
    for node_id, attrs in graph.nodes(data=True):
        extra = {k: v for k, v in attrs.items() if k not in _PROMOTED_NODE_KEYS}
        page.append(
            (
                str(node_id),
                _text(attrs.get("type")),
                _text(attrs.get("label")),
                _text(attrs.get("source_id")),
                _text(attrs.get("artifact_id")),
                _text(attrs.get("created_at")),
                _text(attrs.get("updated_at")),
                json.dumps(extra, sort_keys=True, default=str),
            )
        )
        if len(page) >= batch:
            yield page
            page = []
    if page:
        yield page


def _graph_edge_pages(graph: Any, batch: int) -> Iterator[list[tuple]]:
    page: list[tuple] = []
    for (from_node, to_node), edge_map in graph.edges():
        for data in edge_map.values():
            extra = {k: v for k, v in data.items() if k not in _PROMOTED_EDGE_KEYS}
            confidence = data.get("confidence")
            page.append(
                (
                    str(from_node),
                    str(to_node),
                    _text(data.get("type")),
                    float(confidence) if isinstance(confidence, (int, float)) else None,
                    _text(data.get("created_at")),
                    json.dumps(extra, sort_keys=True, default=str),
                )
            )
        if len(page) >= batch:
            yield page
            page = []
    if page:
        yield page


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def export_parquet(
    state: Any,
    *,
    out_dir: str | Path,
    kb_id: str,
    graph: Any = None,
    tables: list[str] | tuple[str, ...] | None = None,
    compression: str = "zstd",
    batch: int = BATCH,
    backend: str = "postgres",
) -> dict[str, Any]:
    duckdb = duckdb_module()
    selected = resolve_tables(tables)
    if any(name in GRAPH_TABLES for name in selected) and graph is None:
        raise ValueError(
            "graph_nodes/graph_edges need a loaded graph; pass graph= or deselect them"
        )
    if compression.lower() not in {"zstd", "snappy", "gzip", "uncompressed"}:
        raise ValueError(f"Unsupported Parquet compression: {compression}")

    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)

    written: list[TableExport] = []
    connection = duckdb.connect(":memory:")
    spill = directory / _TEMP_DIRNAME
    try:
        spill.mkdir(exist_ok=True)
        connection.execute(f"SET memory_limit = {_sql_literal(_MEMORY_LIMIT)}")
        connection.execute(f"SET temp_directory = {_sql_literal(str(spill))}")
        for table in selected:
            written.append(
                _export_one(
                    connection,
                    state,
                    graph,
                    table,
                    directory,
                    compression=compression,
                    batch=batch,
                )
            )
    finally:
        connection.close()
        shutil.rmtree(spill, ignore_errors=True)

    manifest = {
        "format_version": EXPORT_FORMAT_VERSION,
        "kb_id": kb_id,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "pheasant_version": _version(),
        "state_backend": backend,
        "compression": compression,
        "exported": [item.table for item in written],
        "tables": _directory_manifest(directory, written),
    }
    manifest_path = directory / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    manifest["directory"] = str(directory)
    return manifest


def _directory_manifest(directory: Path, written: list[TableExport]) -> list[dict[str, Any]]:
    fresh = {item.table: item for item in written}
    entries: list[dict[str, Any]] = []
    for table, file in parquet_files(directory).items():
        item = fresh.get(table)
        rows = item.rows if item is not None else _parquet_rows(file)
        entries.append(
            {
                "table": table,
                "file": file.name,
                "rows": rows,
                "bytes": file.stat().st_size,
                "modified_at": datetime.fromtimestamp(file.stat().st_mtime, UTC).isoformat(
                    timespec="seconds"
                ),
                "refreshed": item is not None,
            }
        )
    return entries


def _parquet_rows(file: Path) -> int | None:
    try:
        duckdb = duckdb_module()
        connection = duckdb.connect(":memory:")
        try:
            found = connection.execute(
                f"SELECT num_rows FROM parquet_file_metadata({_sql_literal(str(file))})"
            ).fetchall()
        finally:
            connection.close()
        return int(sum(row[0] for row in found)) if found else None
    except Exception:  # pragma: no cover - a corrupt file should not fail the run
        logger.warning("Could not read Parquet metadata for %s", file, exc_info=True)
        return None


def _export_one(
    connection: Any,
    state: Any,
    graph: Any,
    table: str,
    directory: Path,
    *,
    compression: str,
    batch: int,
) -> TableExport:
    if table == "graph_nodes":
        columns = _GRAPH_NODE_COLUMNS
        pages: Iterator[list[tuple]] = _graph_node_pages(graph, batch)
    elif table == "graph_edges":
        columns = _GRAPH_EDGE_COLUMNS
        pages = _graph_edge_pages(graph, batch)
    else:
        columns = export_columns(state, table)
        pages = _stream_table(state, table, columns, batch)

    final = directory / f"{table}.parquet"
    tmp = final.with_suffix(".parquet.tmp")
    stage = directory / f".{table}.jsonl.tmp"
    names = [name for name, _ in columns]
    rows = 0
    try:
        with stage.open("w", encoding="utf-8") as handle:
            for page in pages:
                handle.write(
                    "".join(
                        json.dumps(
                            dict(zip(names, row, strict=True)),
                            ensure_ascii=False,
                            default=str,
                        )
                        + "\n"
                        for row in page
                    )
                )
                rows += len(page)
        connection.execute(
            f"COPY ({_source_select(stage, columns, rows)}) TO {_sql_literal(str(tmp))} "
            f"(FORMAT PARQUET, COMPRESSION {compression.upper()}, "
            f"ROW_GROUP_SIZE {_ROW_GROUP_SIZE})"
        )
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        stage.unlink(missing_ok=True)
    logger.info("Exported %s: %d row(s) -> %s", table, rows, final)
    return TableExport(table=table, path=final, rows=rows, bytes_=final.stat().st_size)


def _source_select(stage: Path, columns: list[tuple[str, str]], rows: int) -> str:
    if not rows:
        return (
            "SELECT "
            + ", ".join(
                f"CAST(NULL AS {_DUCKDB_TYPES[kind]}) AS {_quote(name)}" for name, kind in columns
            )
            + " WHERE false"
        )
    spec = ", ".join(
        f"{_sql_literal(name)}: {_sql_literal(_DUCKDB_TYPES[kind])}" for name, kind in columns
    )
    return (
        f"SELECT * FROM read_json({_sql_literal(str(stage))}, "
        f"columns = {{{spec}}}, format = 'newline_delimited')"
    )


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("pheasant-kb")
    except Exception:  # pragma: no cover - running from a checkout
        return "unknown"


def parquet_files(directory: str | Path) -> dict[str, Path]:
    path = Path(directory)
    if not path.is_dir():
        return {}
    return {file.stem: file for file in sorted(path.glob("*.parquet"))}


def _require_read_only(duckdb: Any, connection: Any, statement: str) -> None:
    try:
        parsed = connection.extract_statements(statement)
    except duckdb.Error as exc:
        raise QueryError(str(exc)) from exc
    if len(parsed) != 1:
        raise QueryError("Only a single read-only SELECT statement is allowed")
    if parsed[0].type != duckdb.StatementType.SELECT:
        raise QueryError("Only read-only SELECT statements are allowed")


def query(
    directory: str | Path,
    sql: str,
    *,
    limit: int | None = None,
) -> tuple[list[str], list[tuple]]:
    duckdb = duckdb_module()
    views = parquet_files(directory)
    if not views:
        raise FileNotFoundError(
            f"No Parquet files in {directory}. Run `pheasant export parquet` first."
        )
    connection = duckdb.connect(":memory:")
    try:
        for name, file in views.items():
            connection.execute(
                f"CREATE VIEW {_quote(name)} AS "
                f"SELECT * FROM read_parquet({_sql_literal(str(file))})"
            )
        statement = sql.strip().rstrip(";")
        _require_read_only(duckdb, connection, statement)
        if limit is not None:
            statement = f"SELECT * FROM ({statement}) LIMIT {int(limit)}"
        try:
            cursor = connection.execute(statement)
        except duckdb.Error as exc:
            raise QueryError(str(exc)) from exc
        columns = [description[0] for description in cursor.description or []]
        return columns, cursor.fetchall()
    finally:
        connection.close()


def format_rows(columns: list[str], rows: list[tuple], fmt: str = "table") -> str:
    if fmt == "json":
        return json.dumps(
            [dict(zip(columns, row, strict=True)) for row in rows], indent=2, default=str
        )
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(columns)
        writer.writerows(rows)
        return buffer.getvalue().rstrip("\n")
    if not columns:
        return ""
    cells = [[_cell(value) for value in row] for row in rows]
    widths = [
        max(len(column), *(len(row[index]) for row in cells)) if cells else len(column)
        for index, column in enumerate(columns)
    ]
    lines = ["  ".join(column.ljust(widths[i]) for i, column in enumerate(columns))]
    lines.append("  ".join("-" * width for width in widths))
    lines.extend("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in cells)
    lines.append(f"({len(rows)} row{'s' if len(rows) != 1 else ''})")
    return "\n".join(lines)


_CELL_LIMIT = 60


def _cell(value: Any) -> str:
    if value is None:
        return "NULL"
    text = str(value).replace("\n", " ")
    return text if len(text) <= _CELL_LIMIT else text[: _CELL_LIMIT - 1] + "…"
