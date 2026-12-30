from __future__ import annotations

from enum import StrEnum
from typing import Any


class Surface(StrEnum):
    UI = "ui"
    API = "api"
    MCP = "mcp"
    CLI = "cli"
    A2A = "a2a"
    INTERNAL = "internal"
    GTM = "gtm"
    INDEXING = "indexing"
    WATCHES = "watches"
    SLACK = "slack"
    TEAMS = "teams"


SURFACES: tuple[str, ...] = tuple(surface.value for surface in Surface)

UNATTRIBUTED = "unattributed"

LABELS: dict[str, str] = {
    "ui": "Web app",
    "api": "HTTP API",
    "mcp": "Agents (MCP)",
    "cli": "Command line",
    "a2a": "Agent to agent",
    "internal": "Internal",
    "gtm": "GTM extension",
    "indexing": "Indexing",
    "watches": "Watched questions",
    "slack": "Slack",
    "teams": "Microsoft Teams",
    UNATTRIBUTED: "Unattributed",
}

MAX_DECLARED = 32

_BROWSER_METHODS = frozenset({"entra_sso"})
_MACHINE_METHODS = frozenset({"mcp_oauth", "extension_oauth", "service_token", "managed_identity"})

INTERNAL_PREFIX = "/internal/"


def parse(value: Any) -> Surface | None:
    try:
        return Surface(str(value or "").strip().lower())
    except ValueError:
        return None


def declared(value: Any) -> str:
    return str(value or "").strip()[:MAX_DECLARED]


def is_browser(headers: Any, auth_method: str | None) -> bool:
    if auth_method in _MACHINE_METHODS:
        return False
    if auth_method in _BROWSER_METHODS:
        return True
    try:
        return bool(headers.get("sec-fetch-mode"))
    except Exception:  # noqa: BLE001 - a header bag that cannot be read is not a browser
        return False


def resolve_http(
    path: str, headers: Any, auth_method: str | None = None
) -> tuple[Surface, str | None]:
    raw = ""
    try:
        raw = str(headers.get("x-pheasant-modality") or "")
    except Exception:  # noqa: BLE001
        raw = ""
    claimed = parse(raw)
    if path.startswith(INTERNAL_PREFIX) or path.startswith("/api" + INTERNAL_PREFIX):
        surface = Surface.INTERNAL
    elif path == "/mcp" or path.startswith("/mcp/"):
        surface = Surface.CLI if claimed is Surface.CLI else Surface.MCP
    elif path == "/a2a" or path.startswith("/a2a/"):
        surface = Surface.A2A
    elif claimed is Surface.UI:
        surface = Surface.UI if is_browser(headers, auth_method) else Surface.API
    elif claimed is not None and claimed is not Surface.INTERNAL:
        surface = claimed
    else:
        surface = Surface.API
    mismatch = raw and (claimed is None or claimed is not surface)
    return surface, (declared(raw) if mismatch else None)


def user_agent_class(user_agent: Any) -> str:
    agent = str(user_agent or "").lower()
    if not agent:
        return "other"
    if agent.startswith(("curl/", "wget/", "httpie/")):
        return "curl"
    if "mozilla/" in agent:
        return "browser"
    if agent.startswith(
        (
            "python-",
            "python/",
            "httpx",
            "aiohttp",
            "node",
            "axios",
            "go-http-client",
            "okhttp",
            "java/",
            "mcp",
            "openai",
            "anthropic",
            "testclient",
            "pheasant",
        )
    ):
        return "sdk"
    return "other"


COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "pheasant_interaction_polls_total",
        "Reads a page repeats on a timer, by route and status: every one is "
        "counted, and only a change or one per poll_sample_seconds per caller "
        "becomes a ledger row (observability.interactions.polls).",
        ("route", "status"),
    ),
    (
        "pheasant_interaction_late_annotation_total",
        "Writes refused because their row was already handed to the buffer: "
        "work that outlived its call without a row of its own. Should stay 0.",
        (),
    ),
    (
        "pheasant_usage_unattributed_total",
        "Metered operations and model calls with no surface named (channel "
        "'unattributed'), by kind: a thread started without its caller's "
        "context. Should stay 0.",
        ("kind",),
    ),
)


def register_counters(registry: Any) -> None:
    for name, text, labels in COUNTERS:
        registry.counter(name, text, labels)
