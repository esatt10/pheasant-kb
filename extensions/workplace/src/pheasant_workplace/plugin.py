from pheasant.extensions import Extension
from pheasant_workplace.permissions import HTTP, MCP, PUBLIC
from pheasant_workplace.places import PLACES
from pheasant_workplace.schema import MIGRATIONS
from pheasant_workplace.upkeep import UPKEEP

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
    from pheasant_workplace.chat_actions import ACTIONS, PERSON_ONLY
    from pheasant_workplace.page import TAB

    return Extension(
        id="workplace",
        api_version=1,
        register_http=register_http,
        http_permissions=HTTP,
        register_mcp=register_mcp,
        mcp_permissions=MCP,
        mcp_reads=("list_workplace_bindings",),
        migrations=MIGRATIONS,
        ui_routes=("/workplace",),
        public_paths=PUBLIC,
        background=background,
        upkeep=UPKEEP,
        places=PLACES,
        chat_actions=ACTIONS,
        page_tabs=(TAB,),
        person_only=PERSON_ONLY,
    )
