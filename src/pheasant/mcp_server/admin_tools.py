from __future__ import annotations

from typing import Any

from pheasant.security.identity import effective_principal
from pheasant.services import admin_needs
from pheasant.services import admin_settings as listed
from pheasant.services.errors import InvalidRequest

DOES = (
    "Admin settings. action: find (query: common words), set (name, value; locked holds a "
    "session default), reset (name), needs (what waits for an Admin)."
)


def register(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=DOES)
    @anticipated
    def admin_settings(
        action: str = "find",
        query: str = "",
        name: str = "",
        value: Any = None,
        locked: bool | None = None,
    ) -> dict:
        services = tools.services
        if action == "find":
            return listed.describe(services, query)
        if action == "needs":
            return admin_needs.needs(services)
        if action not in ("set", "reset"):
            raise InvalidRequest("action is find, set, reset or needs")
        given = {} if action == "set" and value is None else {"value": value}
        return listed.change(
            services, name, locked=locked, actor=effective_principal(None), **given
        )
