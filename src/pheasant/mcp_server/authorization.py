from __future__ import annotations

import functools
import inspect
from typing import Any

from pheasant.extensions import extension_permissions
from pheasant.persistence.workspace_scope import is_company_caller
from pheasant.security.authorization import allowed, require_permission, scoped_principal
from pheasant.security.operations import for_region_only, require_operator_reach
from pheasant.security.permissions import MCP_PERMISSIONS


def authorized(fn):
    signature = inspect.signature(fn)
    has_principal = "principal" in signature.parameters
    permission = extension_permissions("mcp", MCP_PERMISSIONS).get(fn.__name__, "unclassified")

    @functools.wraps(fn)
    def invoke(*args, **kwargs):
        require_permission(permission)
        require_operator_reach("mcp", fn.__name__)
        if has_principal:
            bound = signature.bind_partial(*args, **kwargs)
            principal, groups = scoped_principal(
                bound.arguments.get("principal"), bound.arguments.get("principal_groups")
            )
            bound.arguments["principal"] = principal
            if "principal_groups" in signature.parameters:
                bound.arguments["principal_groups"] = groups
            args, kwargs = bound.args, bound.kwargs
        return fn(*args, **kwargs)

    return invoke


def list_only_callable_tools(mcp: Any) -> None:
    every_tool = mcp.list_tools
    permissions = extension_permissions("mcp", MCP_PERMISSIONS)

    async def list_tools() -> list[Any]:
        return [
            tool
            for tool in await every_tool()
            if allowed(permissions.get(tool.name, "unclassified"))
            and not (is_company_caller() and for_region_only("mcp", tool.name))
        ]

    mcp.list_tools = list_tools
