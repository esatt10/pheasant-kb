"""The workplace contribution to Pheasant's versioned extension API."""

from pheasant.extensions import Extension
from pheasant_workplace.permissions import HTTP, MCP, PUBLIC
from pheasant_workplace.schema import MIGRATIONS

#: Roles that send notices. An indexer or worker never does; replicas that
#: both send are kept to one message per notice by ``store.start_sending``.
DELIVERY_ROLES = frozenset({"all", "api"})


def register_http(app, services):
    from pheasant_workplace.http import register_workplace_routes

    register_workplace_routes(app, services=services)


def register_mcp(server, tools, anticipated):
    from pheasant_workplace.mcp import register_workplace_tools

    register_workplace_tools(server, tools, anticipated)


def background(context):
    if context.role not in DELIVERY_ROLES:
        return None
    from pheasant_workplace.delivery import DeliveryService

    return DeliveryService(context.engine)


def extension() -> Extension:
    return Extension(
        id="workplace",
        api_version=1,
        register_http=register_http,
        http_permissions=HTTP,
        register_mcp=register_mcp,
        mcp_permissions=MCP,
        migrations=MIGRATIONS,
        ui_routes=("/workplace",),
        public_paths=PUBLIC,
        background=background,
    )
