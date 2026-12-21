HTTP = {
    ("POST", "/captures"): "knowledge.use",
    ("GET", "/captures"): "knowledge.use",
    ("GET", "/captures/{capture_id}"): "knowledge.use",
    ("PATCH", "/captures/{capture_id}"): "knowledge.use",
    ("DELETE", "/captures/{capture_id}"): "knowledge.use",
    ("POST", "/trail/events"): "knowledge.use",
    ("POST", "/trail/note"): "knowledge.use",
    ("GET", "/trail"): "knowledge.use",
    ("GET", "/trail/sessions"): "knowledge.use",
    ("GET", "/trail/settings"): "knowledge.use",
    ("PUT", "/trail/settings"): "knowledge.use",
    ("POST", "/trail/{event_id}/remove"): "knowledge.use",
    ("DELETE", "/trail"): "knowledge.use",
}

MCP = {
    "capture_page": "knowledge.use",
    "list_captures": "knowledge.use",
    "get_capture": "knowledge.use",
    "add_page": "knowledge.use",
    "trail_note": "knowledge.use",
    "list_trail": "knowledge.use",
    "remove_from_trail": "knowledge.use",
    "forget_trail": "knowledge.use",
    "trail_settings": "knowledge.use",
}

AGENT_TOOLS = (
    "capture_page",
    "list_captures",
    "get_capture",
    "add_page",
    "trail_note",
    "list_trail",
    "remove_from_trail",
    "forget_trail",
    "trail_settings",
)
