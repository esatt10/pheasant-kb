from pheasant.extensions import Extension

ROLES = frozenset({"all", "api"})


def background(context):
    agents = context.config.agents
    if context.role not in ROLES or not (agents.enabled or agents.schedules_enabled):
        return None
    from pheasant_always_on.service import AgentService

    return AgentService(context.engine)


def extension() -> Extension:
    return Extension(
        id="always-on",
        api_version=1,
        ui_routes=("/agent",),
        background=background,
    )
