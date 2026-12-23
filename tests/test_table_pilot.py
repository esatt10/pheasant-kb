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
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    content = (
        b"region,amount,quarter,role\nNortheast,0.1,Q3,Contractor\n"
        b"Northeast,0.2,Q3,Employee\nWest,4,Q3,Contractor\n"
    )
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
        from types import SimpleNamespace

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from pheasant.api.table_pilot_routes import register_table_pilot_routes
        from pheasant.mcp_server.table_pilot_tools import register_table_pilot_tools

        context = ServiceContext(config=loaded_config, state=state, searcher=None)
        answer = table_pilot.query(
            context,
            None,
            "demo",
            "facts.csv",
            question="sum amount where region = Northeast and quarter = Q3 and role = Contractor",
        )
        assert answer["value"] == "0.100000000"
        assert [row["row"] for row in answer["lineage"]] == [2]
        assert [cell["name"] for cell in answer["lineage"][0]["predicate_cells"]] == [
            "region",
            "quarter",
            "role",
        ]
        sql = (
            "SELECT sum(amount) FROM data WHERE region = 'Northeast' "
            "AND quarter = 'Q3' AND role = 'Contractor'"
        )
        assert (
            table_pilot.parse_query(answer["columns"], sql=sql, question=None)
            == answer["operation"]
        )
        whitespace = table_pilot.parse_query(
            answer["columns"],
            sql="SELECT count(*) FROM data WHERE region = ' East '",
            question=None,
        )
        assert whitespace["filters"][0]["value"] == " East "
        assert table_pilot.receipt(context, answer["receipt_id"])["sha256"] == answer["sha256"]
        app = FastAPI()
        register_table_pilot_routes(app, services=context)
        with TestClient(app) as client:
            response = client.post("/tables/describe", json={"source": "demo", "path": "facts.csv"})
            assert response.status_code == 200 and response.json()["row_count"] == 3
            response = client.post(
                "/tables/ask",
                json={"source": "demo", "path": "facts.csv", "question": "count rows"},
            )
            assert response.status_code == 200
            http_answer = response.json()
            assert http_answer["lineage"][0]["cells"][1]["value"] == "0.1"

        class MCP:
            def __init__(self):
                self.tools = {}

            def tool(self):
                def register(fn):
                    self.tools[fn.__name__] = fn
                    return fn

                return register

        mcp = MCP()
        register_table_pilot_tools(mcp, SimpleNamespace(services=context), lambda fn: fn)
        assert (
            mcp.tools["describe_table"](loaded_config.knowledge_base_id, "demo", "facts.csv")[
                "row_count"
            ]
            == 3
        )
        mcp_answer = mcp.tools["ask_table"](
            loaded_config.knowledge_base_id, "demo", "facts.csv", "count rows"
        )
        assert mcp_answer["lineage"] == http_answer["lineage"]
        assert (
            mcp.tools["get_table_receipt"](http_answer["receipt_id"])["lineage"]
            == (http_answer["lineage"])
        )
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

    multi = io.BytesIO()
    with zipfile.ZipFile(multi, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            (
                '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="East" r:id="r1"/><sheet name="West" r:id="r2"/>'
                "</sheets></workbook>"
            ),
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            (
                '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="r2" Target="worksheets/sheet2.xml"/></Relationships>'
            ),
        )
        for number in (1, 2):
            archive.writestr(
                f"xl/worksheets/sheet{number}.xml",
                (
                    '<worksheet><sheetData><row r="1"><c r="A1" t="inlineStr">'
                    '<is><t>amount</t></is></c></row><row r="5">'
                    f'<c r="A5"><v>{number}</v></c></row></sheetData></worksheet>'
                ),
            )
    with pytest.raises(ValueError, match="specify a sheet"):
        table_pilot._xlsx(multi.getvalue())
    assert table_pilot._xlsx(multi.getvalue(), "West")[1] == [{"number": 5, "cells": ["2"]}]


def test_sklearn_iris_metadata_is_not_a_header():
    header, rows = table_pilot._delimited(
        "150,4,setosa,versicolor,virginica\n5.1,3.5,1.4,0.2,0\n", ".csv"
    )
    assert header == ["sepal length", "sepal width", "petal length", "petal width", "target"]
    assert rows == [{"number": 2, "cells": ["5.1", "3.5", "1.4", "0.2", "0"]}]


def test_missing_worker_value_is_refused(monkeypatch):
    from types import SimpleNamespace

    table = {"columns": ["amount"], "rows": [{"number": 2, "cells": ["3"]}]}
    monkeypatch.setattr(table_pilot, "_actor", lambda: "owner")
    monkeypatch.setattr(table_pilot, "_projection", lambda *args: table)
    monkeypatch.setattr(table_pilot, "_worker", lambda payload: {"operation": "sum", "rows": [2]})
    config = SimpleNamespace(knowledge_base_id="kb", knowledge_base_alias="kb")
    context = SimpleNamespace(knowledge_base=lambda kb: "kb", config=config)
    with pytest.raises(ValueError, match="invalid table worker result"):
        table_pilot.query(context, "kb", "source", "facts.csv", question="sum amount")


def test_lineage_exposes_authorized_row_values():
    table = {"rows": [{"number": 2, "cells": ["east", "3"]}]}
    saved = {"sheet": None, "columns": ["region", "amount"], "rows": [2], "operation": {}}
    assert table_pilot._lineage(saved, table)[0]["cells"] == [
        {"column": 1, "name": "region", "value": "east"},
        {"column": 2, "name": "amount", "value": "3"},
    ]


def test_absent_table_worker_is_actionable(monkeypatch, tmp_path):
    monkeypatch.setenv("PHEASANT_TABLE_SOCKET", str(tmp_path / "absent.sock"))
    with pytest.raises(ValueError, match="worker is unavailable.*shared socket"):
        table_pilot._worker({})


@pytest.mark.parametrize(
    ("values", "expected", "count"),
    [
        (["-0.000000001", "0.1", "", None], "0.099999999", "2"),
        (["", None], None, "0"),
        (["99999999999999999999", "1"], "100000000000000000000.000000000", "2"),
    ],
)
def test_worker_exact_decimal_and_blank_cells(values, expected, count):
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    worker = Path(__file__).parents[1] / "table-worker" / "calculate.cjs"
    payload = {
        "op": "avg",
        "column": 0,
        "width": 1,
        "rows": [{"number": i, "cells": [v]} for i, v in enumerate(values, 2)],
    }
    result = subprocess.run(
        ["node", str(worker)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    response = json.loads(result.stdout)
    assert response["value"] == expected
    assert response["numeric_count"] == count
