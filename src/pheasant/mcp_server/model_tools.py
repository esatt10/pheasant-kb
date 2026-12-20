from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class ModelTools:
    services: Any

    def get_model_routing(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import model_routing

        return model_routing.describe(self.services)

    def configure_model_routing(self, knowledge_base: str, configuration: dict) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import model_routing

        return model_routing.save(self.services, configuration)

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def list_models(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import models

        return models.describe(self.services)

    def select_embedding_model(self, knowledge_base: str, embedding: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import models

        return models.select_embedding(self.services, embedding)

    def get_usage(self, knowledge_base: str, days: int = 30) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import usage

        return usage.describe(self.services, days=days)

    def get_model_prices(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import model_prices

        return model_prices.describe(self.services)

    def set_model_prices(self, knowledge_base: str, prices: dict) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import model_prices

        return model_prices.update(self.services, {"prices": prices})

    def export_usage(self, knowledge_base: str, days: int = 30, format: str = "csv") -> dict:  # noqa: A002
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import usage_export

        return usage_export.export_usage(self.services, days=days, format=format)

    def export_usage_traces(  # noqa: PLR0913 - one argument per filter, as on HTTP
        self,
        knowledge_base: str,
        days: int = 7,
        person: str | None = None,
        organization: str | None = None,
        model: str | None = None,
        session: str | None = None,
        calls: str = "questions",
        match: str | None = None,
        offset: int = 0,
        **filters: Any,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import usage_export

        return usage_export.export_traces(
            self.services,
            days=days,
            principal=person,
            organization=organization,
            model=model,
            session_key=session,
            calls=calls,
            match=match,
            offset=offset,
            **{key: value for key, value in filters.items() if value not in (None, "")},
        )

    def set_default_models(
        self, knowledge_base: str, chat: str | None = None, decision: str | None = None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import models

        changes: dict = {}
        if chat is not None:
            changes["chat"] = None if chat == "deployment" else chat
        if decision is not None:
            changes["decision"] = None if decision == "deployment" else decision
        return models.set_defaults(self.services, changes)

    def list_usage_sessions(
        self,
        knowledge_base: str,
        days: int = 7,
        person: str | None = None,
        organization: str | None = None,
        model: str | None = None,
        calls: str = "questions",
        match: str | None = None,
        modality: str | None = None,
        operation: str | None = None,
        client: str | None = None,
        token: str | None = None,
        kind: str | None = None,
        job: str | None = None,
        before: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import usage_traces

        return usage_traces.sessions(
            self.services,
            days=days,
            before=before,
            principal=person,
            organization=organization,
            model=model,
            calls=calls,
            match=match,
            modality=modality,
            operation=operation,
            client=client,
            token=token,
            kind=kind,
            job=job,
        )

    def get_usage_session(
        self,
        knowledge_base: str,
        session: str | None = None,
        days: int = 7,
        calls: str = "questions",
        match: str | None = None,
        modality: str | None = None,
        operation: str | None = None,
        client: str | None = None,
        token: str | None = None,
        kind: str | None = None,
        job: str | None = None,
        after: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import usage_traces

        return usage_traces.session(
            self.services,
            session,
            days=days,
            after=after,
            calls=calls,
            match=match,
            modality=modality,
            operation=operation,
            client=client,
            token=token,
            kind=kind,
            job=job,
        )


def register_model_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["get_model_routing"])
    @anticipated
    def get_model_routing(knowledge_base: str) -> dict:
        return tools.get_model_routing(knowledge_base)

    @mcp.tool(description=TOOLS["configure_model_routing"])
    @anticipated
    def configure_model_routing(knowledge_base: str, configuration: dict) -> dict:
        return tools.configure_model_routing(knowledge_base, configuration)

    @mcp.tool(description=TOOLS["list_models"])
    @anticipated
    def list_models(knowledge_base: str) -> dict:
        return tools.list_models(knowledge_base)

    @mcp.tool(description=TOOLS["select_embedding_model"])
    @anticipated
    def select_embedding_model(knowledge_base: str, embedding: str) -> dict:
        return tools.select_embedding_model(knowledge_base, embedding)

    @mcp.tool(description=TOOLS["get_usage"])
    @anticipated
    def get_usage(knowledge_base: str, days: int = 30) -> dict:
        return tools.get_usage(knowledge_base, days)

    @mcp.tool(description=TOOLS["get_model_prices"])
    @anticipated
    def get_model_prices(knowledge_base: str) -> dict:
        return tools.get_model_prices(knowledge_base)

    @mcp.tool(description=TOOLS["set_model_prices"])
    @anticipated
    def set_model_prices(knowledge_base: str, prices: dict) -> dict:
        return tools.set_model_prices(knowledge_base, prices)

    @mcp.tool(description=TOOLS["export_usage"])
    @anticipated
    def export_usage(knowledge_base: str, days: int = 30, format: str = "csv") -> dict:  # noqa: A002
        return tools.export_usage(knowledge_base, days, format)

    @mcp.tool(description=TOOLS["export_usage_traces"])
    @anticipated
    def export_usage_traces(  # noqa: PLR0913 - one argument per filter, as on HTTP
        knowledge_base: str,
        days: int = 7,
        person: str | None = None,
        organization: str | None = None,
        model: str | None = None,
        session: str | None = None,
        calls: str = "questions",
        match: str | None = None,
        offset: int = 0,
        modality: str | None = None,
        operation: str | None = None,
        client: str | None = None,
        token: str | None = None,
        kind: str | None = None,
        job: str | None = None,
    ) -> dict:
        return tools.export_usage_traces(
            knowledge_base,
            days,
            person,
            organization,
            model,
            session,
            calls,
            match,
            offset,
            modality=modality,
            operation=operation,
            client=client,
            token=token,
            kind=kind,
            job=job,
        )

    @mcp.tool(description=TOOLS["set_default_models"])
    @anticipated
    def set_default_models(
        knowledge_base: str, chat: str | None = None, decision: str | None = None
    ) -> dict:
        return tools.set_default_models(knowledge_base, chat, decision)

    @mcp.tool(description=TOOLS["list_usage_sessions"])
    @anticipated
    def list_usage_sessions(
        knowledge_base: str,
        days: int = 7,
        person: str | None = None,
        organization: str | None = None,
        model: str | None = None,
        calls: str = "questions",
        match: str | None = None,
        modality: str | None = None,
        operation: str | None = None,
        client: str | None = None,
        token: str | None = None,
        kind: str | None = None,
        job: str | None = None,
        before: str | None = None,
    ) -> dict:
        return tools.list_usage_sessions(
            knowledge_base,
            days,
            person,
            organization,
            model,
            calls,
            match,
            modality,
            operation,
            client,
            token,
            kind,
            job,
            before,
        )

    @mcp.tool(description=TOOLS["get_usage_session"])
    @anticipated
    def get_usage_session(
        knowledge_base: str,
        session: str | None = None,
        days: int = 7,
        calls: str = "questions",
        match: str | None = None,
        modality: str | None = None,
        operation: str | None = None,
        client: str | None = None,
        token: str | None = None,
        kind: str | None = None,
        job: str | None = None,
        after: str | None = None,
    ) -> dict:
        return tools.get_usage_session(
            knowledge_base,
            session,
            days,
            calls,
            match,
            modality,
            operation,
            client,
            token,
            kind,
            job,
            after,
        )
