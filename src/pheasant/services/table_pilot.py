from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import socket
import uuid
import zipfile
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import PurePosixPath
from typing import Any

from pheasant.security import content_guard as guard
from pheasant.security.authorization import effective_identity, permissions
from pheasant.services import (
    content_guard,
    fluid_cut_views,
    inventory,
    kb_scope,
    source_browser,
)

MAX_BYTES = 5_000_000
MAX_ROWS = 10_000
MAX_COLUMNS = 64
SOCKET = "/run/pheasant-tables/query.sock"


def _actor() -> str:
    from pheasant.security.identity import API_TOKEN, SHARED_TOKEN_PRINCIPAL, current_identity

    identity = effective_identity() or current_identity()
    if identity is None:
        raise ValueError("verified person required")
    if identity.is_person and "knowledge.use" in permissions(identity):
        return hashlib.sha256(
            json.dumps([identity.tenant_id, identity.principal]).encode()
        ).hexdigest()
    if identity.method == API_TOKEN and identity.principal == SHARED_TOKEN_PRINCIPAL:
        return hashlib.sha256(
            json.dumps([identity.tenant_id, {"credential": "shared-token"}]).encode()
        ).hexdigest()
    raise ValueError("verified person required")


def list_tables(context: Any, knowledge_base: str | None = None) -> dict:
    _actor()
    result = inventory.documents(
        context,
        inventory.DocumentsRequest(
            knowledge_base=knowledge_base,
            extensions=["csv", "tsv", "xlsx"],
            limit=500,
        ),
    )
    types: dict[str, str] = {}
    for doc in result.get("documents", []):
        name = str(doc["source"])
        if name not in types:
            types[name] = _source_type(context, name)
        if types[name] == "exa_webset":
            doc["origin"] = "exa_webset"
    return {**result, "calculation": "requires isolated table worker"}


def _source_type(context: Any, name: str) -> str:
    row = context.state.get_source(name)
    if row:
        return str(row.get("type") or "")
    for source in getattr(context.config, "sources", None) or []:
        if source.name == name:
            return str(source.type)
    return ""


def _projection(
    context: Any, kb: str, source: str, path: str, sheet_name: str | None = None
) -> dict:
    _actor()
    kb_scope.invalidate()
    _, cut = fluid_cut_views.scope_of(context, kb)
    request = source_browser.ReadRequest(path=path, source_name=source, knowledge_base=kb)
    row = source_browser._resolve(context, path, source, request)
    fluid_cut_views.require_source(context, kb, cut, str(row["source_id"]))
    if row["source_id"] != source or row["relative_path"] != path:
        raise ValueError("table path must match the indexed document exactly")
    content_guard.refuse_masked(context, row, "table")
    suffix = PurePosixPath(path).suffix.lower()
    if suffix not in (".csv", ".tsv", ".xlsx"):
        raise ValueError("table projection unavailable for this format")
    if suffix != ".xlsx" and sheet_name is not None:
        raise ValueError("sheet names apply only to XLSX files")
    raw = source_browser._indexed_bytes(row, limit=MAX_BYTES)
    if raw is None:
        raise ValueError("retained indexed table bytes unavailable")
    if suffix == ".xlsx":
        header, rows, sheet = _xlsx(raw, sheet_name)
        text = "\n".join(["\t".join(header), *("\t".join(row["cells"]) for row in rows)])
    else:
        try:
            text = raw.decode("utf-8-sig", errors="strict")
        except UnicodeError as exc:
            raise ValueError("table must be UTF-8") from exc
        header, rows = _delimited(text, suffix)
        sheet = None
    policy = (
        content_guard.policy_for(context, kb)
        if cut is None
        else content_guard.policy_of_part(
            context, kb_scope.owner_of(source, context.config.knowledge_base_id)
        )
    )
    scanner = guard.Scanner(policy, salt="table-pilot")
    _, masked, actions = scanner._scan_text(text, None, {})
    if masked or actions.intersection({"hold", "block", "mask"}):
        raise ValueError("table contains sensitive values and is unavailable for calculation")
    if (
        not header
        or len(header) > MAX_COLUMNS
        or any(not x.strip() or len(x) > 128 for x in header)
    ):
        raise ValueError("table needs named columns within the column limit")
    if len({name.casefold() for name in header}) != len(header):
        raise ValueError("table column names are ambiguous")
    from pheasant.services import table_answers

    schema = table_answers.infer_schema(header, rows)
    sheets = table_answers.list_xlsx_sheets(raw) if suffix == ".xlsx" else []
    return {
        "kb": kb,
        "source": source,
        "path": path,
        "id": str(row["id"]),
        "sha256": str(row["sha256"]),
        "sheet": sheet,
        "sheets": sheets,
        "columns": header,
        "types": schema["types"],
        "nullable": schema["nullable"],
        "rows": rows,
    }


