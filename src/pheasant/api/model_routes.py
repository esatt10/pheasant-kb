"""The model catalog over HTTP: ``GET /models`` and ``PUT /models/embedding``,
and what the models were used for: ``GET /usage``.

One router per plane. Each handler calls `services.models`, which MCP
``list_models`` / ``select_embedding_model`` use too. Picking an answering
model is the ``model`` / ``decision_model`` fields of ``POST /assistant/chat``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from pydantic import BaseModel

from pheasant.services import models


class EmbeddingSelection(BaseModel):
    embedding: str


#: The usage drill-down's filters, read off the query string by name
#: (``services/usage_traces.selection``), beside ``person`` and ``organization``.
TRACE_FILTERS = (
    "model",
    "calls",
    "match",
    "modality",
    "operation",
    "client",
    "token",
    "kind",
    "job",
)


def register_model_routes(app: FastAPI, *, services: Any) -> None:
    @app.get("/models/routing")
    def get_model_routing() -> dict:
        from pheasant.services import model_routing

        return model_routing.describe(services)

    @app.put("/models/routing")
    def save_model_routing(body: dict[str, Any]) -> dict:
        from pheasant.services import model_routing

        return model_routing.save(services, body)

    @app.get(
        "/models",
        description=(
            "The answering, judgement and embedding models this region offers,\n"
            "the default of each, and the embedding in force."
        ),
    )
    def list_models() -> dict:
        """The answering, judgement and embedding models this region offers,
        the default of each, and the embedding in force."""

        return models.describe(services)

    @app.put(
        "/models/embedding",
        description=(
            "Switch the region's embedding model (application Admin). Every\n"
            "chunk already indexed is re-embedded; ``embedding.state`` says when\n"
            "the index is back in one space."
        ),
    )
    def select_embedding(body: EmbeddingSelection) -> dict:
        """Switch the region's embedding model (application Admin). Every
        chunk already indexed is re-embedded; ``embedding.state`` says when
        the index is back in one space."""

        return models.select_embedding(services, body.embedding)

    @app.put(
        "/models/defaults",
        description=(
            "Choose the region's default answering and judgement models (Admin):\n"
            "``chat`` / ``decision`` by catalog id, ``null`` for the deployment's."
        ),
    )
    def set_default_models(body: dict[str, Any]) -> dict:
        """Choose the region's default answering and judgement models (Admin):
        ``chat`` / ``decision`` by catalog id, ``null`` for the deployment's."""

        return models.set_defaults(services, body)

    def _filters(request: Request) -> dict[str, Any]:
        """The drill-down's filters from the query string (``person`` is the
        principal: a parameter named ``principal`` would be the caller's)."""

        query = request.query_params
        chosen: dict[str, Any] = {
            name: query.get(name) for name in TRACE_FILTERS if query.get(name) not in (None, "")
        }
        if query.get("person"):
            chosen["principal"] = query.get("person")
        if "organization" in query:
            chosen["organization"] = query.get("organization")
        return chosen

    @app.get(
        "/usage/sessions",
        description=(
            "The sessions a person, organization or model took part in (Admin),\n"
            "newest first, read from the interaction ledger when asked.\n"
            "\n"
            "Filters: ``person``, ``organization``, ``model``, ``calls``\n"
            "(questions | actions | jobs | all), ``match`` (a wildcard search,\n"
            "``*`` any characters and ``?`` one, over each call's question, answer,\n"
            "operation and session), ``modality``, ``operation`` (a wildcard),\n"
            "``client``, ``token``, ``kind`` and ``job``. ``before`` is the previous\n"
            "page's ``next_cursor``."
        ),
    )
    def usage_sessions(request: Request, days: int = 7, before: str | None = None) -> dict:
        """The sessions a person, organization or model took part in (Admin),
        newest first, read from the interaction ledger when asked.

        Filters: ``person``, ``organization``, ``model``, ``calls``
        (questions | actions | jobs | all), ``match`` (a wildcard search,
        ``*`` any characters and ``?`` one, over each call's question, answer,
        operation and session), ``modality``, ``operation`` (a wildcard),
        ``client``, ``token``, ``kind`` and ``job``. ``before`` is the previous
        page's ``next_cursor``."""

        from pheasant.services import usage_traces

        return usage_traces.sessions(services, days=days, before=before, **_filters(request))

    @app.get("/usage/sessions/{session_key:path}/export")
    def export_usage_session(session_key: str, request: Request, days: int = 7):
        return _export(days=days, session_key=session_key, **_filters(request))

    @app.get(
        "/usage/sessions/{session_key:path}",
        description=(
            "One session's calls, parent first with their depth, each answer's\n"
            "steps and models, and a KQL query for its spans in Log Analytics\n"
            "(Admin). Filters as ``/usage/sessions``; ``after`` is the previous\n"
            "page's ``next_cursor``."
        ),
    )
    def usage_session(
        session_key: str, request: Request, days: int = 7, after: str | None = None
    ) -> dict:
        """One session's calls, parent first with their depth, each answer's
        steps and models, and a KQL query for its spans in Log Analytics
        (Admin). Filters as ``/usage/sessions``; ``after`` is the previous
        page's ``next_cursor``."""

        from pheasant.services import usage_traces

        return usage_traces.session(
            services, session_key, days=days, after=after, **_filters(request)
        )

    @app.get(
        "/usage/jobs/{job_id}",
        description=(
            "Every ledger row of one job (Admin): the call that started it, the\n"
            "job's own row, the polls that waited on it and what it saved."
        ),
    )
    def usage_job(job_id: str, request: Request, days: int = 7) -> dict:
        """Every ledger row of one job (Admin): the call that started it, the
        job's own row, the polls that waited on it and what it saved."""

        from pheasant.services import usage_traces

        filters = {**_filters(request), "job": job_id}
        return usage_traces.session(services, None, days=days, **filters)

    @app.get("/usage/traces/export")
    def export_usage_traces(request: Request, days: int = 7):
        return _export(days=days, **_filters(request))

    def _export(**selection: Any):
        """The selected ledger rows as JSON lines. HTTP only, like a raw
        document: it is a file for a browser to save, not a tool result."""

        from fastapi.responses import StreamingResponse

        from pheasant.services import usage_traces

        lines = usage_traces.export_lines(services, **selection)
        first = next(lines, None)  # a refusal raises here, before the stream opens

        def body():
            if first is not None:
                yield first
            yield from lines

        stamp = str(selection.get("session_key") or "traces")
        stamp = "".join(c if c.isalnum() or c in "-_" else "-" for c in stamp)[:60]
        return StreamingResponse(
            body(),
            media_type="application/x-ndjson",
            headers={
                "Content-Disposition": f'attachment; filename="pheasant-{stamp}.jsonl"',
                "Cache-Control": "no-store",
            },
        )

    @app.get(
        "/models/prices",
        description=(
            "Each catalog model's price per million tokens: the catalog's, any\n"
            "runtime override and the one in force, with the change history\n"
            "(operator admin)."
        ),
    )
    def get_model_prices() -> dict:
        """Each catalog model's price per million tokens: the catalog's, any
        runtime override and the one in force, with the change history
        (operator admin)."""

        from pheasant.services import model_prices

        return model_prices.describe(services)

    @app.put(
        "/models/prices",
        description=(
            'Set or clear prices by catalog id (operator admin): ``{"prices": {id:\n'
            "{input, output, cached_input} | null}}``. Applies to calls made from\n"
            "now on; what was already spent keeps its price."
        ),
    )
    def set_model_prices(body: dict[str, Any]) -> dict:
        """Set or clear prices by catalog id (operator admin): ``{"prices": {id:
        {input, output, cached_input} | null}}``. Applies to calls made from
        now on; what was already spent keeps its price."""

        from pheasant.services import model_prices

        return model_prices.update(services, body)

    @app.get(
        "/usage",
        description=(
            "Tokens by model, questions, searches, people, latency and size over\n"
            "the last ``days`` days (Admin). Cost, at the prices the operator stated\n"
            "in the catalog, is shown to the operator only."
        ),
    )
    def usage(days: int = 30) -> dict:
        """Tokens by model, questions, searches, people, latency and size over
        the last ``days`` days (Admin). Cost, at the prices the operator stated
        in the catalog, is shown to the operator only."""

        from pheasant.services import usage as usage_service

        return usage_service.describe(services, days=days)

    @app.get(
        "/usage/export",
        description=(
            "The Admin page's measures as one file (Admin): ``csv`` (a ZIP of one\n"
            "table per section, plus ``report.json``) or ``json``. ``download=false``\n"
            "returns the JSON envelope MCP ``export_usage`` returns instead."
        ),
    )
    def export_usage(days: int = 30, format: str = "csv", download: bool = True):  # noqa: A002
        """The Admin page's measures as one file (Admin): ``csv`` (a ZIP of one
        table per section, plus ``report.json``) or ``json``. ``download=false``
        returns the JSON envelope MCP ``export_usage`` returns instead."""

        import base64

        from fastapi.responses import Response

        from pheasant.services import usage_export

        exported = usage_export.export_usage(services, days=days, format=format)
        if not download:
            return exported
        content = exported["content"]
        data = (
            base64.b64decode(content)
            if exported["encoding"] == "base64"
            else content.encode("utf-8")
        )
        return Response(
            data,
            media_type=exported["media_type"],
            headers={
                "Content-Disposition": f'attachment; filename="{exported["filename"]}"',
                "Cache-Control": "no-store",
            },
        )
