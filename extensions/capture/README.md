# pheasant-capture

Saved pages, highlights and added pages for Pheasant. Every capture is one Markdown
document in the caller's knowledge base, submitted through the region's ingestion
path with a receipt. HTTP: `/captures`. MCP: `capture_page`, `list_captures`,
`get_capture`, `add_page` (agent profile and `/mcp/capture`). Local folders:
`pheasant capture watch <folder>`.

Install beside the core package: `pip install -e ./extensions/capture`.