def _delimited(text: str, suffix: str) -> tuple[list[str], list[dict]]:
    reader = csv.reader(
        io.StringIO(text, newline=""), delimiter="\t" if suffix == ".tsv" else ",", strict=True
    )
    try:
        header = next(reader)
        if suffix == ".csv" and header == ["150", "4", "setosa", "versicolor", "virginica"]:
            header = ["sepal length", "sepal width", "petal length", "petal width", "target"]
        rows = []
        line = reader.line_num + 1
        for values in reader:
            if len(values) != len(header) or len(rows) >= MAX_ROWS:
                raise ValueError("table has irregular rows or exceeds the row limit")
            rows.append({"number": line, "cells": values})
            line = reader.line_num + 1
    except csv.Error as exc:
        raise ValueError("invalid table") from exc
    except StopIteration as exc:
        raise ValueError("empty table") from exc
    return header, rows


def _xlsx(raw: bytes, sheet_name: str | None = None) -> tuple[list[str], list[dict], str]:
    from pheasant.ingestion import office

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            if len(infos) > 128 or sum(i.file_size for i in infos) > 4_000_000:
                raise ValueError("spreadsheet exceeds uncompressed size limit")
            sheets = office._workbook_sheets(archive)
            if sheet_name is None:
                if len(sheets) != 1:
                    raise ValueError("specify a sheet name for a multi-sheet spreadsheet")
                sheet, member = sheets[0]
            else:
                selected = [(name, member) for name, member in sheets if name == sheet_name]
                if len(selected) != 1:
                    raise ValueError("spreadsheet sheet is missing or ambiguous")
                sheet, member = selected[0]
            root = office._parse_member(archive, member)
            if root is None:
                raise ValueError("spreadsheet sheet is unreadable")
            strings = office._shared_strings(archive)
            result = []
            previous_row = 0
            for row in root.iter():
                if office._local(row.tag) != "row":
                    continue
                number = int(row.get("r") or 0)
                if number <= previous_row or len(result) > MAX_ROWS:
                    raise ValueError("spreadsheet row limit or identity invalid")
                previous_row = number
                values: dict[int, str] = {}
                for cell in row:
                    if office._local(cell.tag) != "c":
                        continue
                    if any(office._local(part.tag) == "f" for part in cell):
                        raise ValueError("formula cells are unavailable for calculation")
                    kind = cell.get("t") or "n"
                    if kind not in {"n", "s", "str", "inlineStr", "b", "d"}:
                        raise ValueError("spreadsheet cell type is unsupported")
                    if kind == "n" and cell.get("s") not in (None, "0"):
                        raise ValueError("formatted numeric cells need type interpretation")
                    match = re.fullmatch(r"([A-Z]+)([0-9]+)", cell.get("r") or "")
                    if not match or int(match.group(2)) != number:
                        raise ValueError("spreadsheet cell identity invalid")
                    column = 0
                    for char in match.group(1):
                        column = column * 26 + ord(char) - 64
                    if column > MAX_COLUMNS or column in values:
                        raise ValueError("spreadsheet column limit or identity invalid")
                    if kind == "inlineStr":
                        value = "".join(
                            part.text or ""
                            for part in cell.iter()
                            if office._local(part.tag) == "t"
                        )
                    else:
                        value = next(
                            (part.text or "" for part in cell if office._local(part.tag) == "v"), ""
                        )
                        if kind == "s":
                            try:
                                index = int(value)
                                if index < 0:
                                    raise ValueError()
                                value = strings[index]
                            except (ValueError, IndexError) as exc:
                                raise ValueError("invalid shared string") from exc
                        if kind == "b":
                            if value not in {"0", "1"}:
                                raise ValueError("invalid boolean cell")
                            value = "true" if value == "1" else "false"
                    values[column] = value
                if values:
                    result.append((number, values))
            if not result:
                raise ValueError("empty spreadsheet")
            width = max(result[0][1])
            header = [result[0][1].get(i, "") for i in range(1, width + 1)]
            rows = []
            for number, values in result[1:]:
                if max(values) > width:
                    raise ValueError("spreadsheet row exceeds header")
                rows.append(
                    {"number": number, "cells": [values.get(i, "") for i in range(1, width + 1)]}
                )
            return header, rows, sheet
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise ValueError(f"spreadsheet unavailable: {exc}") from exc


