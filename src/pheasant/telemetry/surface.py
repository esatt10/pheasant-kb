"""Which surface a call arrived on: one vocabulary for the ledger, the meter,
artifacts and the Admin page.

Before this there were two. The interaction ledger's ``modality`` was
``ui | mcp | a2a | cli`` and guessed ``ui`` for anything it could not place,
so a script calling ``POST /search`` with a bearer token was recorded as a
person in the web app, and the tiers' own ``/internal`` hops were too. The
usage meter's channel was free text that only the answering service ever set,
so a search took whatever the thread last held. An artifact's channel quietly
turned anything unknown into ``api``, and the Admin page labelled ``api`` as
"Web app and HTTP API" while the web app metered itself as ``ui``. A total in
one place could not be traced to rows in the other.

Now one table, read everywhere:

========== ==========================================================
``ui``      the web app in a browser
``api``     any other HTTP caller: a script, CI, an integration
``mcp``     an MCP tool call, whatever the transport
``cli``     the ``pheasant`` command line
``a2a``     agent to agent
``internal`` one tier of a region calling another (``/internal/*``)
``harness`` the agentic runtime's own work
``gtm``     the GTM extension's own work
``indexing`` syncs, embedding, evaluation and tuning batches
``slack``   a question asked in Slack (the workplace extension)
``teams``   a question asked in Microsoft Teams (the workplace extension)
========== ==========================================================

A value nobody declared is never coerced silently: it is recorded as the
computed surface, and the raw claim is kept beside it as
``declared_modality`` so an operator can see who claimed what.

Nothing here is authenticated, exactly as ``principal`` and ``session`` are
not (``docs/observation-and-formation.md``, known limits). A browser is told
apart from a script by what a browser sends that a script does not: a
sign-in session, or the fetch metadata (``Sec-Fetch-Mode``) every current
browser attaches to a ``fetch()``. A script can forge either; that is the
same trust level every asserted field has.
"""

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
    HARNESS = "harness"
    GTM = "gtm"
    INDEXING = "indexing"
    WATCHES = "watches"
    SLACK = "slack"
    TEAMS = "teams"


SURFACES: tuple[str, ...] = tuple(surface.value for surface in Surface)

#: What the meter attributes a call to when nothing said which surface it was
#: on. Never a surface: a row here is a defect somewhere upstream (a thread
#: started without its caller's context), counted so it cannot hide.
UNATTRIBUTED = "unattributed"

#: How the Admin page names each one. ``api`` meant the web app *and* the HTTP
#: API before this vocabulary existed; rows written then keep that channel,
#: and the release note says so rather than rewriting history.
LABELS: dict[str, str] = {
    "ui": "Web app",
    "api": "HTTP API",
    "mcp": "Agents (MCP)",
    "cli": "Command line",
    "a2a": "Agent to agent",
    "internal": "Internal",
    "harness": "Agentic harness",
    "gtm": "GTM extension",
    "indexing": "Indexing",
    "watches": "Watched questions",
    "slack": "Slack",
    "teams": "Microsoft Teams",
    UNATTRIBUTED: "Unattributed",
}

#: The longest raw claim kept as ``declared_modality``.
MAX_DECLARED = 32

#: Credentials only a browser holds: the session issued after a sign-in.
_BROWSER_METHODS = frozenset({"entra_sso"})
#: Credentials that are never a browser, whatever a header says.
_MACHINE_METHODS = frozenset({"mcp_oauth", "service_token", "managed_identity"})

INTERNAL_PREFIX = "/internal/"


def parse(value: Any) -> Surface | None:
    """The surface ``value`` names, or ``None`` for anything else."""

    try:
        return Surface(str(value or "").strip().lower())
    except ValueError:
        return None


def declared(value: Any) -> str:
    """A raw claim, bounded, for ``attributes.declared_modality``."""

    return str(value or "").strip()[:MAX_DECLARED]


def is_browser(headers: Any, auth_method: str | None) -> bool:
    """Whether a request came from a browser page rather than a script.

    A sign-in session is a browser's by construction. Otherwise the fetch
    metadata every current browser sends with ``fetch()`` (``Sec-Fetch-Mode``)
    is what a page has and ``curl`` does not. A credential that only machines
    hold (an MCP client's OAuth token, a tier's service token) is never one.
    """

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
    """``(surface, declared claim or None)`` for one HTTP request.

    In order: a tier's own ``/internal/*`` route is ``internal`` whatever it
    claims; the ``/mcp`` mount is ``mcp``; a claim of ``ui`` is ``ui`` only from
    a browser; any other recognised claim stands; everything else is ``api``.
    The raw claim is returned whenever the surface is not what was claimed.
    """

    raw = ""
    try:
        raw = str(headers.get("x-pheasant-modality") or "")
    except Exception:  # noqa: BLE001
        raw = ""
    claimed = parse(raw)
    if path.startswith(INTERNAL_PREFIX) or path.startswith("/api" + INTERNAL_PREFIX):
        surface = Surface.INTERNAL
    elif path == "/mcp" or path.startswith("/mcp/"):
        surface = Surface.MCP
    elif claimed is Surface.UI:
        surface = Surface.UI if is_browser(headers, auth_method) else Surface.API
    elif claimed is not None and claimed is not Surface.INTERNAL:
        # `internal` is a property of the route, never of a claim: a script
        # must not be able to hide its calls among the tiers' own hops.
        surface = claimed
    else:
        surface = Surface.API
    mismatch = raw and (claimed is None or claimed is not surface)
    return surface, (declared(raw) if mismatch else None)


def user_agent_class(user_agent: Any) -> str:
    """``browser | sdk | curl | other`` from a ``User-Agent``; never the string itself."""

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


#: Traceability's own counters, registered by `metrics.register_default_metrics`:
#: each counts something that used to be silent.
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
    """Register `COUNTERS` (`metrics.register_default_metrics` calls this)."""
    for name, text, labels in COUNTERS:
        registry.counter(name, text, labels)
