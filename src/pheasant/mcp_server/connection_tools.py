from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class ConnectionTools:
    services: Any
    config: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def _connected(self, name: str | None) -> str | None:
        if not name:
            return None
        from pheasant.connections import vault
        from pheasant.services.errors import ConnectionNotFound

        row = vault.get(self.services.state, name)
        if row is None or row.status != "connected":
            raise ConnectionNotFound(name)
        return name

    def list_connections(self) -> dict:
        from pheasant.services import connections

        return connections.list_connections(self.services)

    def connect_service(  # noqa: PLR0913 - one argument per field
        self,
        provider: str,
        fields: dict[str, str] | None = None,
        name: str | None = None,
        method: str | None = None,
        verify: bool = True,
        actor: str = "mcp",
    ) -> dict:
        from pheasant.services import connections

        return connections.connect(
            self.services,
            connections.ConnectRequest(
                provider=provider,
                fields=dict(fields or {}),
                name=name,
                method=method,
                verify=verify,
                actor=actor,
                transport="mcp",
            ),
        )

    def start_service_sign_in(
        self,
        provider: str = "google_drive",
        name: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
    ) -> dict:
        from pheasant.services import connections

        settings = self.config.security.connections
        public = settings.public_url or getattr(self.config.security.entra, "public_url", None)
        return connections.start_sign_in(
            self.services,
            connections.SignInRequest(
                provider=provider,
                name=name,
                client_id=client_id,
                client_secret=client_secret,
                public_url=str(public or ""),
                actor="mcp",
            ),
        )

    def test_connection(self, name: str) -> dict:
        from pheasant.services import connections

        return connections.check(self.services, name)

    def remove_connection(self, name: str, force: bool = False) -> dict:
        from pheasant.services import connections

        return connections.remove(self.services, name, force=force)

    def add_source(  # noqa: PLR0913 - one argument per field
        self,
        knowledge_base: str,
        target: str = "",
        connection: str | None = None,
        name: str | None = None,
        split: bool = False,
        taxonomy: bool = False,
        sync_now: bool = True,
        targets: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services.quick_add import AddTargetRequest, add_many, add_targets

        adding = AddTargetRequest(
            target=target,
            name=name,
            split=split,
            taxonomy=taxonomy,
            connection=connection,
            actor="mcp",
            transport="mcp",
        )
        if targets:
            private = bool(self.config.security.allow_agent_private_urls)
            result = add_many(self.services, adding, targets, allow_private=private)
        else:
            result = add_targets(self.services, adding)
        syncs = []
        indexing = self.services.indexing
        if sync_now and indexing is not None:
            syncs = [indexing.start_sync(entry["name"]) for entry in result["sources"]]
        return {**result, "syncs": syncs}


def register_connection_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["list_connections"])
    @anticipated
    def list_connections() -> dict:
        return tools.list_connections()

    @mcp.tool(description=TOOLS["connect_service"])
    @anticipated
    def connect_service(
        provider: str,
        fields: dict[str, str] | None = None,
        name: str | None = None,
        method: str | None = None,
        verify: bool = True,
    ) -> dict:
        return tools.connect_service(provider, fields, name, method, verify)

    @mcp.tool(description=TOOLS["start_service_sign_in"])
    @anticipated
    def start_service_sign_in(
        provider: str = "google_drive",
        name: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
    ) -> dict:
        return tools.start_service_sign_in(provider, name, client_id, client_secret)

    @mcp.tool(description=TOOLS["test_connection"])
    @anticipated
    def test_connection(name: str) -> dict:
        return tools.test_connection(name)

    @mcp.tool(description=TOOLS["remove_connection"])
    @anticipated
    def remove_connection(name: str, force: bool = False) -> dict:
        return tools.remove_connection(name, force)

    @mcp.tool(description=TOOLS["add_source"])
    @anticipated
    def add_source(
        knowledge_base: str,
        target: str = "",
        connection: str | None = None,
        name: str | None = None,
        split: bool = False,
        taxonomy: bool = False,
        sync_now: bool = True,
        targets: list[str] | None = None,
    ) -> dict:
        return tools.add_source(
            knowledge_base, target, connection, name, split, taxonomy, sync_now, targets
        )
