from pheasant.extensions import (
    Command,
    Corrector,
    Extension,
    Provenance,
    ReadyTask,
    Skill,
    SourceContribution,
    source_settings,
)
from pheasant_gtm.entity_seeds import entity_seeds
from pheasant_gtm.permissions import HTTP, MCP
from pheasant_gtm.render import page_renderer
from pheasant_gtm.schema import MIGRATIONS
from pheasant_gtm.upkeep import UPKEEP

SOURCE_TYPE = "gtm_research"
PROVENANCE = Provenance("gtm_evidence", "gtm-evidence")


def make_connector(source, state):
    from pheasant_gtm.connector import GTMConnector

    return GTMConnector(source, state)


def register_http(app, services):
    from pheasant_gtm.http import register_gtm_routes

    register_gtm_routes(app, services=services)


def register_mcp(server, tools, anticipated):
    from pheasant_gtm.mcp import register_gtm_tools

    register_gtm_tools(server, tools, anticipated)


def configure_command(parser):
    from pheasant_gtm.cli import register

    parser.add_argument("--config", "-c", default="pheasant.yaml")
    register(parser)


def run_command(args):
    from pheasant_gtm.cli import run

    return run(args)


GTM_SOURCE = SourceContribution(
    type=SOURCE_TYPE,
    label="GTM research",
    description="Curated company context from public evidence.",
    connector=make_connector,
    registration_help=(
        "Register GTM targets through POST /gtm/collections or register_gtm_collection."
    ),
    legacy_settings_key="gtm",
    provenance=PROVENANCE,
    public_sync_details=("gtm_catalog",),
)


def gtm_settings(data: dict) -> dict:
    return source_settings(data, GTM_SOURCE) or {}


def telemetry_summary(services, window_hours):
    from pheasant_gtm.telemetry import summary

    return summary(services, window_hours)


def background(context):
    from pheasant_gtm.research_service import background as research

    return research(context)


READY_TASKS = (
    ReadyTask(
        "What changed about my companies",
        "Every weekday at 8, tell me what changed about the companies we research",
        "New facts, news and roles since the last run, with their pages.",
    ),
    ReadyTask(
        "Companies hiring for a skill",
        "Every Monday at 8, list the companies whose open roles name a skill we sell to",
        "One line for each company, with the role that names the skill.",
    ),
)


def _about(context, knowledge_base, source, path):
    from pheasant_gtm import corrections

    return corrections.about(context, knowledge_base, source, path)


def _find(context, knowledge_base, text):
    from pheasant_gtm import corrections

    return corrections.find(context, knowledge_base, text)


def _check(context, knowledge_base, target, value):
    from pheasant_gtm import corrections

    return corrections.check(context, knowledge_base, target, value)


def _change(context, knowledge_base, target, value):
    from pheasant_gtm import corrections

    corrections.change(context, knowledge_base, target, value)


def extension() -> Extension:
    from pheasant_gtm.chat_actions import ACTIONS
    from pheasant_gtm.page import SETS, TAB

    return Extension(
        id="gtm",
        api_version=1,
        register_http=register_http,
        http_permissions=HTTP,
        register_mcp=register_mcp,
        mcp_permissions=MCP,
        mcp_reads=(
            "query_gtm_catalog",
            "list_gtm_playbooks",
            "get_gtm_technology_taxonomy",
            "list_gtm_technologies",
            "get_gtm_company",
            "get_gtm_catalog_activity",
            "describe_gtm_collection",
            "inspect_gtm_persistence",
            "get_gtm_run",
            "get_gtm_report",
            "gtm_telemetry",
        ),
        sources=(GTM_SOURCE,),
        commands=(
            Command(
                "gtm",
                "Research companies using public web evidence",
                configure_command,
                run_command,
            ),
        ),
        migrations=MIGRATIONS,
        ui_routes=("/gtm",),
        owns_sources=True,
        telemetry=telemetry_summary,
        mcp_profiles={"agent": ("query_gtm_catalog", "get_gtm_company", "get_gtm_report")},
        skills=(Skill("gtm-research", __package__, "skills/gtm-research/SKILL.md"),),
        background=background,
        upkeep=UPKEEP,
        entity_seeds=entity_seeds,
        page_renderer=page_renderer,
        ready_tasks=READY_TASKS,
        corrector=Corrector(_about, _find, _check, _change),
        chat_actions=ACTIONS,
        page_tabs=(TAB,),
        sets=SETS,
        person_only={
            "POST /gtm/catalogs/{source_name}/query": "It is a look, asked for like any question."
        },
    )
