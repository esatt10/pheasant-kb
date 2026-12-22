# pheasant-capture

Saved pages, highlights and added pages for Pheasant. Every capture is one Markdown
document in the caller's knowledge base, submitted through the region's ingestion
path with a receipt. HTTP: `/captures`. MCP: `capture_page`, `list_captures`,
`get_capture`, `add_page` (agent profile and `/mcp/capture`). Local folders:
`pheasant capture watch <folder>`.

`GET /capture-guide` and MCP `get_capture_guide` say how one person can use
captures, trail and agent research in this region, from what they have set up.
In the web app all three are tabs of **Captures and research**.

Install beside the core package: `pip install -e ./extensions/capture`.
