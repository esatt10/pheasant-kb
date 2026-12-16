"""One synthetic table exercises exact WASM totals and current-cut safety."""

import hashlib
import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.security.identity import LOCAL_SESSION, Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, table_pilot
from tests.conftest import seed_source


def test_local_table_exact_total_lineage_and_revalidation(loaded_config, tmp_path, monkeypatch):
    worker = Path(__file__).parents[1] / "table-worker" / "calculate.cjs"
    if not shutil.which("node") or not (worker.parent / "node_modules").is_dir():
        pytest.skip("pinned local DuckDB WASM worker is not installed")
    content = b"region,amount\neast,0.1\neast,0.2\nwest,4\n"
    path = tmp_path / "facts.csv"
    path.write_bytes(content)
    state = StateStore()
    seed_source(state, "demo", loaded_config.knowledge_base_id)
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256,size_bytes)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            "table",
            "demo",
            "document",
            str(path),
            "facts.csv",
            hashlib.sha256(content).hexdigest(),
            len(content),
        ),
    )
    token = bind_identity(
        Identity("local:test", LOCAL_SESSION, roles=("Reader",), tenant_id="pheasant-local")
    )

    def calculate(payload):
        result = subprocess.run(
            ["node", str(worker)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=20,
            check=True,
        )
        return json.loads(result.stdout)

    monkeypatch.setattr(table_pilot, "_worker", calculate)
    try:
        context = ServiceContext(config=loaded_config, state=state, searcher=None)
        answer = table_pilot.query(
            context, None, "demo", "facts.csv", question="sum amount where region = east"
        )
        assert answer["value"] == "0.300000000"
        assert [row["row"] for row in answer["lineage"]] == [2, 3]
        assert table_pilot.receipt(context, answer["receipt_id"])["sha256"] == answer["sha256"]
        with pytest.raises(ValueError):
            table_pilot.query(
                context, None, "demo", "facts.csv", sql="SELECT count(*) FROM data; DROP TABLE data"
            )
        path.write_text("region,amount\neast,999\n", encoding="utf-8")
        with pytest.raises(ValueError):
            table_pilot.receipt(context, answer["receipt_id"])
    finally:
        reset_identity(token)
        state.close()


def test_xlsx_rows_keep_original_cell_positions_and_refuse_formulas():
    def workbook(formula: bool) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr(
                "xl/worksheets/sheet1.xml",
                (
                    '<worksheet><sheetData><row r="1">'
                    '<c r="A1" t="inlineStr"><is><t>region</t></is></c>'
                    '<c r="B1" t="inlineStr"><is><t>amount</t></is></c></row>'
                    '<row r="7"><c r="A7" t="inlineStr"><is><t>east</t></is></c>'
                    f'<c r="B7">{"<f>1+1</f>" if formula else ""}<v>2</v></c>'
                    "</row></sheetData></worksheet>"
                ),
            )
        return out.getvalue()

    columns, rows, _ = table_pilot._xlsx(workbook(False))
    assert columns == ["region", "amount"] and rows == [{"number": 7, "cells": ["east", "2"]}]
    with pytest.raises(ValueError, match="formula"):
        table_pilot._xlsx(workbook(True))
