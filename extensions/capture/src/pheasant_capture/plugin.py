from pheasant.extensions import (
    ChatCommand,
    Command,
    Extension,
    SearchFilter,
    Skill,
    SourceContribution,
)
from pheasant_capture.permissions import AGENT_TOOLS, HTTP, MCP
from pheasant_capture.schema import MIGRATIONS, PRIVATE_TABLES
from pheasant_capture.upkeep import UPKEEP

UI_ROUTES = (
    "/captures",
    "/trail",
    "/agent-research",
    "/ai-history",
    "/ai-history/channels",
    "/ai-history/topics",
    "/ai-history/products",
    "/ai-history/patterns",
)


class OwnerAgent:
    def serves(self, context, endpoint):
        from pheasant_capture.ai_history import agent_address

        return agent_address.serves(context, endpoint)

    def structured(self, message):
        from pheasant_capture.ai_history import agent_address

        return agent_address.structured(message)

    def refusal(self, message):
        from pheasant_capture.ai_history import agent_address

        return agent_address.refusal(message)

    def read(self, context, asked):
        from pheasant_capture.ai_history import agent_address

        return agent_address.read(context, asked)


def history_question(context, text):
    from pheasant_capture.ai_history.command import redirect

    return redirect(context, text)


def history_command(context, request):
    from pheasant_capture.ai_history.command import run

    return run(context, request)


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


def brief(context, request):
    from pheasant.security.authorization import allowed
    from pheasant_capture import agent_log

    if not allowed("knowledge.use"):
        return
    found = agent_log.prior_searches(context, str(request.task)[:400], days=7, limit=5)
    for search in found["searches"][:3]:
        pages = [str(result.get("url")) for result in search["results"][:3] if result.get("url")]
        if search.get("query") and pages:
            yield {
                "section": "Already searched",
                "type": "search",
                "id": str(search.get("event_id") or search["query"]),
                "text": f"“{search['query']}” found {', '.join(pages)}",
                "why": "one of your agents searched for it in the last 7 days",
            }


def hit_annotations(context, hits):
    from pheasant_capture.highlights import annotate
    from pheasant_capture.trail import annotate as annotate_trail

    annotate(context, hits)
    annotate_trail(context, hits)


def trail_arm(context, query, limit):
    from pheasant_capture.trail import search_arm

    return search_arm(context, query, limit)


def background(context):
    from pheasant_capture.rescue import RescueBeat

    if not getattr(context, "indexes_locally", False):
        return None
    return RescueBeat(context.engine.state, context.config.knowledge_base_id)


def make_history_connector(source, state):
    from pheasant_capture.ai_history.connector import connector

    return connector(source, state)


SEARCH_FILTERS = (
    SearchFilter("channel", str | None),
    SearchFilter("topic", str | None),
    SearchFilter("voices", list[str] | None),
    SearchFilter("since", str | None),
    SearchFilter("until", str | None),
)


def search_within(context, given):
    from pheasant_capture.ai_history.scope import within

    return within(context, given)


def passage_labels(state, hits):
    from pheasant_capture.ai_history.scope import label

    label(state, hits)


AI_HISTORY = SourceContribution(
    type="ai_history",
    label="AI history",
    description="Your conversations with AI products, one line at a time.",
    connector=make_history_connector,
    registration_help="Switch a product on under Captures and research, AI history, Products.",
)


def extension() -> Extension:
    from pheasant_capture.chat_actions import ACTIONS, PERSON_ONLY
    from pheasant_capture.page import TABS

    return Extension(
        id="capture",
        api_version=1,
        register_http=register_http,
        http_permissions=HTTP,
        register_mcp=register_mcp,
        mcp_permissions=MCP,
        mcp_reads=(
            "get_context_channel",
            "get_capture_guide",
            "list_browser_jobs",
            "describe_browser_job",
            "list_captures",
            "get_capture",
            "list_trail",
            "prior_searches",
            "agent_searches",
        ),
        commands=(
            Command(
                "capture",
                "Capture pages and files into your knowledge base",
                configure_command,
                run_command,
            ),
        ),
        sources=(AI_HISTORY,),
        migrations=MIGRATIONS,
        ui_routes=UI_ROUTES,
        telemetry=telemetry,
        activity=activity,
        clear_activity=clear_activity,
        chat_actions=ACTIONS,
        page_tabs=TABS,
        person_only=PERSON_ONLY,
        mcp_profiles={"agent": AGENT_TOOLS, "work": ("log_agent_search",)},
        brief=brief,
        skills=(
            Skill("pheasant-capture", __package__, "skills/pheasant-capture/SKILL.md"),
            Skill("pheasant-research-log", __package__, "skills/pheasant-research-log/SKILL.md"),
        ),
        private_tables=PRIVATE_TABLES,
        hit_annotations=hit_annotations,
        search_arms={"trail": trail_arm},
        background=background,
        upkeep=UPKEEP,
        search_filters=SEARCH_FILTERS,
        search_within=search_within,
        passage_labels=passage_labels,
        owner_agent=OwnerAgent(),
        private_operations=("/ai-history", "ai_history", "get_context_channel"),
        chat_commands=(
            ChatCommand(
                "history",
                "Search your conversations with AI products, private to you",
                "@history what did I decide about the parser?",
                history_command,
                private=True,
                redirect=history_question,
            ),
        ),
    )
