SLACK_EVENTS = "/workplace/slack/events"
SLACK_ACTIONS = "/workplace/slack/actions"
TEAMS_MESSAGES = "/workplace/teams/messages"
PUBLIC = (SLACK_EVENTS, SLACK_ACTIONS, TEAMS_MESSAGES)

HTTP = {
    ("POST", SLACK_EVENTS): "knowledge.use",
    ("POST", SLACK_ACTIONS): "knowledge.use",
    ("POST", TEAMS_MESSAGES): "knowledge.use",
    ("GET", "/workplace/status"): "settings.manage",
    ("GET", "/workplace/settings"): "settings.manage",
    ("PUT", "/workplace/settings"): "settings.manage",
    ("GET", "/workplace/bindings"): "knowledge.use",
    ("PUT", "/workplace/bindings"): "settings.manage",
    ("DELETE", "/workplace/bindings"): "settings.manage",
    ("GET", "/workplace/links"): "knowledge.use",
    ("DELETE", "/workplace/links"): "knowledge.use",
    ("GET", "/workplace/links/code"): "knowledge.use",
    ("POST", "/workplace/links/claim"): "knowledge.use",
    ("GET", "/workplace/delivery"): "knowledge.use",
    ("PUT", "/workplace/delivery"): "knowledge.use",
}

MCP = {
    "list_workplace_bindings": "knowledge.use",
    "bind_workplace_channel": "settings.manage",
    "unbind_workplace_channel": "settings.manage",
    "set_notice_delivery": "knowledge.use",
}
