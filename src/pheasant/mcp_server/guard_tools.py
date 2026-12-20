"""The sensitive content guard over MCP.

A mixin plus a registration function, like ``answer_tools.py``. Each tool is
an adapter over the operation behind its HTTP route in `api/guard_routes.py`:
``set_guard_policy`` (``GET``/``PUT /guard/policy``: it reads when given no
changes, like ``configure_answer_reuse``), ``list_sensitive_findings``
(``GET /guard/findings``), ``resolve_finding`` (``POST
/guard/findings/resolve``: release, dismiss or erase) and
``scan_for_sensitive_content`` (``POST /guard/scan``), all in
`services.content_guard`. Four tools, not six: every client is sent every
definition (`tests/test_mcp_catalog_budget.py`).
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class GuardTools:
    """``services.content_guard`` adapters."""

    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def get_guard_policy(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import content_guard

        return content_guard.describe_policy(self.services, knowledge_base)

    def set_guard_policy(
        self,
        knowledge_base: str,
        changes: dict[str, Any] | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import content_guard
        from pheasant.services.artifacts import owner

        if not changes:
            return content_guard.describe_policy(self.services, knowledge_base)
        return content_guard.update_policy(
            self.services, dict(changes or {}), owner(principal), knowledge_base
        )

    def list_sensitive_findings(
        self,
        knowledge_base: str,
        source_name: str | None = None,
        category: str | None = None,
        severity: str | None = None,
        status: str = "open",
        exception: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import content_guard

        return content_guard.list_findings(
            self.services,
            knowledge_base=knowledge_base,
            source_name=source_name,
            category=category,
            severity=severity,
            status=status,
            exception=exception,
            limit=limit,
            offset=offset,
        )

    def resolve_finding(
        self,
        knowledge_base: str,
        source_name: str,
        path: str,
        action: str,
        note: str | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import content_guard
        from pheasant.services.artifacts import owner

        return content_guard.resolve(
            self.services,
            source_name=source_name,
            relative_path=path,
            action=action,
            knowledge_base=knowledge_base,
            note=note,
            actor=owner(principal),
        )

    def scan_for_sensitive_content(
        self,
        knowledge_base: str,
        source_name: str | None = None,
        offset: int = 0,
        limit: int = 500,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import content_guard

        return content_guard.scan_indexed(
            self.services,
            knowledge_base=knowledge_base,
            source_name=source_name,
            offset=offset,
            limit=limit,
        )


def register_guard_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["set_guard_policy"])
    @anticipated
    def set_guard_policy(
        knowledge_base: str, changes: dict[str, Any] | None = None, principal: str | None = None
    ) -> dict:
        """Read (no changes) or set the sensitive content guard (Admin). changes:
        enabled, actions ({secrets|identifiers|contact|personal|custom:
        mask|hold|block|allow}; secrets and identifiers never allow),
        custom_patterns ([regex]), disabled (detector names),
        business_contact_exception (GTM, workspace only), scope. Audited."""
        return tools.set_guard_policy(knowledge_base, changes, principal)

    @mcp.tool(description=TOOLS["list_sensitive_findings"])
    @anticipated
    def list_sensitive_findings(
        knowledge_base: str,
        source_name: str | None = None,
        category: str | None = None,
        status: str = "open",
        exception: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Documents the guard flagged: detectors, lines, outcome (masked, held,
        blocked, kept under the GTM exception), never the values. status: open,
        released, dismissed, erased or all."""
        return tools.list_sensitive_findings(
            knowledge_base, source_name, category, None, status, exception, limit, offset
        )

    @mcp.tool(description=TOOLS["resolve_finding"])
    @anticipated
    def resolve_finding(
        knowledge_base: str,
        source_name: str,
        path: str,
        action: str,
        note: str | None = None,
        principal: str | None = None,
    ) -> dict:
        """Decide a flagged document: release (index a held one, masked),
        dismiss, or erase (remove it and keep it out of every sync). Audited."""
        return tools.resolve_finding(knowledge_base, source_name, path, action, note, principal)

    @mcp.tool(description=TOOLS["scan_for_sensitive_content"])
    @anticipated
    def scan_for_sensitive_content(
        knowledge_base: str, source_name: str | None = None, offset: int = 0, limit: int = 500
    ) -> dict:
        """Record findings in documents indexed before the guard was on. Changes
        nothing; a full sync masks them. Pages by next_offset."""
        return tools.scan_for_sensitive_content(knowledge_base, source_name, offset, limit)
