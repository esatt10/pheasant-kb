"""The harness contribution to Pheasant's versioned extension API."""

from pheasant.extensions import ChatCommand, Command, Extension, Skill
from pheasant_harness.permissions import HTTP, MCP
from pheasant_harness.schema import MIGRATIONS


def register_http(app, services):
    from pheasant_harness.http import register_harness_routes

    register_harness_routes(app, services=services)


def register_mcp(server, tools, anticipated):
    from pheasant_harness.mcp import register_harness_tools

    register_harness_tools(server, tools, anticipated)


def configure_command(parser):
    from pheasant_harness.cli import register

    parser.add_argument("--config", "-c", default="pheasant.yaml")
    register(parser)


def run_command(args):
    from pheasant_harness.cli import run

    return run(args)


def run_chat_command(services, request):
    from pheasant_harness.chat import run_command

    return run_command(services, request)


def telemetry_summary(services, window_hours):
    from pheasant_harness.telemetry import summary

    return summary(services, window_hours)


def activity(services, knowledge_base, limit):
    from pheasant_harness.service import activity_items

    return activity_items(services, limit, knowledge_base)


def clear_activity(services, knowledge_base, run_id):
    from pheasant_harness.activity import dismiss
    from pheasant_harness.service import actor, is_operator

    return dismiss(services, knowledge_base, run_id, viewer=actor(), operator=is_operator())


def extension() -> Extension:
    return Extension(
        id="harness",
        api_version=1,
        register_http=register_http,
        http_permissions=HTTP,
        register_mcp=register_mcp,
        mcp_permissions=MCP,
        commands=(
            Command(
                "harness",
                "Agentic runtime: durable, verified, evidence-linked runs",
                configure_command,
                run_command,
            ),
        ),
        migrations=MIGRATIONS,
        ui_routes=("/harness",),
        telemetry=telemetry_summary,
        activity=activity,
        clear_activity=clear_activity,
        # What an agent on /mcp/agent needs to start a verified run, attach
        # what it works from, follow it without polling, answer what it asks
        # (input, an approval), stop it, and find what it made. Operator tools
        # (registry grants, effect resolution, sandboxes) stay on /mcp/harness.
        mcp_profiles={
            "agent": (
                "harness_contract",
                "harness_start_run",
                "harness_attach_files",
                "harness_run_status",
                "harness_run_events",
                "harness_wait_run",
                "harness_resume_run",
                "harness_decide_approval",
                "harness_cancel_run",
                "harness_run_outputs",
                "harness_get_artifact",
            )
        },
        skills=(Skill("pheasant-harness", __package__, "skills/pheasant-harness/SKILL.md"),),
        chat_commands=(
            ChatCommand(
                "harness",
                "Start a harness run from the chat: it reads what you have open (or this "
                "chat's sources), builds what you ask for, checks it, and keeps the result "
                "as an artifact. A code change opens the Harness page.",
                "@harness write a one-page onboarding brief for new on-call engineers",
                run_chat_command,
                aliases=("agent",),
            ),
        ),
    )
