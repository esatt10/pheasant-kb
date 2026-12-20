from __future__ import annotations

from pheasant.readiness.probes import (
    ProbeContext,
    ProbeResult,
    probe,
)


@probe("service_identity")
def _service_identity(context: ProbeContext) -> ProbeResult:
    from pheasant.version import __version__

    kb_id = context.services.knowledge_base(None)
    generation = getattr(context.services.engine, "loaded_graph_generation", None)
    return ProbeResult(
        "service_identity",
        True,
        f"pheasant {__version__} serving {kb_id}",
        observed={
            "server_version": __version__,
            "knowledge_base": kb_id,
            "graph_generation": generation,
        },
    )


@probe("mcp_discovery")
def _mcp_discovery(context: ProbeContext) -> ProbeResult:
    from pheasant.readiness.contract import CAPABILITIES
    from pheasant.security.permissions import MCP_PERMISSIONS

    declared = sorted({tool for cap in CAPABILITIES for tool in cap.mcp_tools})
    missing = [name for name in declared if name not in MCP_PERMISSIONS]
    return ProbeResult(
        "mcp_discovery",
        not missing,
        (
            f"all {len(declared)} contracted tools exist on the facade"
            if not missing
            else f"contract names tools the facade does not have: {', '.join(missing)}"
        ),
        observed={"declared": len(declared), "missing": missing},
    )
