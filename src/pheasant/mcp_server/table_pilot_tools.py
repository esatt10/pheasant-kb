"""MCP table tools backed by the same authorized table service."""

from pheasant.services import table_pilot


def register_table_pilot_tools(mcp, tools, anticipated):
    @mcp.tool()
    @anticipated
    def list_tables(knowledge_base: str):
        return table_pilot.list_tables(tools.services, knowledge_base)

    @mcp.tool()
    @anticipated
    def describe_table(knowledge_base: str, source: str, path: str, sheet: str = ""):
        return table_pilot.describe(tools.services, knowledge_base, source, path, sheet or None)

    @mcp.tool()
    @anticipated
    def query_table(
        knowledge_base: str,
        source: str,
        path: str,
        sql: str = "",
        question: str = "",
        sheet: str = "",
    ):
        return table_pilot.query(
            tools.services,
            knowledge_base,
            source,
            path,
            sql=sql or None,
            question=question or None,
            sheet=sheet or None,
        )

    @mcp.tool()
    @anticipated
    def ask_table(knowledge_base: str, source: str, path: str, question: str, sheet: str = ""):
        return table_pilot.query(
            tools.services, knowledge_base, source, path, question=question, sheet=sheet or None
        )

    @mcp.tool()
    @anticipated
    def get_table_receipt(receipt_id: str):
        return table_pilot.receipt(tools.services, receipt_id)
