import re
import time

import duckdb
import pytest

from pheasant.services import table_answers

COLUMNS = ["id", "price", "day", "seen", "ok", "name"]
TYPES = ["integer", "decimal", "date", "timestamp", "boolean", "text"]


def _rows(n):
    out = []
    for i in range(n):
        out.append(
            {
                "number": i + 2,
                "cells": [
                    "" if i % 7 == 3 else str(i),
                    "" if i % 5 == 1 else f"{i * 1.25:.2f}",
                    "" if i % 6 == 2 else f"2026-0{1 + i % 9}-1{i % 9}",
                    "" if i % 8 == 5 else f"2026-03-0{1 + i % 9} 1{i % 10}:30:00",
                    "" if i % 4 == 0 else ("true" if i % 3 else "false"),
                    "" if i % 9 == 4 else f"n{i % 4}",
                ],
            }
        )
    return out


def _oracle(columns, types, rows, sql):
    clean_sql = table_answers.validate_readonly_sql(sql)
    con = duckdb.connect(":memory:")
    try:
        col_defs = ", ".join(
            f'"{c}" {table_answers._SQL_TYPES.get(t, "VARCHAR")}'
            for c, t in zip(columns, types, strict=True)
        )
        con.execute(f"CREATE TABLE data ({col_defs})")
        ph = ", ".join(["?"] * len(columns))
        con.executemany(
            f"INSERT INTO data VALUES ({ph})",
            [[None if c == "" else c for c in r["cells"]] for r in rows],
        )
        cur = con.execute(clean_sql)
        out_cols = [d[0] for d in cur.description or []]
        out_rows = [[None if v is None else str(v) for v in r] for r in cur.fetchall()]
        matched = [int(r["number"]) for r in rows]
        m = re.search(
            r"\bwhere\s+(.+?)(?:\s+group\s+by\b|\s+having\b|\s+order\s+by\b|\s+limit\b|$)",
            clean_sql,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            con.execute(f"CREATE TABLE _r (_row_num BIGINT, {col_defs})")
            con.executemany(
                f"INSERT INTO _r VALUES (?, {ph})",
                [[r["number"], *[None if c == "" else c for c in r["cells"]]] for r in rows],
            )
            matched = [
                int(x[0])
                for x in con.execute(
                    f"SELECT _row_num FROM _r WHERE {m.group(1)} ORDER BY _row_num"
                ).fetchall()
            ]
        value = out_rows[0][-1] if len(out_rows) == 1 and out_cols else None
        return {
            "result_columns": out_cols,
            "result_rows": out_rows,
            "value": value,
            "rows": matched,
        }
    finally:
        con.close()


QUERIES = [
    "select count(*) from data",
    "select sum(price) from data where ok",
    "select name, count(*) from data group by name order by name nulls first",
    "select avg(id) from data where day >= '2026-04-01'",
    "select id, price from data where price > 10 order by id limit 5",
    "select max(seen) from data where name = 'n1'",
    "select ok, sum(price) from data group by ok order by ok nulls first",
    "select count(*) from data where seen is null",
    "select min(day), max(day) from data where id between 5 and 40",
    "select name, avg(price) from data where ok = false"
    " group by name order by 2 desc nulls last, 1 nulls first",
]


@pytest.mark.parametrize("sql", QUERIES)
def test_columnar_loader_matches_row_loader(sql):
    rows = _rows(60)
    got = table_answers.evaluate_in_memory(COLUMNS, TYPES, rows, sql)
    want = _oracle(COLUMNS, TYPES, rows, sql)
    for key in ("result_columns", "result_rows", "value", "rows"):
        assert got[key] == want[key], key


def test_empty_table_still_answers():
    got = table_answers.evaluate_in_memory(COLUMNS, TYPES, [], "select count(*) from data")
    assert got["value"] == "0"


@pytest.mark.parametrize(
    "sql",
    [
        "select * from read_csv('/etc/passwd')",
        "select * from read_text('/etc/hostname')",
    ],
)
def test_external_readers_still_refused(sql):
    with pytest.raises((ValueError, duckdb.Error)):
        table_answers.evaluate_in_memory(COLUMNS, TYPES, _rows(3), sql)


def test_two_thousand_rows_twenty_columns_answer_fast():
    columns = [f"c{i}" for i in range(20)]
    types = ["integer" if i % 2 else "text" for i in range(20)]
    rows = [
        {"number": n + 2, "cells": [str(n * i) if i % 2 else f"t{n % 13}" for i in range(20)]}
        for n in range(2000)
    ]
    sql = "select c0, sum(c1) from data where c3 > 100 group by c0"
    table_answers.evaluate_in_memory(columns, types, rows[:10], sql)
    best = min(
        _timed(lambda: table_answers.evaluate_in_memory(columns, types, rows, sql))
        for _ in range(3)
    )
    assert best < 0.3, best


def _timed(fn):
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start
