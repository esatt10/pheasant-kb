HTTP = {
    ("POST", "/captures"): "knowledge.use",
    ("GET", "/captures"): "knowledge.use",
    ("GET", "/captures/{capture_id}"): "knowledge.use",
    ("PATCH", "/captures/{capture_id}"): "knowledge.use",
    ("DELETE", "/captures/{capture_id}"): "knowledge.use",
}

MCP = {
    "capture_page": "knowledge.use",
    "list_captures": "knowledge.use",
    "get_capture": "knowledge.use",
    "add_page": "knowledge.use",
}

AGENT_TOOLS = ("capture_page", "list_captures", "get_capture", "add_page")
