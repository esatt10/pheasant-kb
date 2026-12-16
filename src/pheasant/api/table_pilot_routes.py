"""Opt-in table inspection and isolated calculation routes."""

from fastapi import HTTPException
from pydantic import BaseModel

from pheasant.services import table_pilot


class TableRequest(BaseModel):
    source: str
    path: str
    sheet: str | None = None
    knowledge_base: str | None = None
    sql: str | None = None
    question: str | None = None


def register_table_pilot_routes(app, *, services):
    def call(fn):
        try:
            return fn()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/tables")
    def tables(knowledge_base: str | None = None):
        return call(lambda: table_pilot.list_tables(services, knowledge_base))

    @app.post("/tables/describe")
    def describe(body: TableRequest):
        return call(
            lambda: table_pilot.describe(
                services, body.knowledge_base, body.source, body.path, body.sheet
            )
        )

    @app.post("/tables/query")
    def query(body: TableRequest):
        return call(
            lambda: table_pilot.query(
                services,
                body.knowledge_base,
                body.source,
                body.path,
                sql=body.sql,
                question=body.question,
                sheet=body.sheet,
            )
        )

    @app.post("/tables/ask")
    def ask(body: TableRequest):
        if body.sql or not body.question:
            raise HTTPException(status_code=400, detail="provide one unambiguous table question")
        return call(
            lambda: table_pilot.query(
                services,
                body.knowledge_base,
                body.source,
                body.path,
                question=body.question,
                sheet=body.sheet,
            )
        )

    @app.get("/tables/receipts/{receipt_id}")
    def receipt(receipt_id: str):
        return call(lambda: table_pilot.receipt(services, receipt_id))
