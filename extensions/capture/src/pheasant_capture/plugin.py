from pheasant.extensions import Command, Extension, Skill
from pheasant_capture.permissions import AGENT_TOOLS, HTTP, MCP
from pheasant_capture.schema import MIGRATIONS, PRIVATE_TABLES

UI_ROUTES = ("/captures", "/trail", "/agent-research")


def register_http(app, services):
    from pheasant_capture.http import register_capture_routes

    register_capture_routes(app, services=services)


def register_mcp(server, tools, anticipated):
    from pheasant_capture.mcp import register_capture_tools

    register_capture_tools(server, tools, anticipated)


def telemetry(services, window_hours):
    from pheasant_capture.service import telemetry as summary

    return summary(services, window_hours)


def activity(services, knowledge_base, limit):
    from pheasant_capture.browser_pages import activity as jobs
    from pheasant_capture.service import activity as recent

    return jobs(services, knowledge_base, limit) + recent(services, knowledge_base, limit)


def clear_activity(services, knowledge_base, item_id):
    from pheasant_capture.browser_pages import clear_activity as clear

    return clear(services, knowledge_base, item_id)


def configure_command(parser):
    from pheasant_capture.watch import configure

    configure(parser)


def run_command(args):
    from pheasant_capture.watch import run

    return run(args)


def hit_annotations(context, hits):
    from pheasant_capture.highlights import annotate
    from pheasant_capture.trail import annotate as annotate_trail

    annotate(context, hits)
    annotate_trail(context, hits)


def trail_arm(context, query, limit):
    from pheasant_capture.trail import search_arm

    return search_arm(context, query, limit)


class _Beats:
    def __init__(self, beats):
        self.beats = beats

    def start(self):
        for beat in self.beats:
            beat.start()

    def stop(self):
        for beat in self.beats:
            beat.stop()


def background(context):
    from pheasant_capture.rescue import RescueBeat
    from pheasant_capture.trail import background as beat

    trail = beat(context)
    if trail is None:
        return None
    rescue = RescueBeat(context.engine.state, context.config.knowledge_base_id)
    return _Beats([trail, rescue])


def extension() -> Extension:
    return Extension(
        id="capture",
        api_version=1,
        register_http=register_http,
        http_permissions=HTTP,
        register_mcp=register_mcp,
        mcp_permissions=MCP,
        commands=(
            Command(
                "capture",
                "Capture pages and files into your knowledge base",
                configure_command,
                run_command,
            ),
        ),
        migrations=MIGRATIONS,
        ui_routes=UI_ROUTES,
        telemetry=telemetry,
        activity=activity,
        clear_activity=clear_activity,
        mcp_profiles={"agent": AGENT_TOOLS},
        skills=(
            Skill("pheasant-capture", __package__, "skills/pheasant-capture/SKILL.md"),
            Skill("pheasant-research-log", __package__, "skills/pheasant-research-log/SKILL.md"),
        ),
        private_tables=PRIVATE_TABLES,
        hit_annotations=hit_annotations,
        search_arms={"trail": trail_arm},
        background=background,
    )