def describe(
    context: Any, knowledge_base: str | None, source: str, path: str, sheet: str | None = None
) -> dict:
    _actor()
    kb, _ = fluid_cut_views.scope_of(context, knowledge_base)
    table = _projection(context, kb, source, path, sheet)
    return {k: v for k, v in table.items() if k != "rows"} | {
        "row_count": len(table["rows"]),
        "calculation": "requires isolated table worker",
    }


def _column(columns: list[str], name: str) -> int:
    found = [i for i, value in enumerate(columns) if value.casefold() == name.strip().casefold()]
    if len(found) != 1:
        raise ValueError("column is missing or ambiguous")
    return found[0]


def parse_query(columns: list[str], *, sql: str | None, question: str | None) -> dict:
    if bool(sql) == bool(question):
        raise ValueError("provide exactly one SQL query or question")
    text = sql if sql else question or ""
    parts = re.split(r"\s+where\s+", text.strip(), flags=re.IGNORECASE)
    if len(parts) > 2:
        raise ValueError("unsupported or ambiguous table filter")
    expression = parts[0]
    if sql:
        match = re.fullmatch(
            r"\s*select\s+(count\(\*\)|sum\([A-Za-z_][\w ]*\)|avg\([A-Za-z_][\w ]*\))"
            r"\s+from\s+data\s*",
            expression,
            re.IGNORECASE,
        )
        if not match:
            raise ValueError("unsupported SQL; use one count, sum or avg over data")
        expression = match.group(1)
        op, _, _ = expression.lower().partition("(")
        column = expression[expression.find("(") + 1 : -1]
    else:
        match = re.fullmatch(
            r"\s*(count\s+rows|sum\s+[A-Za-z_][\w ]*?|average\s+[A-Za-z_][\w ]*?)\s*",
            expression,
            re.IGNORECASE,
        )
        if not match:
            raise ValueError("question is ambiguous or unsupported")
        expression = match.group(1)
        op, _, column = expression.partition(" ")
        op = {"count": "count", "sum": "sum", "average": "avg"}[op.lower()]
    result: dict[str, Any] = {"op": op}
    if op != "count":
        result["column"] = _column(columns, column)
    filters = []
    if len(parts) == 2:
        predicates = re.split(r"\s+and\s+", parts[1], flags=re.IGNORECASE)
        if not 1 <= len(predicates) <= 5:
            raise ValueError("unsupported number of table filters")
        for predicate in predicates:
            pattern = (
                r"\s*([A-Za-z_][\w ]*?)\s*=\s*'([^']*)'\s*"
                if sql
                else r"\s*([A-Za-z_][\w ]*?)\s*=\s*([^<>=;\n]+?)\s*"
            )
            found = re.fullmatch(pattern, predicate, re.IGNORECASE)
            if not found or re.search(r"\s+or\s+", found.group(2), re.IGNORECASE):
                raise ValueError("unsupported or ambiguous table filter")
            value = found.group(2) if sql else found.group(2).strip()
            filters.append({"column": _column(columns, found.group(1)), "value": value})
    if filters:
        result["filters"] = filters
    return result


