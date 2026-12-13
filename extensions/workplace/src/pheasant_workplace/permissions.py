"""Workplace privileges on the shared HTTP and MCP surfaces.

The two webhooks are ``public_paths``: the front door asks them no bearer
token, because Slack and the Bot Framework prove themselves with a signature
the route checks before reading anything. Each message is then answered as
the linked person, with that person's own grants. Binding a channel to a
knowledge base and its sources, and the region's chat settings, are
``settings.manage``. Linking one's own chat account and choosing where one's
own notices go are ``knowledge.use``; seeing everyone's links is checked in
the service (``security.manage``).
"""

SLACK_EVENTS = "/workplace/slack/events"
TEAMS_MESSAGES = "/workplace/teams/messages"
PUBLIC = (SLACK_EVENTS, TEAMS_MESSAGES)

HTTP = {
    ("POST", SLACK_EVENTS): "knowledge.use",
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
