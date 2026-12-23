from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class PackTools:
    services: Any
    jobs: Any

    def export_knowledge_base_pack(  # noqa: PLR0913 - one argument per option
        self,
        knowledge_base: str,
        preview: bool = True,
        recipients: list[str] | None = None,
        vectors: bool = True,
        onward: bool = False,
        licence: str | None = None,
        description: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        from pheasant.services import packs

        request = packs.ExportRequest(
            knowledge_base=knowledge_base,
            recipients=recipients or [],
            vectors=vectors,
            onward=onward,
            licence=licence,
            description=description,
            principal=principal,
            principal_groups=principal_groups,
        )
        if preview:
            return packs.preview(self.services, request)
        return packs.start_export(self.services, self.jobs, request)

    def inspect_pack(self, pack: str | None = None, content_base64: str | None = None) -> dict:
        from pheasant.services import pack_open

        return pack_open.inspect(self.services, pack, content_base64)

    def open_pack(
        self,
        pack: str,
        name: str | None = None,
        mode: str = "copy",
        visibility: str | None = None,
        again: bool = False,
    ) -> dict:
        from pheasant.services import pack_open

        return pack_open.open_pack(
            self.services,
            self.jobs,
            pack_open.OpenRequest(
                pack=pack, name=name, mode=mode, visibility=visibility, again=again
            ),
        )


def register_pack_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["export_knowledge_base_pack"])
    @anticipated
    def export_knowledge_base_pack(  # noqa: PLR0913 - one argument per option
        knowledge_base: str,
        preview: bool = True,
        recipients: list[str] | None = None,
        vectors: bool = True,
        onward: bool = False,
        licence: str | None = None,
        description: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        return tools.export_knowledge_base_pack(
            knowledge_base,
            preview,
            recipients,
            vectors,
            onward,
            licence,
            description,
            principal,
            principal_groups,
        )

    @mcp.tool(description=TOOLS["inspect_pack"])
    @anticipated
    def inspect_pack(pack: str | None = None, content_base64: str | None = None) -> dict:
        return tools.inspect_pack(pack, content_base64)

    @mcp.tool(description=TOOLS["open_pack"])
    @anticipated
    def open_pack(
        pack: str,
        name: str | None = None,
        mode: str = "copy",
        visibility: str | None = None,
        again: bool = False,
    ) -> dict:
        return tools.open_pack(pack, name, mode, visibility, again)