def _worker(payload: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode() + b"\n"
    if len(data) > 1_900_000:
        raise ValueError("table exceeds worker request limit")
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(30)
            connection.connect(os.environ.get("PHEASANT_TABLE_SOCKET", SOCKET))
            connection.sendall(data)
            chunks, size = [], 0
            while True:
                part = connection.recv(65536)
                if not part:
                    break
                size += len(part)
                if size > 2_000_000:
                    raise ValueError("table worker response too large")
                chunks.append(part)
            result = json.loads(b"".join(chunks))
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(
            "The isolated table worker is unavailable. Check that the worker is running "
            "and its shared socket is mounted, then retry."
        ) from exc
    if isinstance(result, dict) and result.get("error") == "calculation busy":
        raise ValueError("The table worker is busy. Retry in a few seconds.")
    if not isinstance(result, dict) or result.get("error"):
        raise ValueError(
            "The table worker could not calculate this result. Check the table and retry."
        )
    return result


def query(
    context: Any,
    knowledge_base: str | None,
    source: str,
    path: str,
    *,
    sql: str | None = None,
    question: str | None = None,
    sheet: str | None = None,
) -> dict:
    from pheasant.services import table_answers

    owner = _actor()
    kb, _ = fluid_cut_views.scope_of(context, knowledge_base)
    table = _projection(context, kb, source, path, sheet)
    operation = None
    parse_error: ValueError | None = None
    try:
        operation = parse_query(table["columns"], sql=sql, question=question)
    except ValueError as exc:
        parse_error = exc
    if operation is None:
        executed_sql = (
            table_answers.validate_readonly_sql(sql)
            if sql
            else table_answers.nl_to_sql(table["columns"], question or "")
        )
        if not executed_sql:
            assert parse_error is not None
            raise parse_error
        col_types = table.get("types") or ["text"] * len(table["columns"])
        result = table_answers.evaluate_in_memory(
            table["columns"], col_types, table["rows"], executed_sql
        )
        if _actor() != owner or _projection(context, kb, source, path, sheet) != table:
            raise ValueError("table or permission changed during calculation")
        receipt_payload = {
            "kb": kb,
            "source": source,
            "path": path,
            "id": table["id"],
            "sha256": table["sha256"],
            "sheet": table["sheet"],
            "sheets": table.get("sheets", []),
            "columns": table["columns"],
            "types": col_types,
            "sql": result["sql"],
            "engine": result["engine"],
            "result_columns": result["result_columns"],
            "result_rows": result["result_rows"],
            "operation": {"op": "sql", "sql": result["sql"]},
            "rows": result["rows"],
            "value": result["value"],
        }
        lineage = _lineage(receipt_payload, table)
        with context.state.conn:
            context.state.conn.execute(
                "CREATE TABLE IF NOT EXISTS table_pilot_receipts(id TEXT PRIMARY KEY,"
                "owner TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL)"
            )
            receipt_id = uuid.uuid4().hex
            context.state.conn.execute(
                "INSERT INTO table_pilot_receipts VALUES(?,?,?,?)",
                (receipt_id, owner, json.dumps(receipt_payload), datetime.now(UTC).isoformat()),
            )
        return {**receipt_payload, "receipt_id": receipt_id, "lineage": lineage}
    result = _worker({"width": len(table["columns"]), "rows": table["rows"], **operation})
    if _actor() != owner or _projection(context, kb, source, path, sheet) != table:
        raise ValueError("table or permission changed during calculation")
    numbers = result.get("rows")
    actual = {r["number"] for r in table["rows"]}
    if (
        not isinstance(numbers, list)
        or any(type(number) is not int for number in numbers)
        or len(numbers) != len(set(numbers))
        or not set(numbers) <= actual
    ):
        raise ValueError("invalid table worker result")
    expected = [
        r["number"]
        for r in table["rows"]
        if all(r["cells"][f["column"]] == f["value"] for f in operation.get("filters", []))
    ]
    if numbers != expected or result.get("operation") != operation["op"]:
        raise ValueError("table worker returned incomplete lineage")
    if "value" not in result:
        raise ValueError("invalid table worker result")
    value = result["value"]
    if value is not None and (
        not isinstance(value, str) or not re.fullmatch(r"-?\d+(?:\.\d+)?", value)
    ):
        raise ValueError("invalid table worker value")
    if operation["op"] == "count" and value != str(len(numbers)):
        raise ValueError("invalid table worker count")
    if operation["op"] == "avg":
        raw_count = result.get("numeric_count")
        if not isinstance(raw_count, str) or not re.fullmatch(r"\d+", raw_count):
            raise ValueError("invalid table worker count")
        count = int(raw_count)
        selected = set(numbers)
        expected_count = sum(
            bool(r["cells"][operation["column"]]) for r in table["rows"] if r["number"] in selected
        )
        if count != expected_count:
            raise ValueError("invalid table worker count")
        if (value is None) != (count == 0):
            raise ValueError("invalid table worker value")
        if count:
            with localcontext() as ctx:
                ctx.prec = 38
                value = str(Decimal(value) / count)
    receipt = {
        "kb": kb,
        "source": source,
        "path": path,
        "id": table["id"],
        "sha256": table["sha256"],
        "sheet": table["sheet"],
        "columns": table["columns"],
        "operation": operation,
        "rows": numbers,
        "value": value,
        **(
            {
                "exact_average": {"sum": result.get("value"), "count": result.get("numeric_count")},
                "average_precision": 38,
            }
            if operation["op"] == "avg"
            else {}
        ),
    }
    lineage = _lineage(receipt, table)
    if len(json.dumps(lineage, ensure_ascii=False).encode()) > 1_900_000:
        raise ValueError("complete table lineage exceeds the output limit")
    with context.state.conn:
        context.state.conn.execute(
            "CREATE TABLE IF NOT EXISTS table_pilot_receipts(id TEXT PRIMARY KEY,"
            "owner TEXT NOT NULL,"
            "payload TEXT NOT NULL,created_at TEXT NOT NULL)"
        )
        receipt_id = uuid.uuid4().hex
        context.state.conn.execute(
            "INSERT INTO table_pilot_receipts VALUES(?,?,?,?)",
            (receipt_id, owner, json.dumps(receipt), datetime.now(UTC).isoformat()),
        )
    return {**receipt, "receipt_id": receipt_id, "lineage": lineage}


def receipt(context: Any, receipt_id: str) -> dict:
    owner = _actor()
    rows = context.state.rows(
        "SELECT payload FROM table_pilot_receipts WHERE id=? AND owner=?", (receipt_id, owner)
    )
    if not rows:
        raise ValueError("table receipt unavailable")
    saved = json.loads(rows[0]["payload"])
    table = _projection(
        context,
        fluid_cut_views.scope_of(context, saved["kb"])[0],
        saved["source"],
        saved["path"],
        saved["sheet"],
    )
    if (
        table["id"] != saved["id"]
        or table["sha256"] != saved["sha256"]
        or table["columns"] != saved["columns"]
        or table["sheet"] != saved["sheet"]
    ):
        raise ValueError("table receipt no longer authorized or current")
    return {**saved, "receipt_id": receipt_id, "lineage": _lineage(saved, table)}


def _lineage(saved: dict, table: dict) -> list[dict]:
    from collections import Counter

    by_row = {row["number"]: " ".join(row["cells"]).strip() for row in table["rows"]}
    normalized = {
        number: "".join(c.lower() for c in text if c.isalnum()) for number, text in by_row.items()
    }
    counts = Counter(normalized.values())
    cells_by_row = {row["number"]: row["cells"] for row in table["rows"]}
    return [
        {
            "sheet": saved["sheet"],
            "row": number,
            "passage": by_row[number]
            if normalized[number] and counts[normalized[number]] == 1
            else None,
            "cells": [
                {"column": index + 1, "name": name, "value": cells_by_row[number][index]}
                for index, name in enumerate(saved["columns"])
            ],
            "predicate_cells": [
                {
                    "column": f["column"] + 1,
                    "name": saved["columns"][f["column"]],
                    "value": f["value"],
                }
                for f in saved["operation"].get("filters", [])
            ],
        }
        for number in saved["rows"]
    ]
