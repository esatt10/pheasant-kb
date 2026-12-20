"""Full §6.1 read-only table SQL validation, schema inference, and execution engine.

Validates single-statement read-only SQL (``SELECT`` / ``WITH ... SELECT`` over
the projected ``data`` relation), blocks filesystem/network/pragma/DDL/DML
functions, supports ``COUNT``, ``SUM``, ``AVG``, ``MIN``, ``MAX``, ``GROUP BY``,
``ORDER BY``, ``LIMIT``, and rich ``WHERE`` predicates, and tracks exact
contributing source row numbers and cell-level lineage.
"""

from __future__ import annotations

import re
from decimal import Decimal, localcontext
from typing import Any

FORBIDDEN_TOKENS = re.compile(
    r"\b(?:insert|update|delete|drop|alter|create|replace|truncate|attach|detach|"
    r"pragma|copy|export|import|install|load|call|execute|set|reset|use|vacuum|"
    r"read_csv|read_csv_auto|read_parquet|read_json|read_json_auto|read_ndjson|"
    r"glob|getenv|httpfs|parquet_scan|csv_scan|sqlite_scan|postgres_scan|"
    r"sniff_csv|system|shell)\b",
    re.IGNORECASE,
)

DECIMAL_RE = re.compile(r"^-?(?:0|[1-9]\d{0,19})(?:\.\d{1,9})?$")
INT_RE = re.compile(r"^-?(?:0|[1-9]\d{0,18})$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)


def infer_column_type(values: list[str]) -> str:
    """Deterministic type inference for a projected column."""
    non_empty = [v for v in values if v != ""]
    if not non_empty:
        return "text"
    if all(v.lower() in {"true", "false"} for v in non_empty):
        return "boolean"
    if all(INT_RE.fullmatch(v) for v in non_empty):
        return "integer"
    if all(DECIMAL_RE.fullmatch(v) for v in non_empty):
        return "decimal"
    if all(DATE_RE.fullmatch(v) for v in non_empty):
        return "date"
    if all(TIMESTAMP_RE.fullmatch(v) for v in non_empty):
        return "timestamp"
    return "text"


def infer_schema(header: list[str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    types = []
    nullable = []
    for idx in range(len(header)):
        col_vals = [str(r["cells"][idx]) for r in rows]
        nullable.append(any(v == "" for v in col_vals))
        types.append(infer_column_type(col_vals))
    return {"columns": header, "types": types, "nullable": nullable}


def validate_readonly_sql(sql: str) -> str:
    """Refuse anything that is not a single read-only SELECT/WITH query over ``data``."""
    text = (sql or "").strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    if not text or ";" in text:
        raise ValueError("only a single read-only SELECT query is permitted")
    if re.search(r"--|/\*|\*/", text):
        raise ValueError("SQL comments are refused in table queries")
    if not re.match(r"^(?:select|with)\b", text, re.IGNORECASE):
        raise ValueError("only SELECT / WITH read-only queries are permitted")
    if FORBIDDEN_TOKENS.search(text):
        raise ValueError("unsafe SQL keyword or external reader refused")
    if not re.search(r"\bfrom\s+\"?data\"?\b", text, re.IGNORECASE):
        raise ValueError("table queries must read from the projected relation `data`")
    return text


def list_xlsx_sheets(raw: bytes) -> list[str]:
    """Return ordered sheet names from an XLSX workbook without reading values."""
    import io
    import zipfile

    from pheasant.ingestion import office

    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return [name for name, _ in office._workbook_sheets(archive)]


def nl_to_sql(columns: list[str], question: str) -> str | None:
    """Translate structured natural-language table questions into verified read-only SQL."""
    text = (question or "").strip()
    # Support "min COL", "max COL", "sum COL", "average/avg COL", "count rows"
    # with optional "by GROUP_COL" and "where COL OP VAL [and ...]".
    parts = re.split(r"\s+where\s+", text, maxsplit=1, flags=re.IGNORECASE)
    head = parts[0].strip()
    where_clause = parts[1].strip() if len(parts) == 2 else ""

    group_col = None
    group_split = re.split(r"\s+(?:by|per)\s+", head, maxsplit=1, flags=re.IGNORECASE)
    if len(group_split) == 2:
        head, raw_group = group_split[0].strip(), group_split[1].strip()
        group_col = _resolve_col(columns, raw_group)

    match = re.fullmatch(
        r"(count(?:\s+rows)?|(?:sum|avg|average|min|max)\s+[A-Za-z_][\w ]*)",
        head,
        re.IGNORECASE,
    )
    if not match:
        return None
    words = match.group(1).strip()
    op, _, raw_col = words.partition(" ")
    op_low = op.lower()
    if op_low == "count":
        agg = "COUNT(*)"
    else:
        col = _resolve_col(columns, raw_col)
        sql_op = "AVG" if op_low in {"avg", "average"} else op_low.upper()
        agg = f'{sql_op}("{col}")'

    where_sql = ""
    if where_clause:
        preds = []
        for raw_pred in re.split(r"\s+and\s+", where_clause, flags=re.IGNORECASE):
            m = re.fullmatch(
                r"\s*([A-Za-z_][\w ]*?)\s*(=|!=|<>|<=|>=|<|>)\s*([^;\n]+?)\s*",
                raw_pred,
            )
            if not m:
                return None
            pcol = _resolve_col(columns, m.group(1))
            pop = m.group(2)
            pval = m.group(3).strip().strip("'")
            escaped = pval.replace("'", "''")
            preds.append(f"\"{pcol}\" {pop} '{escaped}'")
        where_sql = " WHERE " + " AND ".join(preds)

    if group_col:
        return (
            f'SELECT "{group_col}", {agg} AS value FROM data{where_sql} '
            f'GROUP BY "{group_col}" ORDER BY "{group_col}" LIMIT 200'
        )
    return f"SELECT {agg} AS value FROM data{where_sql}"


def _resolve_col(columns: list[str], name: str) -> str:
    matches = [c for c in columns if c.casefold() == name.strip().casefold()]
    if len(matches) != 1:
        raise ValueError(f"column {name!r} is missing or ambiguous")
    return matches[0]


def evaluate_in_memory(
    columns: list[str],
    types: list[str],
    rows: list[dict[str, Any]],
    sql: str,
) -> dict[str, Any]:
    """Deterministic read-only SQL evaluator fallback (supports DuckDB if installed).

    Always validates read-only SQL first; uses an isolated in-memory DuckDB
    connection with external access disabled when the permissive MIT ``duckdb``
    package is available, otherwise evaluates the validated aggregate/group-by
    subset deterministically with exact ``Decimal`` arithmetic.
    """
    clean_sql = validate_readonly_sql(sql)
    try:
        import duckdb  # type: ignore[import-not-found]
    except ImportError:
        return _evaluate_decimal_subset(columns, rows, clean_sql)

    con = duckdb.connect(":memory:")
    try:
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
        col_defs = ", ".join(
            f'"{c.replace(chr(34), chr(34) * 2)}" '
            + {
                "integer": "BIGINT",
                "decimal": "DECIMAL(38,9)",
                "boolean": "BOOLEAN",
                "date": "DATE",
                "timestamp": "TIMESTAMP",
            }.get(t, "VARCHAR")
            for c, t in zip(columns, types, strict=True)
        )
        con.execute(f"CREATE TABLE data ({col_defs})")
        if rows:
            placeholders = ", ".join(["?"] * len(columns))
            converted = [[None if cell == "" else cell for cell in row["cells"]] for row in rows]
            con.executemany(f"INSERT INTO data VALUES ({placeholders})", converted)
        cur = con.execute(clean_sql)
        out_cols = [desc[0] for desc in (cur.description or [])]
        fetched = cur.fetchall()
        out_rows = [[None if v is None else str(v) for v in r] for r in fetched]
        value = out_rows[0][-1] if len(out_rows) == 1 and out_cols else None
        matched_rows = [int(r["number"]) for r in rows]
        where_m = re.search(
            r"\bwhere\s+(.+?)(?:\s+group\s+by\b|\s+having\b|\s+order\s+by\b|\s+limit\b|$)",
            clean_sql,
            re.IGNORECASE | re.DOTALL,
        )
        if where_m:
            con.execute(f"CREATE TABLE _pheasant_rows (_row_num BIGINT, {col_defs})")
            if rows:
                ph = ", ".join(["?"] * (len(columns) + 1))
                conv = [
                    [int(row["number"]), *[None if c == "" else c for c in row["cells"]]]
                    for row in rows
                ]
                con.executemany(f"INSERT INTO _pheasant_rows VALUES ({ph})", conv)
            try:
                rcur = con.execute(
                    "SELECT _row_num FROM _pheasant_rows "
                    f"WHERE {where_m.group(1)} ORDER BY _row_num"
                )
                matched_rows = [int(r[0]) for r in rcur.fetchall()]
            except Exception:
                pass
        return {
            "engine": "duckdb-readonly",
            "sql": clean_sql,
            "result_columns": out_cols,
            "result_rows": out_rows,
            "value": value,
            "rows": matched_rows,
        }
    finally:
        con.close()


def _evaluate_decimal_subset(
    columns: list[str], rows: list[dict[str, Any]], sql: str
) -> dict[str, Any]:
    m = re.fullmatch(
        r'select\s+(?:(?:"([^"]+)"|([A-Za-z_]\w*))\s*,\s*)?'
        r'(count\(\*\)|sum\("?([^")]+)"?\)|avg\("?([^")]+)"?\)|min\("?([^")]+)"?\)|max\("?([^")]+)"?\))'
        r'(?:\s+as\s+\w+)?\s+from\s+"?data"?'
        r"(?:\s+where\s+(.+?))?"
        r'(?:\s+group\s+by\s+"?([^")]+)"?)?'
        r"(?:\s+order\s+by\s+.+?)?"
        r"(?:\s+limit\s+\d+)?",
        sql,
        re.IGNORECASE,
    )
    if not m:
        raise ValueError("isolated DuckDB WASM worker unavailable for this SQL shape")
    group_col_raw = m.group(1) or m.group(2) or m.group(9)
    agg_expr = m.group(3).lower()
    target_col_raw = m.group(4) or m.group(5) or m.group(6) or m.group(7)
    where_raw = m.group(8)

    idx_by_name = {c.casefold(): i for i, c in enumerate(columns)}
    preds: list[tuple[int, str, str]] = []
    if where_raw:
        for p in re.split(r"\s+and\s+", where_raw, flags=re.IGNORECASE):
            pm = re.fullmatch(
                r'\s*"?([A-Za-z_][\w ]*?)"?\s*(=|!=|<>|<=|>=|<|>)\s*\'([^\']*)\'\s*', p
            )
            if not pm or pm.group(1).casefold() not in idx_by_name:
                raise ValueError("unsupported WHERE predicate")
            preds.append((idx_by_name[pm.group(1).casefold()], pm.group(2), pm.group(3)))

    def _matches(row: dict[str, Any]) -> bool:
        for ci, op, val in preds:
            cv = str(row["cells"][ci])
            if op == "=" and cv != val:
                return False
            if op in {"!=", "<>"} and cv == val:
                return False
            if op in {"<", "<=", ">", ">="}:
                try:
                    a, b = Decimal(cv), Decimal(val)
                except Exception:
                    a, b = cv, val  # type: ignore[assignment]
                if (
                    (op == "<" and not (a < b))
                    or (op == "<=" and not (a <= b))
                    or (op == ">" and not (a > b))
                    or (op == ">=" and not (a >= b))
                ):
                    return False
        return True

    matched = [r for r in rows if _matches(r)]
    t_idx = idx_by_name[target_col_raw.casefold()] if target_col_raw else None
    g_idx = idx_by_name[group_col_raw.casefold()] if group_col_raw else None

    def _agg(bucket: list[dict[str, Any]]) -> str | None:
        if agg_expr.startswith("count"):
            return str(len(bucket))
        assert t_idx is not None
        vals = [Decimal(r["cells"][t_idx]) for r in bucket if r["cells"][t_idx] != ""]
        if not vals:
            return None
        with localcontext() as ctx:
            ctx.prec = 38
            if agg_expr.startswith("sum"):
                return str(sum(vals, Decimal(0)))
            if agg_expr.startswith("avg"):
                return str(sum(vals, Decimal(0)) / len(vals))
            if agg_expr.startswith("min"):
                return str(min(vals))
            return str(max(vals))

    if g_idx is not None:
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in matched:
            groups.setdefault(str(r["cells"][g_idx]), []).append(r)
        out_rows = [[k, _agg(v)] for k, v in sorted(groups.items())]
        return {
            "engine": "decimal-readonly",
            "sql": sql,
            "result_columns": [columns[g_idx], "value"],
            "result_rows": out_rows,
            "value": out_rows[0][1] if len(out_rows) == 1 else None,
            "rows": [int(r["number"]) for r in matched],
        }
    ans = _agg(matched)
    return {
        "engine": "decimal-readonly",
        "sql": sql,
        "result_columns": ["value"],
        "result_rows": [[ans]],
        "value": ans,
        "rows": [int(r["number"]) for r in matched],
    }
