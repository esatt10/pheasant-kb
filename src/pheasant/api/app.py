from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import yaml
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict

from pheasant.api import offload
from pheasant.api.a2a_routes import is_public_card, register_a2a_routes
from pheasant.api.access_routes import register_access_routes
from pheasant.api.activity_routes import register_activity_routes
from pheasant.api.answer_routes import register_answer_routes
from pheasant.api.archive_routes import register_archive_routes
from pheasant.api.artifact_routes import register_artifact_routes
from pheasant.api.assistant_routes import register_assistant_routes
from pheasant.api.auth import install_guard, register_identity_routes
from pheasant.api.connection_routes import register_connection_routes
from pheasant.api.control_routes import register_control_routes
from pheasant.api.draft_routes import register_draft_routes
from pheasant.api.exa_routes import register_exa_routes
from pheasant.api.extension_routes import register_extension_routes
from pheasant.api.fleet_routes import register_fleet_routes
from pheasant.api.fluid_pilot import register_fluid_pilot, start_fluid_upkeep
from pheasant.api.gap_routes import register_gap_routes
from pheasant.api.guard_routes import register_guard_routes
from pheasant.api.ingestion_routes import register_ingestion_routes
from pheasant.api.inventory_routes import register_inventory_routes
from pheasant.api.job_routes import register_job_routes
from pheasant.api.knowledge_base_routes import (
    install_knowledge_base_binding,
    register_knowledge_base_routes,
)
from pheasant.api.live_source_routes import register_live_source_routes
from pheasant.api.model_routes import register_model_routes
from pheasant.api.pack_routes import register_pack_routes
from pheasant.api.readiness_routes import register_readiness_routes
from pheasant.api.region_routes import register_region_routes
from pheasant.api.search_models import BatchSearchRequest, SearchRequest
from pheasant.api.setting_scope_routes import register_setting_scope_routes
from pheasant.api.source_url_routes import register_source_url_routes
from pheasant.api.sync_control_routes import register_sync_control_routes
from pheasant.api.sync_pipeline_routes import register_sync_pipeline_routes
from pheasant.api.sync_wait_routes import register_sync_wait_routes
from pheasant.api.table_pilot_routes import register_table_pilot_routes
from pheasant.api.team_routes import register_team_routes
from pheasant.api.telemetry_status_routes import register_telemetry_status_routes
from pheasant.api.ui_files import PUBLIC_UI_FILES
from pheasant.api.watch_routes import register_watch_routes
from pheasant.api.web_research_routes import register_web_research_routes
from pheasant.assistant.credentials import SessionKeyStore
from pheasant.config.loader import (
    ConfigError,
    dump_config_yaml,
    effective_config_dict,
    load_config,
    validate_source_paths,
)
from pheasant.config.profiles import profile_names
from pheasant.config.schema import (
    FILESYSTEM_SOURCE_TYPES,
    PLACEHOLDER_SOURCE_PATH,
    PheasantConfig,
    SourceConfig,
    SourceType,
)
from pheasant.connections import environment as connection_environment
from pheasant.connections import secret as connection_secret
from pheasant.deployment.roles import Role, RoleConfigurationError, resolve_role, validate_role
from pheasant.deployment.roles import describe as describe_role
from pheasant.deployment.serving import RETRY_AFTER_SECONDS, ConcurrencyLimiter, DrainState
from pheasant.extensions import extension_ui_routes
from pheasant.graph.exporter import cytoscape, node_link
from pheasant.graph.query_service import graph_for_config
from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.ingestion.landing_service import landing_zone_for_config
from pheasant.ingestion.pipeline import read_text, utc_now
from pheasant.jobs import JOBS_CLEAR_PATH, JobClearServiceClient, JobClearServiceError, JobRegistry
from pheasant.media import pictures
from pheasant.persistence import job_scope, workspace_scope
from pheasant.persistence.paths import StatePaths
from pheasant.persistence.state_store import StateStore
from pheasant.registry.source_registry import SourceRegistry
from pheasant.search.hybrid import HybridSearch
from pheasant.search.ranking import resolver_for
from pheasant.search.text_store import SearchStore
from pheasant.security import workers
from pheasant.security.authorization import background_target
from pheasant.security.path_policy import (
    PathPolicyError,
    resolve_config_write_target,
)
from pheasant.security.service_auth import (
    GRAPH_QUERY,
    INGESTION_LAND,
    WORKER_PREPARE,
    inbound_configured,
    inbound_method,
)
from pheasant.services import (
    ServiceContext,
    ServiceError,
    config_view,
    graph_views,
    kb_scope,
    live_sources,
    pack_follow,
    private_text,
    proposals,
    visibility,
)
from pheasant.services import assistant as assistant_service
from pheasant.services import graph as graph_service
from pheasant.services import retrieval as retrieval_service
from pheasant.services.archive import Indexing
from pheasant.services.identity import IdentityService
from pheasant.services.kb_errors import KnowledgeBaseScopeUnsupported
from pheasant.sync.engine import SyncEngine
from pheasant.sync.fingerprint import EMBEDDING_SCOPE, embedding_fingerprint
from pheasant.sync.remote_worker import ResultCache
from pheasant.sync.web_connector import registration_connector
from pheasant.telemetry import metrics
from pheasant.upkeep import pressure
from pheasant.version import __version__

logger = logging.getLogger(__name__)

PLUGIN_PLACEHOLDER_PATH = PLACEHOLDER_SOURCE_PATH

BUILTIN_SOURCE_TYPES: tuple[tuple[str, str, str, str], ...] = (
    (
        "document_folder",
        "Folder of documents",
        "Mixed files — Markdown, PDF, DOCX, HTML, code, configs.",
        "required",
    ),
    (
        "repository",
        "Git repository",
        "A git checkout, with branch and commit metadata on every artifact.",
        "required",
    ),
    (
        "markdown_folder",
        "Folder of Markdown",
        "Markdown notes, an Obsidian vault included: wikilinks, embeds and "
        "frontmatter as graph structure.",
        "required",
    ),
    ("single_file", "Single file", "One file, indexed on its own.", "required"),
    (
        "web_collection",
        "Web pages",
        "A list of URLs, fetched over HTTP and re-checked per page on an adaptive schedule.",
        "unused",
    ),
    ("api", "HTTP API", "A JSON endpoint paged with a cursor (experimental).", "unused"),
)


class SyncRequest(BaseModel):
    knowledge_base: str | None = None
    source_name: str | None = None
    mode: str = "incremental"
    depth: int | None = None
    full_scan: bool = False
    wait: bool = True


class RegisterSourceRequest(BaseModel):
    name: str
    type: str = "document_folder"
    path: str
    description: str | None = None
    enabled: bool = True
    max_depth: int | None = None
    include: list[str] | None = None
    exclude: list[str] | None = None
    repo: dict | None = None
    chunking: dict | None = None
    sync: dict | None = None
    connector: dict | None = None
    taxonomy: dict | None = None
    urls: list[str] | None = None
    sync_now: bool = False
    sync_mode: str = "incremental"
    wait: bool = True


class UpdateSourceRequest(BaseModel):
    type: str | None = None
    path: str | None = None
    description: str | None = None
    enabled: bool | None = None
    max_depth: int | None = None
    include: list[str] | None = None
    exclude: list[str] | None = None
    taxonomy: dict | None = None
    repo: dict | None = None
    chunking: dict | None = None
    sync: dict | None = None
    connector: dict | None = None
    urls: list[str] | None = None


class PromoteSourceRequest(BaseModel):
    config_path: str | None = None
    write: bool = False


class ConfigWriteRequest(BaseModel):
    config: dict | None = None
    yaml_text: str | None = None


class EmbeddingsRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"description": "Turn semantic search on/off and configure the provider."}
    )

    enabled: bool | None = None
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    dimensions: int | None = None
    batch_size: int | None = None
    store_provider: str | None = None
    persist: bool = True
    reindex: bool = False


class AssistantKeyRequest(BaseModel):
    provider: str
    api_key: str
    model: str | None = None
    base_url: str | None = None


class RetrievalRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Tune the typed retrieval criteria (``assistant.retrieval``).\n"
                "\n"
                'Every field is optional and ``None`` means "leave it alone" — a PUT that\n'
                "sets one knob must not silently reset the other nine to their defaults."
            )
        }
    )

    max_rounds: int | None = None
    per_query_results: int | None = None
    max_context_passages: int | None = None
    retrieval_modes: list[str] | None = None
    expand_graph: bool | None = None
    expand_depth: int | None = None
    expand_per_node: int | None = None
    grade_evidence: bool | None = None
    grader_model: str | None = None
    verify_citations: bool | None = None
    max_facts: int | None = None
    persist: bool = True


class ConfigSectionRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "One config section's new value, plus what to do with it."
        }
    )

    values: dict
    persist: bool = True


class EvidenceRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "One typed observation about one retrieved thing.\n"
                "\n"
                "``event_type`` is required and drawn from the taxonomy rather than being a\n"
                'boolean "useful": *cited*, *selected*, *accepted* and *validated* are four\n'
                "claims of very different strength, and an API that let a caller skip the\n"
                "distinction would collapse them at the one point where the information\n"
                "still exists."
            )
        }
    )

    query: str
    target_id: str
    event_type: str
    target_type: str = "artifact"
    interaction_id: str | None = None
    principal: str | None = None
    session_id: str | None = None
    position: int | None = None
    outcome_reference: str | None = None
    reason_code: str = ""


class EvaluationRunRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Start one evaluation batch.\n"
                "\n"
                '``mode`` picks between "how does the region answer that historical\n'
                'question now" and "what could it have known at ``as_of``". A report always\n'
                "names which ran; a longitudinal chart that mixed them would be comparing\n"
                "two different questions."
            )
        }
    )

    mode: str = "current_state"
    as_of: str | None = None
    force: bool = False
    knowledge_base: str | None = None


class TuningRunRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Start one tuning batch.\n"
                "\n"
                "``apply`` is separate from ``force`` on purpose. ``force`` runs a batch a\n"
                "region has not enabled -- read-only, and safe. ``apply`` lets the winner\n"
                'change what every replica serves, and no amount of "I meant to run it"\n'
                "should imply that."
            )
        }
    )

    force: bool = False
    apply: bool = False
    diagnose_only: bool = False


class TuningApplyRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"description": "Make one bundle the region's live retrieval overlay."}
    )

    bundle_id: str
    applied_by: str = "api"


class TuningCancelRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"description": "Ask the running batch to stand down."}
    )

    experiment_id: str | None = None
    requested_by: str = "ui"


class TuningRollbackRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Stand the overlay down, to the base or to an earlier bundle.\n"
                "\n"
                '``to`` defaults to ``"base"`` — the configured values, which are the thing\n'
                "an operator can read in a file. An earlier bundle id steps back to a\n"
                "decision somebody made before, and is recorded as a rollback rather than\n"
                "as a fresh apply that happens to use old numbers."
            )
        }
    )

    to: str = "base"


class TuningPinRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Parameters an operator has settled and does not want re-litigated.\n"
                "\n"
                "Replaces the whole list rather than adding to it, so the request describes\n"
                "the state the caller wants rather than a delta against one they may not\n"
                "have read."
            )
        }
    )

    pinned: list[str]


class KnowledgeBaseRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    persist: bool = True


class QuickAddRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"description": "One-field source creation: paste a path or URL and go."}
    )

    target: str = ""
    targets: list[str] = []
    name: str | None = None
    split: bool = False
    taxonomy: bool = False
    sync_now: bool = True
    sync_mode: str = "incremental"
    wait: bool = True
    connection: str | None = None


class RemoteExtractPagesRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "One page range of one PDF: ``[first_page, stop_page)``, zero-based."
        }
    )

    content_base64: str
    first_page: int
    stop_page: int
    math: bool = False


class RemotePrepareRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "Immutable coordinator task accepted by an opt-in indexing worker."
        }
    )

    source: dict
    item: dict
    payload: dict
    git_metadata: list[str | bool | None] | None = None


MAX_PREPARE_BATCH = 64

PREPARE_CACHE_SIZE = 256


class RemotePrepareBatchRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": (
                "Several preparation tasks in one request (Phase 35.5).\n"
                "\n"
                "``idempotency_keys`` is content-addressed by the coordinator, so a retry\n"
                "after a timeout carries the same keys and is answered from cache instead\n"
                "of re-parsed. ``deadline_seconds`` is the caller's remaining budget: the\n"
                "worker stops rather than finishing a batch nobody is waiting for."
            )
        }
    )

    tasks: list[RemotePrepareRequest]
    idempotency_keys: list[str] | None = None
    deadline_seconds: float | None = None


class GraphQueryRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "One bounded operation on the internal graph-query service."
        }
    )

    operation: str
    parameters: dict[str, Any] = {}


RETRIEVAL_FIELD_HELP = assistant_service.RETRIEVAL_FIELD_HELP


def _build_interaction_buffer(
    config: PheasantConfig,
    state: object,
    app: FastAPI,
    role_policy: object,
) -> object | None:
    from pheasant.telemetry.interactions import configure_tracing

    configure_tracing(config.observability)
    settings = getattr(getattr(config, "observability", None), "interactions", None)
    if settings is None or not getattr(settings, "enabled", False):
        return None
    try:
        from pheasant.sync.log_queue import log_queue_from_config
        from pheasant.telemetry.interactions import (
            InteractionBuffer,
            resolve_sink,
            set_process_buffer,
        )

        queue = log_queue_from_config(config, state)
        app.state.log_queue = queue
        sink = resolve_sink(
            settings,
            state=state,
            queue=queue,
            kb_id=config.pheasant.name,
            owner=f"{socket.gethostname()}-{os.getpid()}",
        )
        buffer = InteractionBuffer(
            sink,
            capacity=int(getattr(settings, "buffer_size", 10_000)),
            batch_size=int(getattr(settings, "flush_batch_size", 500)),
            interval_seconds=float(getattr(settings, "flush_interval_seconds", 5.0)),
            max_answer_chars=int(getattr(settings, "max_answer_chars", 4000)),
            redact_text=bool(getattr(settings, "redact_text", False)),
            state=state,
        )
        buffer.start()
        set_process_buffer(buffer)
        logger.info(
            "Observation plane on (sink=%s, role=%s). Interactions are rows with a "
            "retention policy, never indexed content.",
            buffer.sink_name,
            getattr(role_policy, "name", "?"),
        )
        return buffer
    except Exception:  # noqa: BLE001 - telemetry must never break startup
        logger.warning(
            "Could not start the observation plane; continuing without it", exc_info=True
        )
        return None


def observed(request: Any) -> Any:
    return getattr(getattr(request, "state", None), "interaction", None)


def record_retrieval(
    request: Any,
    *,
    query: str | None,
    payload: Any,
    criteria: dict[str, Any] | None = None,
    answer: str | None = None,
    event: Any = None,
) -> None:
    event = event if event is not None else observed(request)
    if event is None:
        return
    try:
        from pheasant.telemetry.interactions import extract_results

        event.query_text = query
        if criteria:
            event.criteria = criteria
        if answer is not None:
            event.answer_text = answer
        ids, paths, top, count = extract_results(payload)
        event.result_ids, event.result_paths = ids, paths
        event.top_score = top
        event.result_count = count
    except Exception:  # noqa: BLE001 - an observation must never fail a request
        logger.debug("could not record retrieval detail", exc_info=True)


def _observe_shed(
    buffer: object | None, request: object, path: str, config: PheasantConfig
) -> None:
    if buffer is None:
        return
    try:
        from pheasant.telemetry.interactions import InteractionContext, InteractionEvent, utc_now
        from pheasant.telemetry.surface import resolve_http

        headers = request.headers  # type: ignore[attr-defined]
        identity = getattr(getattr(request, "state", None), "identity", None)
        surface, declared = resolve_http(
            request.url.path,  # type: ignore[attr-defined]
            headers,
            getattr(identity, "method", None),
        )
        context = InteractionContext.create(
            surface,
            declared_modality=declared,
            principal=headers.get("x-pheasant-principal"),
            session_id=headers.get("x-pheasant-session"),
            client_id=headers.get("x-pheasant-client"),
            traceparent=headers.get("traceparent"),
        )
        buffer.record(  # type: ignore[attr-defined]
            InteractionEvent(
                kb_id=config.pheasant.name,
                operation=path,
                modality=str(context.modality),
                principal=context.principal,
                session_id=context.session_id,
                client_id=context.client_id,
                trace_id=context.trace_id,
                span_id=context.span_id,
                parent_span_id=context.parent_span_id,
                started_at=utc_now().isoformat(timespec="microseconds").replace("+00:00", "Z"),
                status="shed",
            )
        )
    except Exception:  # noqa: BLE001 - an observation must never fail a request
        logger.debug("could not observe a shed request", exc_info=True)


UNOBSERVED_PATHS = frozenset({"/health", "/ready", "/metrics", "/mcp"})

LIVE_APPLICABLE_SECTIONS: dict[str, bool] = {
    "search": True,
    "assistant": True,
    "graph": True,
    "memory": True,
    "ingestion": False,
    "sync": False,
    "security": False,
    "observability": False,
    "evaluation": True,
    "tuning": True,
    "readiness": True,
    "artifacts": True,
    "models": True,
    "fleet": False,
    "knowledge_bases": True,
    "storage": False,
    "upkeep": False,
    "agents": False,
    "wiki": False,
    "server": False,
    "pheasant": False,
}


def _tuning_sweeps(trials: list[dict], metric: str) -> dict[str, list[dict]]:
    sweeps: dict[str, list[dict]] = {}
    for trial in trials:
        delta = (trial.get("point") or {}).get("delta") or {}
        for name, pair in delta.items():
            before, after = (list(pair) + [None, None])[:2]
            sweeps.setdefault(name, []).append(
                {
                    "trial_id": trial.get("trial_id", ""),
                    "value": after,
                    "baseline_value": before,
                    "metric": (trial.get("metrics") or {}).get(metric),
                    "stage": trial.get("motivating_stage", ""),
                    "cost_class": trial.get("cost_class", ""),
                }
            )
    for series in sweeps.values():
        series.sort(key=lambda point: (point["value"] is None, point["value"]))
    return sweeps


def _allowed_roots(config: PheasantConfig) -> list[Path]:
    from pheasant.security.path_policy import allowed_roots

    return allowed_roots(config)


def _configured_roots(config: PheasantConfig) -> list[Path]:
    roots = [
        config.pheasant.workspace_root,
        config.pheasant.exports_path,
        *config.security.allow_workspace_roots,
    ]
    if config.security.allow_user_selected_source_paths:
        roots.append(Path("/"))
    seen: list[Path] = []
    for root in roots:
        resolved = root.expanduser().resolve()
        if resolved not in seen:
            seen.append(resolved)
    return seen


def _config_write_roots(config: PheasantConfig) -> list[Path]:
    roots = [
        config.pheasant.workspace_root,
        config.pheasant.exports_path,
        *config.security.allow_workspace_roots,
    ]
    seen: list[Path] = []
    for root in roots:
        resolved = root.expanduser().resolve()
        if resolved not in seen:
            seen.append(resolved)
    return seen


def _resolve_source_path(path: str, config: PheasantConfig) -> Path:
    from pheasant.security.path_policy import resolve_source_path

    return resolve_source_path(path, config)


def _path_is_unused(type_name: str, is_builtin: bool) -> bool:
    return not is_builtin or SourceType(type_name) not in FILESYSTEM_SOURCE_TYPES


def _check_source_type(type_name: str) -> bool:
    from pheasant.extensions import extension_sources
    from pheasant.sync.connector_registry import list_connector_types

    if type_name in {member.value for member in SourceType}:
        return True
    plugins = sorted(set(list_connector_types()) | extension_sources().keys())
    if type_name in plugins:
        return False
    raise HTTPException(
        status_code=400,
        detail=f"Unknown source type: {type_name}. Built-in types: "
        + ", ".join(sorted(member.value for member in SourceType))
        + (
            f". Installed connector plugins: {', '.join(plugins)}"
            if plugins
            else ". No connector plugins are installed."
        ),
    )


def _source_from_payload(payload: dict) -> SourceConfig:
    return PheasantConfig.model_validate({"sources": [payload]}).sources[0]


def _source_payload(
    req: RegisterSourceRequest | UpdateSourceRequest,
    resolved_path: Path,
    existing: SourceConfig | None = None,
) -> dict:
    payload = existing.model_dump(mode="json") if existing else {}
    if isinstance(req, RegisterSourceRequest):
        payload.update({"name": req.name, "type": req.type})
        updates = req.model_dump(exclude={"sync_now", "sync_mode"}, exclude_none=True)
        updates["connector"] = registration_connector(req.type, req.connector)
    else:
        updates = req.model_dump(exclude_unset=True)
    updates["path"] = str(resolved_path)
    payload.update(updates)
    return payload


graph_neighbors = graph_service.neighbors
graph_slice = graph_service.slice_


def _shortest_path(
    graph: SimpleMultiDiGraph,
    source: str,
    target: str,
    *,
    max_depth: int = 8,
    max_visited: int = 200_000,
) -> list[str] | None:
    if source == target:
        return [source]
    with graph.reading():
        adjacency: dict[str, set[str]] = {}
        for (edge_source, edge_target), _edge_map in graph.iter_edges():
            adjacency.setdefault(edge_source, set()).add(edge_target)
            adjacency.setdefault(edge_target, set()).add(edge_source)

    forward: dict[str, str | None] = {source: None}
    backward: dict[str, str | None] = {target: None}
    front, back = [source], [target]
    for depth in range(max_depth):
        if not front or not back:
            return None
        if len(forward) + len(backward) > max_visited:
            return None
        expand_forward = len(front) <= len(back)
        frontier, seen, other = (
            (front, forward, backward) if expand_forward else (back, backward, forward)
        )
        next_frontier: list[str] = []
        for node in frontier:
            for neighbour in adjacency.get(node, ()):
                if neighbour in seen:
                    continue
                seen[neighbour] = node
                if neighbour in other:
                    return _join_paths(neighbour, forward, backward)
                next_frontier.append(neighbour)
        if expand_forward:
            front = next_frontier
        else:
            back = next_frontier
        if depth + 1 >= max_depth:
            break
    return None


def _join_paths(
    meeting: str,
    forward: dict[str, str | None],
    backward: dict[str, str | None],
) -> list[str]:
    head: list[str] = []
    cursor: str | None = meeting
    while cursor is not None:
        head.append(cursor)
        cursor = forward.get(cursor)
    head.reverse()
    tail: list[str] = []
    cursor = backward.get(meeting)
    while cursor is not None:
        tail.append(cursor)
        cursor = backward.get(cursor)
    return head + tail


def _edge_type_set(value: str | None) -> set[str] | None:
    items = {item.strip() for item in (value or "").split(",") if item.strip()}
    return items or None


def create_app(
    config: PheasantConfig | None = None,
    config_path: str | Path | None = None,
    role: str | None = None,
) -> FastAPI:
    resolved_config_path = (
        str(config_path)
        if config_path
        else os.environ.get("PHEASANT_CONFIG", "/config/pheasant.yaml")
    )
    if config is None:
        config = load_config(resolved_config_path)
    role_policy = resolve_role(config, role)

    workspace_scope.serve_requests()
    if role_policy.role is Role.WORKER:
        raise RoleConfigurationError(
            "role 'worker' is served by `pheasant worker --transport grpc`, not by the "
            "HTTP app: the app opens the state database, and a worker holds no "
            "credential for it."
        )
    validate_role(role_policy, config)
    paths = StatePaths.from_config(config)
    paths.ensure()
    state = StateStore.from_config(config)
    state.migrate()
    SourceRegistry(config, state).initialize()
    remote_graph = bool(str(config.graph.query_service_url or "").strip())
    builds_graph = role_policy.role in {Role.ALL, Role.INDEXER}
    loads_graph = (
        role_policy.role in {Role.ALL, Role.GRAPH}
        or (role_policy.role is Role.API and not remote_graph)
    ) and builds_graph
    engine = SyncEngine(
        config,
        paths,
        state,
        load_persisted_graph=loads_graph,
        initialize_indexing_components=role_policy.role not in {Role.INDEXER, Role.GRAPH},
    )
    serving_graph = graph_for_config(
        config,
        engine.serving_graph,
        force_local=role_policy.role is not Role.API,
    )
    landing = landing_zone_for_config(
        config,
        force_local=role_policy.role in {Role.ALL, Role.INDEXER},
    )
    ranking_resolver = resolver_for(config, state)
    search = HybridSearch(
        SearchStore(state, ranking=ranking_resolver),
        vector=engine.vector_searcher(),
        pictures=pictures.searcher(config, state),
        node_index=engine.node_index,
        wasm_relationship_search=config.search.wasm_relationship_search,
        steering_enabled=config.memory.steering_enabled,
        default_memory_policy=config.memory.default_policy,
        usage_tracking=config.memory.usage_tracking,
        stage_sample_rate=config.observability.interactions.stage_sample_rate,
    )
    if role_policy.role is Role.API and search.vector is not None:
        warm_vector_store = getattr(getattr(search.vector, "store", None), "warm", None)
        if callable(warm_vector_store):
            try:
                if warm_vector_store():
                    logger.info("Warmed the small vector index before serving queries")
            except Exception:
                logger.warning(
                    "Vector index warm-up failed; first query will warm it", exc_info=True
                )

    from pheasant.services.desk import of as desk_of

    services = ServiceContext(
        config=config,
        state=state,
        searcher=search,
        graph=serving_graph,
        engine=engine,
        landing=landing,
        desk=desk_of(config),
        indexing=Indexing(
            local=role_policy.indexes_locally,
            start_sync=lambda name, mode="incremental": _start_sync_receipt(name, mode),
            remove_source=lambda name: remove_source(name),
            remove_documents=lambda name: {
                "queued_tasks": _publish_background_sync(
                    [name], "incremental", task_payload={"operation": "prune_documents"}
                )
            },
        ),
    )

    mcp_asgi_app = _mcp_asgi_app(config, search.vector) if role_policy.serves_ui else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        import asyncio

        import anyio.to_thread

        max_concurrent = cors_settings.max_concurrent_requests
        if max_concurrent > 0:
            pool = anyio.to_thread.current_default_thread_limiter()
            pool.total_tokens = max(pool.total_tokens, max_concurrent)

        drain_seconds = float(getattr(config.server.api, "drain_seconds", 0) or 0)
        if drain_seconds > 0:
            from pheasant.deployment.serving import install_drain_handler

            try:
                install_drain_handler(app.state.drain, drain_seconds)
            except ValueError:  # pragma: no cover - not the main thread (TestClient)
                logger.debug("drain handler not installed: not running in the main thread")

        if config.evaluation.enabled:
            try:
                from pheasant.evaluation.runner import reclaim_interrupted_runs

                reclaimed = reclaim_interrupted_runs(
                    state,
                    config.knowledge_base_id,
                    stale_after_seconds=config.evaluation.run_stale_seconds,
                )
                if reclaimed:
                    logger.info(
                        "Reclaimed %s interrupted evaluation run(s): %s",
                        len(reclaimed),
                        ", ".join(reclaimed),
                    )
            except Exception:  # noqa: BLE001 - recovery must never block a boot
                logger.debug("Evaluation reclamation failed at startup", exc_info=True)

        from pheasant.sync import pipeline

        startup_sources = pipeline.startup_sources(engine.enabled_sources(), config)
        leader_managed_startup = getattr(app.state, "orchestration", None) is not None
        if startup_sources and role_policy.indexes_locally and not leader_managed_startup:
            loop = asyncio.get_running_loop()

            def _run_startup() -> None:
                from contextlib import nullcontext

                from pheasant.sync.worker import WorkerBackedEngine

                logger.info("Running startup sync for sources: %s", ", ".join(startup_sources))
                sync_lock = getattr(app.state, "sync_lock", None)
                lock_context = sync_lock if sync_lock is not None else nullcontext()
                from pheasant.sync.background_jobs import run_sync_job

                with lock_context:
                    worker = WorkerBackedEngine(engine, app.state.config_path)
                    results = run_sync_job(
                        app.state.jobs, "Startup sync", startup_sources, worker.startup
                    )
                app.state.startup_sync_results = results
                indexed = sum(result.indexed_artifacts for result in results)
                skipped = sum(result.skipped_artifacts for result in results)
                logger.info(
                    "Startup sync complete: sources=%s indexed=%s skipped=%s",
                    len(results),
                    indexed,
                    skipped,
                )

            loop.run_in_executor(None, workers.running_as(workers.SYNCS, _run_startup))

        try:
            from pheasant.services import step_runner

            if role_policy.serves_ui and (picked := step_runner.pick_up(app.state.services)):
                logger.info("Going on with %s list(s) of agent steps", picked)
        except Exception:  # noqa: BLE001 - reading a list picks it up again
            logger.debug("agent lists were not picked up at startup", exc_info=True)

        def _warm_workflows() -> None:
            from pheasant.assistant.workflows.agentic import warm

            if warm():
                logger.info("Agent workflow ready (langgraph imported and graph compiled)")

        if role_policy.serves_ui:
            threading.Thread(target=_warm_workflows, name="pheasant-warm", daemon=True).start()
        keep_warm_stop = threading.Event()
        if role_policy.role is Role.API:
            try:
                from pheasant.search.keep_warm import start as keep_warm

                keep_warm(search, config.knowledge_base_id, stop=keep_warm_stop)
            except Exception:
                logger.warning("Could not start the keep-warm thread", exc_info=True)
        watch_stop = threading.Event()
        watch_thread: threading.Thread | None = None
        if role_policy.role in (Role.API, Role.ALL):
            try:
                from pheasant.services import (
                    answer_reuse,
                    draft_recheck,
                    source_guides,
                    watch_recheck,
                    wiki_upkeep,
                )

                feed = watch_recheck.runner(services, watches=config.artifacts.watches_enabled)
                source_guides.register(feed, services)
                answer_reuse.register(feed, services)
                draft_recheck.register(feed, services, app.state.jobs)
                wiki_upkeep.register(feed, services)
                wiki_upkeep.start(services, app.state.jobs, watch_stop)
                watch_thread = threading.Thread(
                    target=workers.running_as(workers.WATCHES, feed.run),
                    args=(watch_stop,),
                    name="pheasant-watches",
                    daemon=True,
                )
                watch_thread.start()
            except Exception:
                logger.warning("Could not start watched-question re-checks", exc_info=True)
        try:
            if mcp_asgi_app is None:
                yield
            else:
                async with mcp_asgi_app.router.lifespan_context(app):
                    yield
        finally:
            keep_warm_stop.set()
            watch_stop.set()
            if watch_thread is not None:
                watch_thread.join(timeout=10)
            buffer = getattr(app.state, "interaction_buffer", None)
            if buffer is not None:
                app.state.interaction_buffer = None
                try:
                    from pheasant.telemetry.interactions import set_process_buffer

                    set_process_buffer(None)
                    buffer.stop()
                except Exception:  # pragma: no cover - shutdown must not raise
                    logger.debug("could not stop the interaction buffer", exc_info=True)
            held = getattr(app.state, "metrics_queue", None)
            if held is not None:
                app.state.metrics_queue = None
                try:
                    held.close()
                except Exception:  # pragma: no cover - shutdown must not raise
                    logger.debug("could not close the metrics queue handle", exc_info=True)

            from pheasant.telemetry.interactions import TRACING

            TRACING.shutdown()

    app = FastAPI(title="pheasant", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.state = state
    app.state.engine = engine
    app.state.services = services
    pressure.configure(resolved_config_path)
    app.state.serving_graph = serving_graph
    app.state.config_path = resolved_config_path
    app.state.session_keys = SessionKeyStore(config.assistant.session_key_ttl_minutes)
    app.state.sync_lock = threading.Lock()
    app.state.metrics_queue = None
    app.state.metrics_queue_lock = threading.Lock()
    app.state.jobs = JobRegistry(
        shared_path=paths.state / "jobs",
        async_snapshots=role_policy.drains_queue,
        state=state,
        kb_id=config.knowledge_base_id,
        retention_days=config.artifacts.job_retention_days,
    )
    jobs = app.state.jobs
    app.state.job_clear_service = (
        JobClearServiceClient(
            str(config.ingestion.landing_service_url),
            str(config.ingestion.landing_service_token_env),
            identity=config.security.service_identity,
        )
        if role_policy.role is Role.API and config.ingestion.landing_service_url
        else None
    )
    app.state.prepare_cache = ResultCache(PREPARE_CACHE_SIZE)
    metrics.register_default_metrics(__version__)

    cors_settings = config.server.api
    if cors_settings.cors_allow_all_origins:
        logger.warning(
            "server.api.cors_allow_all_origins is on: every browser origin may call this "
            "unauthenticated API. Only do this behind an authenticating ingress."
        )
    from pheasant.api.composed_binding import install_composed_storage_binding, sync_own
    from pheasant.api.workspace_binding import install_workspace_binding

    install_composed_storage_binding(app, services=services)
    install_workspace_binding(app, services=services)
    from pheasant.security import extension_clients

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if cors_settings.cors_allow_all_origins else cors_settings.cors_origins,
        allow_origin_regex=extension_clients.origin_regex(config.security.entra),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.limiter = ConcurrencyLimiter(cors_settings.max_concurrent_requests)
    app.state.drain = DrainState()
    limiter: ConcurrencyLimiter = app.state.limiter
    drain_state: DrainState = app.state.drain

    app.state.log_queue = None
    app.state.interaction_buffer = _build_interaction_buffer(config, state, app, role_policy)
    interaction_buffer = app.state.interaction_buffer

    @app.middleware("http")
    async def bound_concurrency(request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        request.state.server_received_monotonic = time.perf_counter()
        if not limiter.acquire(path):
            metrics.REGISTRY.inc("pheasant_requests_shed_total", path=_metric_path(path))
            _observe_shed(interaction_buffer, request, _metric_path(path), config)
            return JSONResponse(
                status_code=429,
                content={
                    "detail": (
                        f"this replica is at its {limiter.limit}-request concurrency limit; "
                        "retry, ideally against another replica"
                    )
                },
                headers={
                    "Retry-After": str(RETRY_AFTER_SECONDS),
                    "X-Pheasant-Server-Request-Ms": str(
                        (time.perf_counter() - request.state.server_received_monotonic) * 1000
                    ),
                },
            )
        permit = offload.Permit(lambda: limiter.release(path))
        try:

            async def continue_request():
                async def timed_response():
                    response = await call_next(request)
                    permit.follow(request.method, response)
                    response.headers["X-Pheasant-Server-Request-Ms"] = str(
                        (time.perf_counter() - request.state.server_received_monotonic) * 1000
                    )
                    return response

                if path == "/internal/graph/query":
                    try:
                        remaining_ms = int(request.headers.get("x-pheasant-remaining-ms", ""))
                    except (TypeError, ValueError):
                        remaining_ms = 0
                    if remaining_ms > 0:
                        from pheasant.request_budget import DeadlineExceeded, activate

                        try:
                            with activate(time.monotonic() + remaining_ms / 1000):
                                return await timed_response()
                        except DeadlineExceeded as exc:
                            return JSONResponse(status_code=504, content={"detail": str(exc)})
                return await timed_response()

            from pheasant.telemetry.interactions import TRACING

            if (interaction_buffer is None and not TRACING.enabled) or _metric_path(
                path
            ) in UNOBSERVED_PATHS:
                from pheasant.telemetry.surface import resolve_http
                from pheasant.telemetry.usage import channel

                unobserved = resolve_http(
                    path,
                    request.headers,
                    getattr(getattr(request.state, "identity", None), "method", None),
                )[0]
                with channel(unobserved):
                    if _metric_path(path) == "/mcp":
                        from pheasant.telemetry.interactions import adopt_trace

                        with adopt_trace(request.headers.get("traceparent")):
                            return await continue_request()
                    return await continue_request()
            from pheasant.api import observation_map
            from pheasant.security.identity import effective_principal
            from pheasant.telemetry.interactions import InteractionContext, name_route, observe
            from pheasant.telemetry.surface import resolve_http, user_agent_class

            identity = getattr(request.state, "identity", None)
            surface, declared = resolve_http(
                path, request.headers, getattr(identity, "method", None)
            )
            body: dict[str, Any] = {}
            if (
                request.method in observation_map.WRITES
                and "json" in (request.headers.get("content-type") or "")
                and 0
                < int(request.headers.get("content-length") or 0)
                <= observation_map.MAX_BODY_BYTES
            ):
                body = observation_map.body_of(await request.body())
            conversation = body.get("conversation_id")
            context = InteractionContext.create(
                surface,
                principal=effective_principal(request.headers.get("x-pheasant-principal")),
                session_id=request.headers.get("x-pheasant-session")
                or (str(conversation)[:200] if isinstance(conversation, str) else None),
                client_id=request.headers.get("x-pheasant-client")
                or getattr(identity, "client_name", "")
                or None,
                traceparent=request.headers.get("traceparent"),
                declared_modality=declared,
            )
            settings = config.observability.interactions
            with observe(
                interaction_buffer,
                context,
                kb_id=config.pheasant.name,
                operation=_metric_path(path),
            ) as event:
                request.state.interaction = event
                private_text.withhold(state, event, body)
                if identity is not None:
                    event.attributes["auth_method"] = identity.method
                    if identity.token_id:
                        event.attributes["token_id"] = identity.token_id
                event.attributes["method"] = request.method
                event.attributes["user_agent_class"] = user_agent_class(
                    request.headers.get("user-agent")
                )
                response = await continue_request()
                event.status = "ok" if response.status_code < 400 else "error"
                event.attributes["http_status"] = response.status_code
                length = response.headers.get("content-length")
                if length and length.isdigit():
                    event.attributes["response_bytes"] = int(length)
                template = getattr(request.scope.get("route"), "path", None)
                if template:
                    event.operation = template
                    event.attributes["route"] = template
                name_route(template)
                kind = observation_map.classify(
                    event,
                    method=request.method,
                    template=template,
                    path_params=dict(request.scope.get("path_params") or {}),
                    body=body,
                    poll_header=request.headers.get("x-pheasant-poll") == "1",
                )
                event.discard = _sampled_out(kind, event, response.status_code, settings)
                return response
        finally:
            permit.leave()

    RESTRICTED_PATHS: frozenset[str] = frozenset({"/health", "/ready", "/metrics"})
    RESTRICTED_PREFIX = "/internal/"
    serves_public_api = bool(getattr(config.server.api, "enabled", True))

    if not serves_public_api:

        @app.middleware("http")
        async def restricted_surface(request, call_next):  # type: ignore[no-untyped-def]
            path = request.url.path
            if path not in RESTRICTED_PATHS and not path.startswith(RESTRICTED_PREFIX):
                return JSONResponse(
                    status_code=404,
                    content={
                        "detail": (
                            "this process serves no knowledge-base API "
                            "(server.api.enabled is false); it answers the probes, "
                            "/metrics and its own /internal endpoints"
                        )
                    },
                )
            return await call_next(request)

    identity_service = IdentityService(config, state)
    app.state.identity = identity_service
    workers.require_names(identity_service.enforcing)
    register_identity_routes(app, identity_service, resource_name=config.pheasant.name)
    from pheasant.api.telemetry_routes import register_telemetry_routes

    register_telemetry_routes(app, config)
    if identity_service.enforcing:
        from pheasant.extensions import extension_public_paths

        auth_public_paths = (
            frozenset(config.security.api_auth.public_paths or ()) | extension_public_paths()
        )

        def is_public_ui_request(request: Request) -> bool:
            if is_public_card(request):
                return True
            if request.method != "GET" or not getattr(request.app.state, "ui_dist", None):
                return False
            path = request.url.path
            if is_ui_route(path.rstrip("/")) and is_document_navigation(request):
                return True
            return path in PUBLIC_UI_FILES or path.startswith("/assets/")

        from pheasant.services.region_controls import suspension

        install_guard(
            app,
            identity_service,
            public_paths=auth_public_paths,
            is_public_ui_request=is_public_ui_request,
            suspended=lambda: suspension(config),
        )

    from pheasant.api.observation_map import PollSampler
    from pheasant.api.stream_rows import StreamRows

    poll_sampler = PollSampler(
        float(getattr(config.observability.interactions, "poll_sample_seconds", 300))
    )

    def _sampled_out(kind: str, event: Any, status: int, settings: Any) -> bool:
        if kind == "internal":
            mode = str(getattr(settings, "internal_hops", "summarize"))
            return mode == "off" or (mode != "record" and status < 500)
        if kind == "poll":
            mode = str(getattr(settings, "polls", "sample"))
            if mode == "record":
                return False
            if mode == "off":
                return True
            caller = event.principal or event.client_id or event.attributes.get("token_id") or ""
            return not poll_sampler.admit(str(caller), event.operation, status)
        return False

    def _metric_path(path: str) -> str:
        head = path.strip("/").split("/", 1)[0]
        return f"/{head}" if head else "/"

    def audit(source_id: str | None, action: str, details: dict | None = None) -> None:
        from pheasant.services.audit import source_event

        source_event(state, source_id, action, details, actor="ui", transport="http")

    def _loaded_generation() -> dict[str, object]:
        payload: dict[str, object] = {"loaded": getattr(engine, "loaded_graph_generation", None)}
        if remote_graph and role_policy.role is Role.API:
            payload["source"] = "graph-service"
        return payload

    def _graph_generation() -> dict[str, object]:
        published: str | None = None
        try:
            record = engine.graph_store.published_generation(config.knowledge_base_id)
            published = str(record["generation_id"]) if record else None
        except Exception:  # noqa: BLE001 - a probe must never fail on a label
            published = None
        payload = _loaded_generation()
        payload["published"] = published
        loaded = payload.get("loaded")
        if loaded is not None and published is not None:
            payload["current"] = loaded == published
        return payload

    @app.exception_handler(ServiceError)
    async def service_error(_request, exc: ServiceError):  # type: ignore[no-untyped-def]
        payload = exc.as_dict()
        headers = {"Retry-After": "1"} if exc.status == 429 else None
        return JSONResponse(
            status_code=exc.status,
            content={
                "detail": payload["error"],
                "code": payload["code"],
                "retryable": payload["retryable"],
                **({"agent_question": q} if (q := payload.get("agent_question")) else {}),
            },
            headers=headers,
        )

    async def transient_error(request, exc: Exception):  # type: ignore[no-untyped-def]
        from pheasant.services.errors import transient_refusal

        if (refusal := transient_refusal(exc)) is None:
            raise exc
        logger.warning("%s %s: %s", request.method, request.url.path, refusal)
        return await service_error(request, refusal)

    from pheasant.services.errors import database_exception_types

    for transient_type in database_exception_types():
        app.add_exception_handler(transient_type, transient_error)

    @app.get(
        "/health",
        description=(
            "Liveness: is this process running at all.\n"
            "\n"
            "Carries the role so a pod can be identified from a probe response —\n"
            '"which of these five containers is the indexer" is otherwise a\n'
            "question you answer by reading manifests.\n"
            "\n"
            "``async def`` — deliberately, though this handler does no I/O at\n"
            "all — because a sync ``def`` route is dispatched through anyio's\n"
            "shared worker-thread pool exactly like every other sync route, and\n"
            "that pool has nothing to do with the shed-exemption below. This is\n"
            "the liveness probe: a busy pod that fails it gets restarted by the\n"
            "thing meant to protect it. Measured: with the pool's forty tokens\n"
            "held by other sync handlers, a sync ``def /health`` took 4.29s to\n"
            "answer; this one, unaffected by the pool, took 0.05s."
        ),
    )
    async def health() -> dict:
        payload: dict[str, object] = {
            "status": "ok",
            "service": "pheasant",
            "role": role_policy.name,
            "graph_generation": _loaded_generation(),
        }
        orchestration = getattr(app.state, "orchestration", None)
        if orchestration is not None:
            payload["leader"] = bool(orchestration.leader)
        return payload

    @app.get(
        "/ready",
        description=(
            "Readiness: can this process do its role's job.\n"
            "\n"
            "Distinct from `/health` on purpose, because Kubernetes uses them for\n"
            "different things: a failing liveness probe restarts the pod, a failing\n"
            "readiness probe takes it out of the Service. A process whose state\n"
            "store has gone away should stop receiving traffic, not be restarted\n"
            "into the same problem.\n"
            "\n"
            "Deliberately **not** gated on the index being populated. An empty\n"
            "knowledge base still answers searches correctly (with nothing), and a\n"
            "replica that stayed unready through a multi-hour first index would\n"
            "take the whole Service down for that time — which is the opposite of\n"
            "what the readiness probe is for.\n"
            "\n"
            "``async def`` for the same reason as `/health`: this route is\n"
            "exempt from shedding (`deployment/serving.py`'s ``ALWAYS_ALLOWED``),\n"
            "and that exemption is worthless if the route still queues for an\n"
            "anyio thread-pool token like a non-exempt one would. The one blocking\n"
            "call left (`state.rows`) is offloaded explicitly below rather than\n"
            "left to make the whole route sync, so a saturated pool can still\n"
            "delay this probe briefly on that one call — but never on FastAPI's\n"
            "own dispatch, which no longer costs a token at all."
        ),
    )
    async def ready() -> dict:
        payload: dict[str, object] = {
            "status": "ready",
            "knowledge_base": config.knowledge_base_id,
            **describe_role(role_policy),
        }
        if role_policy.role is Role.API and remote_graph:
            payload["refreshes_graph"] = False
        if role_policy.role is Role.GRAPH:
            token_env = config.graph.query_service_token_env
            if not inbound_configured(token_env, config.security.service_identity):
                payload["status"] = "not_ready"
                payload["reason"] = "graph query service token is not configured"
                return JSONResponse(status_code=503, content=payload)  # type: ignore[return-value]
        if drain_state.draining:
            payload["status"] = "draining"
            payload["draining_for_seconds"] = round(drain_state.draining_for, 1)
            return JSONResponse(status_code=503, content=payload)  # type: ignore[return-value]
        orchestration = getattr(app.state, "orchestration", None)
        if orchestration is not None:
            payload["leader"] = bool(orchestration.leader)
            if not orchestration.leader:
                payload["status"] = "standby"
                return JSONResponse(status_code=503, content=payload)  # type: ignore[return-value]
        try:
            import asyncio

            await asyncio.wait_for(
                asyncio.to_thread(state.rows, "SELECT 1 AS ok", ()),
                timeout=2.0,
            )
        except Exception as exc:  # noqa: BLE001 - any failure means not ready
            logger.warning("readiness probe failed: %s", exc)
            payload["status"] = "not_ready"
            payload["reason"] = "state store unreachable"
            return JSONResponse(status_code=503, content=payload)  # type: ignore[return-value]
        if getattr(serving_graph, "is_remote_graph", False):
            try:
                await asyncio.wait_for(asyncio.to_thread(serving_graph.ping), timeout=2.0)
            except Exception as exc:  # noqa: BLE001 - any failure means not ready
                logger.warning("graph-service readiness probe failed: %s", exc)
                payload["status"] = "not_ready"
                payload["reason"] = "graph query service unreachable"
                return JSONResponse(status_code=503, content=payload)  # type: ignore[return-value]
        try:
            payload["graph_generation"] = await asyncio.wait_for(
                asyncio.to_thread(_graph_generation), timeout=2.0
            )
        except Exception:  # noqa: BLE001 - a label must never fail a probe
            payload["graph_generation"] = _loaded_generation()
        return payload

    def _authorize_worker(authorization: str | None) -> None:
        concurrency = config.sync.concurrency
        if not concurrency.remote_worker_enabled:
            raise HTTPException(status_code=404, detail="remote indexing worker is disabled")
        token_env = concurrency.remote_worker_token_env
        identity = config.security.service_identity
        if not inbound_configured(token_env, identity):
            raise HTTPException(
                status_code=503,
                detail=f"Remote indexing requires a token in environment variable {token_env!r}",
            )
        if inbound_method(authorization, token_env, WORKER_PREPARE, identity) is None:
            raise HTTPException(status_code=401, detail="invalid indexing worker token")

    def _check_task_size(payload: dict) -> None:
        max_mb = config.sync.limits.max_file_size_mb
        encoded = str(payload.get("content_base64") or "")
        if max_mb is not None and len(encoded) > int(max_mb) * 1024 * 1024 * 4 // 3 + 4:
            raise HTTPException(status_code=413, detail="indexing task exceeds max_file_size_mb")

    @app.post(
        "/internal/indexing/extract-pages",
        description=(
            "One page range of one long PDF, for `sync/pdf_split.py`.\n"
            "\n"
            "The HTTP twin of the gRPC worker's ``ExtractPages``, so a fleet of HTTP\n"
            "workers (the Kubernetes manifests) reads a long PDF in parallel too.\n"
            "Pages come back untidied; the coordinator joins and tidies them, which\n"
            "is what keeps the text identical to a local read."
        ),
    )
    def remote_extract_pages(
        req: RemoteExtractPagesRequest,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        import base64

        from pheasant.ingestion.pdf_pages import pdf_page_texts, pdf_reader_version

        _authorize_worker(authorization)
        _check_task_size({"content_base64": req.content_base64})
        if req.stop_page < req.first_page or req.first_page < 0:
            raise HTTPException(status_code=422, detail="empty or negative page range")
        try:
            content = base64.b64decode(req.content_base64, validate=True)
            pages = pdf_page_texts(content, req.first_page, req.stop_page, math=req.math)
        except Exception as exc:  # noqa: BLE001 - any reader failure is the task's
            raise HTTPException(status_code=422, detail=f"{type(exc).__name__}: {exc}") from exc
        return {"pages": pages, "reader_version": pdf_reader_version(req.math)}

    @app.post(
        "/internal/indexing/prepare",
        description="Stateless authenticated parse/chunk worker for remote coordinators.",
    )
    def remote_prepare(
        req: RemotePrepareRequest,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        from pheasant.sync.remote_worker import RemoteWorkerError, prepare_task

        _authorize_worker(authorization)
        _check_task_size(req.payload)
        try:
            parsed = prepare_task(req.model_dump())
        except (KeyError, TypeError, ValueError, RemoteWorkerError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"parsed": parsed}

    @app.post(
        "/internal/indexing/prepare-batch",
        description=(
            "Prepare several tasks in one request (Phase 35.5).\n"
            "\n"
            "The value is not the round trips saved — though on a large source that\n"
            "is most of the transport cost. It is that a batch carries the caller's\n"
            "remaining deadline and a content address per task, so a worker can\n"
            "decline work whose caller has given up and answer a duplicate from\n"
            "cache. Those two together are what make at-least-once retry cheap\n"
            "enough to actually do."
        ),
    )
    def remote_prepare_batch(
        req: RemotePrepareBatchRequest,
        authorization: Annotated[str | None, Header()] = None,
        x_pheasant_deadline_seconds: Annotated[str | None, Header()] = None,
    ) -> dict:
        import time

        from pheasant.sync.remote_worker import (
            DeadlineExceeded,
            RemoteWorkerError,
            prepare_batch_tasks,
        )

        _authorize_worker(authorization)
        if not req.tasks:
            return {"results": []}
        if len(req.tasks) > MAX_PREPARE_BATCH:
            raise HTTPException(
                status_code=413,
                detail=f"batch of {len(req.tasks)} exceeds the {MAX_PREPARE_BATCH}-task limit",
            )
        for task in req.tasks:
            _check_task_size(task.payload)

        budget = req.deadline_seconds
        if budget is None:
            try:
                budget = float(x_pheasant_deadline_seconds or "")
            except ValueError:
                budget = None
        if budget is not None and budget <= 0:
            raise HTTPException(status_code=408, detail="caller deadline already passed")
        started = time.monotonic()

        def remaining() -> float | None:
            return None if budget is None else budget - (time.monotonic() - started)

        try:
            results = prepare_batch_tasks(
                [task.model_dump() for task in req.tasks],
                list(req.idempotency_keys or []),
                cache=app.state.prepare_cache,
                deadline=remaining,
            )
        except DeadlineExceeded as exc:
            raise HTTPException(status_code=408, detail=str(exc)) from exc
        except (KeyError, TypeError, ValueError, RemoteWorkerError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        cache = app.state.prepare_cache
        return {
            "results": results,
            "cache": {"hits": cache.hits, "misses": cache.misses, "size": len(cache)},
        }

    def _metrics_queue():
        with app.state.metrics_queue_lock:
            queue = getattr(app.state, "metrics_queue", None)
            if queue is None:
                from pheasant.sync.queue import queue_from_config

                queue = queue_from_config(config, state)
                app.state.metrics_queue = queue
            return queue

    @app.get(
        "/metrics",
        description=(
            "Prometheus exposition text (Phase 35.1).\n"
            "\n"
            "Named ``metrics_endpoint``, not ``metrics``: every route in this module\n"
            "is a closure over ``create_app``, so a local named ``metrics`` would\n"
            "shadow the imported :mod:`pheasant.telemetry.metrics` for *every other\n"
            "route in the file* — the search handler would raise ``AttributeError``\n"
            "on ``metrics.REGISTRY`` and only at request time.\n"
            "\n"
            "Graph size and job state are sampled here rather than tracked\n"
            "incrementally: both are cheap to read, and a gauge updated from a\n"
            "write path drifts the moment any path forgets to update it.\n"
            "\n"
            "``async def`` for the same reason as `/health` and `/ready`: this\n"
            "route is shed-exempt and that exemption means nothing if it still\n"
            "queues for an anyio thread-pool token. Only `queue.depth()` is\n"
            "genuinely blocking (a SQL query, or on the ``nats`` backend a broker\n"
            "round trip through `sync/queue.py`'s own event-loop bridge), so only\n"
            "that call is offloaded; the graph and job reads above it are\n"
            "in-memory and stay on the loop."
        ),
    )
    async def metrics_endpoint() -> PlainTextResponse:
        import anyio.to_thread

        graph = serving_graph
        pool = anyio.to_thread.current_default_thread_limiter()
        sample: dict[str, object] = {
            "pheasant_graph_nodes": graph.number_of_nodes(),
            "pheasant_graph_edges": graph.number_of_edges(),
            "pheasant_requests_inflight": limiter.inflight,
            "pheasant_requests_capacity_remaining": limiter.capacity_remaining,
            "pheasant_draining": 1.0 if drain_state.draining else 0.0,
            "pheasant_threadpool_tokens_total": pool.total_tokens,
            "pheasant_threadpool_tokens_available": pool.available_tokens,
        }
        if role_policy.indexes_locally:
            saturation = engine.commit_meter.saturation()
            if saturation is not None:
                sample["pheasant_commit_authority_saturation"] = saturation
        published_at = getattr(engine, "loaded_graph_published_at", None)
        if published_at is not None:
            sample["pheasant_graph_generation_age_seconds"] = max(
                0.0, time.time() - float(published_at)
            )
        sample.update(jobs.metrics_sample())
        try:
            from pheasant.sync.queue import DEAD, INFLIGHT, PENDING

            queue = _metrics_queue()
            if queue is not None:
                depth = await anyio.to_thread.run_sync(queue.depth)
                sample["pheasant_index_queue_depth"] = depth.get(PENDING, 0)
                sample["pheasant_index_inflight"] = depth.get(INFLIGHT, 0)
                sample["pheasant_index_dead_letters"] = depth.get(DEAD, 0)
        except Exception:  # pragma: no cover - a scrape must never 500
            logger.debug("could not sample index queue depth", exc_info=True)
        return PlainTextResponse(
            metrics.render_with(sample),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    register_readiness_routes(app, config=config, services=services, engine=engine)
    register_inventory_routes(app, services=services)
    register_archive_routes(app, services=services)
    register_source_url_routes(app, services=services)
    register_live_source_routes(app, services=services)
    register_connection_routes(
        app,
        services=services,
        config=config,
        refresh_identity=identity_service.refresh_identity,
    )
    register_sync_wait_routes(app, services=services)
    register_sync_pipeline_routes(app, services=services)
    register_sync_control_routes(app, services=services)
    register_gap_routes(app, services=services)
    register_region_routes(app, services=services)
    register_access_routes(app, services=services)
    from pheasant.api.workspace_routes import register_workspace_routes

    register_workspace_routes(app, services=services)
    register_model_routes(app, services=services)
    register_control_routes(app, services=services)
    register_telemetry_status_routes(app, services=services)
    register_fleet_routes(app, services=services)
    from pheasant.api.push_routes import register_push_routes

    register_push_routes(app, services=services)
    from pheasant.api.scale_routes import register_scale_routes

    register_scale_routes(app, services=services)
    register_fluid_pilot(app, services=services)
    if os.environ.get("PHEASANT_TABLES_PILOT", "1") != "0":
        register_table_pilot_routes(app, services=services)
    register_job_routes(app, services=services, jobs=jobs)
    register_activity_routes(app, services=services, jobs=jobs)
    from pheasant.services import fleet as fleet_service

    fleet_service.register(config, state)

    def _with_sync_state(records: list[dict]) -> list[dict]:
        snapshot = jobs.snapshot()
        for record in records:
            name = record.get("name")
            if not name:
                continue
            active = jobs.active_snapshot_for(name, snapshot)
            last = jobs.last_outcome_snapshot_for(name, snapshot)
            record["syncing"] = active is not None
            record["sync_error"] = last.get("error") if last else None
            record["job"] = active
            record["progress"] = jobs.source_progress(name, snapshot)
        return records

    @app.get("/sources")
    def sources() -> list[dict]:
        from pheasant.services import fluid_cut, fluid_cut_views

        cut = fluid_cut.cut_for(services, None)
        if cut is not None:
            return _with_sync_state(fluid_cut_views.sources(services, cut))
        kb_id = services.knowledge_base(None)
        return _with_sync_state(SourceRegistry(config, state).list_sources(knowledge_base=kb_id))

    @app.get(
        "/sources/types",
        description=(
            "Every source type this deployment can register, built-in or plugin.\n"
            "\n"
            "The form that creates sources has to offer exactly what YAML accepts,\n"
            "which on a machine with connector plugins installed is more than the\n"
            "built-in enum. ``path_role`` tells a caller whether the schema's\n"
            "mandatory ``path`` is real for that type or just a placeholder the\n"
            "connector never reads."
        ),
    )
    def source_types() -> dict:
        from pheasant.extensions import extension_sources
        from pheasant.sync.connector_registry import list_connector_types

        types = [
            {
                "id": type_id,
                "label": label,
                "description": description,
                "path_role": path_role,
                "builtin": True,
            }
            for type_id, label, description, path_role in BUILTIN_SOURCE_TYPES
        ]
        types.extend(
            {
                "id": name,
                "label": name,
                "description": "Connector plugin (pheasant.connectors entry point).",
                "path_role": "unused",
                "builtin": False,
            }
            for name in list_connector_types()
        )
        types.extend(
            {
                "id": source.type,
                "label": source.label,
                "description": source.description,
                "path_role": "unused",
                "builtin": False,
                "managed": True,
            }
            for source in extension_sources().values()
        )
        return {"types": types, "placeholder_path": PLUGIN_PLACEHOLDER_PATH}

    @app.post("/sources")
    def register_source(req: RegisterSourceRequest) -> dict:
        from pheasant.extensions import extension_sources
        from pheasant.registry.kb_names import qualify
        from pheasant.services import knowledge_bases as kb_service

        kb_id = services.knowledge_base(None)
        kb_service.require_writable(services, kb_id)
        req.name = qualify(kb_id, req.name, config.knowledge_base_id)
        if contribution := extension_sources().get(req.type):
            raise HTTPException(status_code=422, detail=contribution.registration_help)
        is_builtin = _check_source_type(req.type)
        if _path_is_unused(req.type, is_builtin) and req.path.strip() in {
            "",
            PLUGIN_PLACEHOLDER_PATH,
        }:
            resolved = Path(PLUGIN_PLACEHOLDER_PATH)
        else:
            try:
                resolved = _resolve_source_path(req.path, config)
            except PathPolicyError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            source = _source_from_payload(_source_payload(req, resolved))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid source: {exc}") from exc
        SourceRegistry(config, state).register_source(source)
        config.sources = [s for s in config.sources if s.name != source.name]
        config.sources.append(source)
        audit(source.name, "register_source", {"source": source.model_dump(mode="json")})
        result = None
        syncing = False
        job_id = None
        queued: list[str] = []
        token: dict[str, Any] | None = None
        if req.sync_now:
            if req.wait:
                try:
                    result = _index(source.name, req.sync_mode)["results"][0]
                except (KeyError, ValueError) as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            else:
                token = visibility.issue(state, source.name)
                job_id, queued = _start_background_sync(source.name, req.sync_mode)
                token = visibility.started(token, job_id, queued)
                syncing = True
        return {
            "status": "registered",
            "knowledge_base": kb_id,
            "source": source.model_dump(mode="json"),
            "sync_result": result,
            "syncing": syncing,
            "job_id": job_id,
            "queued_tasks": queued,
            "visibility": token,
            "config_update_required": True,
        }

    @app.put("/sources/{source_id}")
    def update_source(source_id: str, req: UpdateSourceRequest) -> dict:
        source = next((s for s in config.sources if s.name == source_id), None)
        if source is None:
            row = state.get_source(source_id)
            if not row:
                raise HTTPException(status_code=404, detail=f"Unknown source: {source_id}")
            import json

            source = _source_from_payload(json.loads(row["config_json"]))
        is_builtin = (
            _check_source_type(req.type)
            if req.type is not None
            else str(source.type) in {member.value for member in SourceType}
        )
        unused = _path_is_unused(str(req.type or source.type), is_builtin)
        if unused and (req.path or "").strip() in {"", PLUGIN_PLACEHOLDER_PATH}:
            resolved = Path(PLUGIN_PLACEHOLDER_PATH)
        elif unused and (req.path or "").strip() == str(source.path):
            resolved = source.path
        else:
            try:
                resolved = _resolve_source_path(req.path, config) if req.path else source.path
            except PathPolicyError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            updated = _source_from_payload(_source_payload(req, resolved, existing=source))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid source: {exc}") from exc
        config.sources = [s for s in config.sources if s.name != source_id]
        config.sources.append(updated)
        queued: list[str] = []
        if not role_policy.is_default and config.sync.queue.enabled:
            SourceRegistry(config, state).register_source(updated)
            queued = _publish_background_sync(
                [source_id],
                "incremental",
                task_payload={
                    "operation": "replace_source",
                    "source": updated.model_dump(mode="json"),
                },
            )
        else:
            engine.replace_source(updated.model_dump(mode="json"))
        audit(source_id, "update_source", {"source": updated.model_dump(mode="json")})
        return {
            "status": "update_queued" if queued else "updated",
            "source": updated.model_dump(mode="json"),
            "queued_tasks": queued,
            "config_update_required": True,
        }

    @app.post("/sources/{source_id}/disable")
    def disable_source(source_id: str) -> dict:
        if not state.get_source(source_id):
            raise HTTPException(status_code=404, detail=f"Unknown source: {source_id}")
        state.set_source_enabled(source_id, False, "disabled")
        for source in config.sources:
            if source.name == source_id:
                source.enabled = False
        audit(source_id, "disable_source")
        return {"status": "disabled", "source_name": source_id}

    @app.delete("/sources/{source_id}")
    def delete_source(source_id: str) -> dict:
        from pheasant.services import asking_first, holding

        if not state.get_source(source_id):
            raise HTTPException(status_code=404, detail=f"Unknown source: {source_id}")
        pack_follow.require_editable_source(services, source_id)
        asked = asking_first.source(services, source_id, "api")
        return asked or holding.remove_source(services, source_id)

    def remove_source(source_id: str) -> dict:
        queued: list[str] = []
        if not role_policy.is_default and config.sync.queue.enabled:
            state.set_source_enabled(source_id, False, "removal_queued")
            queued = _publish_background_sync(
                [source_id],
                "incremental",
                task_payload={"operation": "delete_source"},
            )
            if queued:
                state.mark_source_removed(source_id)
        else:
            engine.remove_source(source_id)
        config.sources = [s for s in config.sources if s.name != source_id]
        audit(source_id, "remove_source")
        return {
            "status": "removal_queued" if queued else "removed",
            "source_name": source_id,
            "queued_tasks": queued,
            "config_update_required": True,
        }

    @app.post("/sources/{source_id}/promote")
    def promote_source(source_id: str, req: PromoteSourceRequest | None = None) -> dict:
        req = req or PromoteSourceRequest()
        source = next((s for s in config.sources if s.name == source_id), None)
        if source is None:
            row = state.get_source(source_id)
            if not row:
                raise HTTPException(status_code=404, detail=f"Unknown source: {source_id}")
            import json

            payload = json.loads(row["config_json"])
            source = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
        source_payload = source.model_dump(mode="json")
        yaml_patch = dump_config_yaml({"sources": [source_payload]})
        wrote = False
        try:
            path = resolve_config_write_target(
                req.config_path,
                server_config_path=app.state.config_path,
                allowed_roots=_config_write_roots(config),
            )
        except PathPolicyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        target = str(path)
        if req.write:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not isinstance(data, dict):
                raise HTTPException(
                    status_code=400,
                    detail=f"Refusing to overwrite {path}: it is not a pheasant config mapping",
                )
            existing = [
                item for item in data.get("sources", []) or [] if item.get("name") != source.name
            ]
            data["sources"] = [*existing, source_payload]
            path.write_text(dump_config_yaml(data), encoding="utf-8")
            wrote = True
        audit(source_id, "promote_runtime_source_to_config", {"write": wrote, "path": target})
        return {
            "status": "promoted" if wrote else "patch_generated",
            "source_name": source_id,
            "yaml_patch": yaml_patch,
            "wrote_config": wrote,
            "config_path": target,
        }

    @app.get(
        "/sources/{source_id}/repo-map",
        description="Transport adapter. The operation is `services.graph.repo_map`.",
    )
    def repo_map(source_id: str) -> dict:
        return graph_service.repo_map(services, source_id)

    @app.get("/sources/{source_id}/history")
    def source_history(source_id: str, limit: int = 100, offset: int = 0) -> dict:
        return {
            "events": state.list_source_audit_events(source_id, limit, offset),
            "pagination": {"limit": limit, "offset": offset},
        }

    def _index(
        source_name: str | None,
        mode: str,
        depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        if not role_policy.indexes_locally:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"role '{role_policy.name}' does not index; retry with wait=false to "
                    "queue this sync for an indexer to run"
                ),
            )

        from pheasant.sync.worker import WorkerBackedEngine

        worker = WorkerBackedEngine(engine, app.state.config_path)
        if source_name:
            results = [worker.sync_source(source_name, mode, max_depth=depth, full_scan=full_scan)]
        else:
            results = worker.sync_all(mode, max_depth=depth, full_scan=full_scan)
        failed = [r for r in results if r.status in {"failed", "timeout"}]
        if failed:
            raise HTTPException(
                status_code=500,
                detail=failed[0].details.get("error") or f"sync {failed[0].status}",
            )
        return {"results": [r.__dict__ for r in results]}

    def _run_background_sync(source_name: str | None, mode: str, job_id: str) -> None:
        from pheasant.sync.background_jobs import finish_sync_job, forward_progress
        from pheasant.sync.worker import WorkerBackedEngine

        forward = forward_progress(jobs, job_id)
        try:
            jobs.progress(
                job_id,
                phase="waiting_for_indexer",
                detail="Queued for the index writer",
            )
            worker = WorkerBackedEngine(engine, app.state.config_path)
            if source_name:
                results = [worker.sync_source(source_name, mode, on_progress=forward)]
            else:
                results = worker.sync_all(mode, on_progress=forward)
        except Exception as exc:
            logger.exception("background sync failed")
            jobs.finish(job_id, "failed", error=str(exc))
            return
        finish_sync_job(jobs, job_id, results)

    def _background_status(job_id: str | None, queued: list[str]) -> str:
        if job_id:
            return "syncing"
        return "queued" if queued else "already_syncing"

    def _start_background_sync(
        source_name: str | None, mode: str, *, receipts: dict[str, str] | None = None
    ) -> tuple[str | None, list[str]]:
        names = [source_name] if source_name else [s.name for s in engine.enabled_sources()]
        if not role_policy.indexes_locally:
            return None, _publish_background_sync(names, mode, receipts=receipts)
        with app.state.sync_lock:
            to_start = [name for name in names if jobs.active_for(name) is None]
            if not to_start:
                return None, []
            job = jobs.create(
                "sync",
                f"Indexing {source_name}" if source_name else "Indexing all sources",
                to_start,
            )
        from pheasant.telemetry.job_rows import job_target

        target = job_target(
            _run_background_sync,
            "sync:job",
            jobs=jobs,
            job_id=job.id,
            attributes={"action": {"source_name": source_name, "mode": mode}},
        )
        threading.Thread(
            target=background_target(target),
            args=(source_name, mode, job.id),
            name=f"pheasant-bgsync-{source_name or 'all'}",
            daemon=True,
        ).start()
        return job.id, []

    def _sync_started(job_id: str | None, queued: list[str]) -> dict[str, Any]:
        status = "queued" if queued else "syncing" if job_id else "already_syncing"
        return {"status": status, "job_id": job_id, "queued_tasks": queued}

    def _start_sync_receipt(name: str, mode: str = "incremental") -> dict[str, Any]:
        token = visibility.issue(state, name)
        receipts: dict[str, str] = {}
        job_id, queued = _start_background_sync(name, mode, receipts=receipts)
        request_id = job_id or receipts.get(name)
        return {
            **_sync_started(job_id, queued),
            **({"request_id": request_id} if request_id else {}),
            "visibility": visibility.started(token, job_id, queued),
        }

    from pheasant.api.run_preview_routes import register_run_preview_routes

    register_run_preview_routes(
        app, services=services, start=lambda _kb, name, mode: _start_sync_receipt(name, mode)
    )

    def _publish_background_sync(
        names: list[str],
        mode: str,
        *,
        task_payload: dict[str, Any] | None = None,
        receipts: dict[str, str] | None = None,
    ) -> list[str]:
        import hashlib

        from pheasant.registry.kb_names import owner_of
        from pheasant.sync.queue import IndexTask, queue_from_config
        from pheasant.telemetry.interactions import traceparent_header

        queue = queue_from_config(config, state)
        if queue is None:  # pragma: no cover - validate_role refuses this at startup
            raise HTTPException(
                status_code=503,
                detail="this process does not index and no queue is configured",
            )
        published: list[str] = []
        try:
            for name in names:
                payload = {
                    "max_depth": None,
                    "full_scan": False,
                    "source_config": SourceRegistry(config, state).config_digest(name),
                    **dict(task_payload or {}),
                    "origin_knowledge_base": owner_of(name, config.knowledge_base_id),
                }
                digest = hashlib.sha256(
                    (
                        f"{config.knowledge_base_id}\0{name}\0{mode}\0"
                        + json.dumps(payload, sort_keys=True, separators=(",", ":"))
                    ).encode()
                ).hexdigest()[:24]
                traceparent = traceparent_header()
                if traceparent:
                    payload = {**payload, "traceparent": traceparent}
                task = IndexTask(
                    id=f"idx-{digest}",
                    source_id=name,
                    mode=str(mode),
                    payload=payload,
                    max_attempts=max(1, int(config.sync.queue.max_attempts or 1)),
                )
                queue.publish(task)
                published.append(task.id)
                if receipts is not None and task.payload.get("request_id"):
                    receipts[name] = str(task.payload["request_id"])
        finally:
            queue.close()
        return published

    @app.post("/sync")
    def sync_all(req: SyncRequest) -> dict:
        if (own := sync_own(services, req.mode, _start_sync_receipt)) is not None:
            return own
        if not req.wait:
            job_id, queued = _start_background_sync(None, req.mode)
            return {
                "status": _background_status(job_id, queued),
                "job_id": job_id,
                "queued_tasks": queued,
                "sources": [s.name for s in engine.enabled_sources()],
            }
        try:
            return _index(req.source_name, req.mode, req.depth, req.full_scan)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/sync/{source_id}")
    def sync_source(source_id: str, req: SyncRequest | None = None) -> dict:
        mode = req.mode if req else "incremental"
        if req is not None and not req.wait:
            known = any(s.name == source_id for s in config.sources) or bool(
                state.get_source(source_id)
            )
            if not known:
                raise HTTPException(status_code=404, detail=f"Unknown source: {source_id}")
            token = visibility.issue(state, source_id)
            receipts: dict[str, str] = {}
            job_id, queued = _start_background_sync(source_id, mode, receipts=receipts)
            request_id = job_id or receipts.get(source_id)
            token = visibility.started(token, job_id, queued)
            return {
                "status": _background_status(job_id, queued),
                "job_id": job_id,
                "queued_tasks": queued,
                **({"request_id": request_id} if request_id else {}),
                "source_id": source_id,
                "visibility": token,
            }
        try:
            report = _index(
                source_id,
                mode,
                req.depth if req else None,
                req.full_scan if req else False,
            )
            results = report.get("results") or []
            return results[0] if results else report
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    register_ingestion_routes(
        app,
        config=config,
        state=state,
        services=services,
        landing=landing,
        audit=audit,
        index=_index,
        start_background_sync=_start_background_sync,
        source_from_payload=_source_from_payload,
        jobs=jobs,
    )

    @app.get(
        "/fs/host-path",
        description=(
            "Can pheasant see this path — and if not, exactly how to fix it.\n"
            "\n"
            "The most common first-run failure is a real host path that simply is\n"
            'not mounted into the container. Answering "does not exist" there is\n'
            "true and useless; this returns the bind mount, the ``docker run``\n"
            "flag and the ``allow_workspace_roots`` entry needed to make it work."
        ),
    )
    def fs_host_path(path: str) -> dict:
        from pheasant.deployment.mounts import in_container, resolve_host_path

        report = resolve_host_path(path)
        report["in_container"] = in_container()
        report["allowed"] = False
        if report.get("container_path"):
            try:
                _resolve_source_path(report["container_path"], config)
                report["allowed"] = True
            except PathPolicyError as exc:
                report["policy_error"] = str(exc)
        return report

    @app.post(
        "/sources/{source_id}/scan",
        description=(
            "Estimate what a source would index, without indexing it.\n"
            "\n"
            'The pre-flight for the "point it at anything" workflow: file count,\n'
            "size, where the weight sits, how many files each depth cap admits,\n"
            "and whether the configured limits would refuse the sync."
        ),
    )
    def scan_source(source_id: str, depth: int | None = None) -> dict:
        try:
            return engine.scan_source(source_id, max_depth=depth)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get(
        "/artifacts/candidates",
        description=(
            "Proposals formation has made, awaiting a decision.\n"
            "\n"
            "Evidence, not memory: nothing listed here is retrievable, and nothing\n"
            "becomes retrievable until it is promoted. `principal` narrows to what\n"
            "one caller may see -- a candidate carrying a writer is that principal's\n"
            "business, because the record it would become is scoped to them."
        ),
    )
    def memory_candidates(
        status: str = "pending",
        rule_id: str | None = None,
        principal: str | None = None,
        limit: int = 100,
    ) -> dict:
        return proposals.list_proposals(
            services, status=status, rule_id=rule_id, principal=principal, limit=limit
        )

    @app.get(
        "/artifacts/candidates/{candidate_id}/evidence",
        description=(
            "Why this was proposed: the calls behind it, and their spans.\n"
            "\n"
            "Three layers, because a reviewer asks three questions in order. *What\n"
            "is being claimed* is the candidate itself. *On what basis* is the set\n"
            "of interactions — what was asked, what came back. *How do I check it*\n"
            "is the trace: each call's span, its parent, when it ran and how long\n"
            "it took, which is what lets somebody follow one proposal back through\n"
            "the collector to the request that produced it.\n"
            "\n"
            "Evidence can age out from under a pending proposal — the hot window is\n"
            "retention-bounded — so this reports what survives and says how much is\n"
            "missing rather than failing."
        ),
    )
    def memory_candidate_evidence(candidate_id: str) -> dict:
        return proposals.evidence(services, candidate_id)

    @app.post(
        "/artifacts/candidates/{candidate_id}/promote",
        description=(
            "Admit one proposal. **This is the crossing** from evidence to memory.\n"
            "\n"
            "It writes through the ordinary `MemoryStore.append`, so the result is\n"
            "an ordinary record in an ordinary file, indexed by the ordinary\n"
            "pipeline -- there is no second ingestion path here any more than there\n"
            "is for a record a person typed."
        ),
    )
    def memory_candidate_promote(candidate_id: str, principal: str | None = None) -> dict:
        return proposals.accept(services, candidate_id, principal=principal, channel="ui")

    @app.post(
        "/artifacts/candidates/{candidate_id}/reject",
        description=(
            "Decline one proposal, permanently.\n"
            "\n"
            "A rejection is a decision: the rule that proposed it will not suggest\n"
            "it again. Re-proposing what somebody already declined is the fastest\n"
            "way to make a review queue worth ignoring."
        ),
    )
    def memory_candidate_reject(candidate_id: str, principal: str | None = None) -> dict:
        return proposals.reject(services, candidate_id, principal=principal, channel="ui")

    @app.post(
        "/evaluation/evidence",
        description=(
            "Record one typed piece of interaction evidence.\n"
            "\n"
            "The only way proof enters the system. Everything else the evaluation\n"
            "plane knows is *derived* -- exposure from the interaction ledger, an\n"
            "explicit accept from an admitted memory candidate -- and derivation\n"
            "can only ever say what the region did, never whether it helped."
        ),
    )
    def evaluation_evidence(req: EvidenceRequest) -> dict:
        import pheasant.evaluation as evaluation

        try:
            return evaluation.record_evidence(
                state,
                config,
                query=req.query,
                target_id=req.target_id,
                target_type=req.target_type,
                event_type=req.event_type,
                interaction_id=req.interaction_id,
                principal=req.principal,
                session_id=req.session_id,
                position=req.position,
                outcome_reference=req.outcome_reference,
                reason_code=req.reason_code,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get(
        "/evaluation/taxonomy",
        description=(
            "Every event type, its polarity and strength, and what it licenses.\n"
            "\n"
            "Served so a caller instrumenting a surface can pick the honest event\n"
            "rather than guessing, and so the two defaults that matter most --\n"
            "exposure is not success, non-selection is not a negative -- are stated\n"
            "where an integrator will actually read them."
        ),
    )
    def evaluation_taxonomy() -> dict:
        from pheasant.evaluation.proof import DEFAULT_TAXONOMY

        return {
            "events": [
                {
                    "event_type": kind.event_type,
                    "polarity": str(kind.polarity),
                    "strength": str(kind.strength),
                    "note": kind.note,
                }
                for kind in DEFAULT_TAXONOMY.values()
            ],
            "defaults": {
                "unknown_is_negative": bool(config.evaluation.proof.unknown_is_negative),
                "non_selection_is_negative": bool(
                    config.evaluation.proof.non_selection_is_negative
                ),
            },
        }

    @app.post(
        "/evaluation/run",
        description=(
            "Start a batch as a background job and return its id.\n"
            "\n"
            "A run replays every cohort through the real search path once per\n"
            "variant, which is minutes of work on a real corpus -- far past what a\n"
            "request should hold open. It goes through the same job registry a first\n"
            "index uses, so the UI, the CLI and an agent all watch it the same way.\n"
            "\n"
            "The run takes the evaluation lease, so several API replicas pointed at\n"
            "one `/state` produce one run rather than N. It never takes `sync_lock`:\n"
            "a replay inside the scheduler's lock would stall incremental sync for\n"
            "every source in the region."
        ),
    )
    def evaluation_run(req: EvaluationRunRequest) -> dict:
        import pheasant.evaluation as evaluation
        from pheasant.services import retrieval_quality

        if not config.evaluation.enabled and not req.force:
            raise HTTPException(
                status_code=400,
                detail=(
                    "evaluation.enabled is false. Enable it in pheasant.yaml, or pass "
                    "force=true for a one-off run."
                ),
            )
        kb_id = retrieval_quality.start(
            services, req.knowledge_base, mode=req.mode, as_of=req.as_of, force=bool(req.force)
        )
        job = app.state.jobs.create(
            "evaluation", f"evaluation ({req.mode})", targets=["evaluation"]
        )

        def _run() -> None:
            try:
                outcome = evaluation.run(
                    engine,
                    mode=req.mode,
                    effective_as_of=req.as_of,
                    force=bool(req.force),
                    knowledge_base=kb_id,
                    on_progress=lambda phase, detail: app.state.jobs.progress(
                        job.id, phase=phase, detail=detail or phase, source="evaluation"
                    ),
                )
                app.state.jobs.finish(
                    job.id,
                    status="succeeded" if outcome.status != "invalid" else "failed",
                    result={
                        "run_id": outcome.run_id,
                        "snapshot_id": outcome.snapshot_id,
                        "status": outcome.status,
                        "gates_passed": outcome.gates_passed,
                        "skipped_reason": outcome.skipped_reason,
                    },
                )
            except Exception as exc:  # noqa: BLE001 - a job records its own failure
                app.state.jobs.finish(job.id, status="failed", error=str(exc))

        from pheasant.telemetry.job_rows import job_target

        target = job_target(_run, "evaluation:job", jobs=app.state.jobs, job_id=job.id)
        threading.Thread(
            target=background_target(target), name="pheasant-evaluation", daemon=True
        ).start()
        return {"job_id": job.id, "status": "running", "mode": req.mode, "knowledge_base": kb_id}

    @app.get("/evaluation/report", description="The most recent report, or a named one.")
    def evaluation_report(run: str | None = None, knowledge_base: str | None = None) -> dict:
        import pheasant.evaluation as evaluation
        from pheasant.evaluation import store as evaluation_store

        report = (
            evaluation_store.load_report(state, run)
            if run
            else evaluation.latest_report(state, services.knowledge_base(knowledge_base))
        )
        if report is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"No evaluation report for {run}"
                    if run
                    else "No evaluation run has completed yet"
                ),
            )
        return report

    @app.get("/evaluation/runs")
    def evaluation_runs(limit: int = 20, knowledge_base: str | None = None) -> dict:
        from pheasant.evaluation import store as evaluation_store

        return {
            "runs": evaluation_store.list_runs(
                state,
                services.knowledge_base(knowledge_base),
                limit=max(1, min(int(limit), 200)),
            )
        }

    @app.post(
        "/tuning/run",
        description=(
            "Start a tuning batch as a background job.\n"
            "\n"
            "Read-only unless ``apply`` is set. The batch takes the ``__tuning__``\n"
            "lease, so several replicas pointed at one `/state` produce one batch;\n"
            "it never takes ``sync_lock``; and it stands down while the index queue\n"
            "has work in it, because indexing is somebody waiting and this is a\n"
            "measurement."
        ),
    )
    def tuning_run(req: TuningRunRequest) -> dict:
        import pheasant.tuning as tuning

        if not config.tuning.enabled and not req.force:
            raise HTTPException(
                status_code=400,
                detail=(
                    "tuning.enabled is false. Enable it in pheasant.yaml, or pass "
                    "force=true for a one-off batch."
                ),
            )
        label = "tuning (diagnose)" if req.diagnose_only else "tuning"
        job = app.state.jobs.create("tuning", label, targets=["tuning"])

        def _run() -> None:
            try:
                kwargs: dict = {"force": True}
                if req.diagnose_only:
                    from pheasant.tuning.strategy import Budget

                    kwargs["budget"] = Budget(
                        refusion_trials=0, requery_trials=0, max_searches=10_000
                    )
                if req.apply:
                    engine.config.tuning.auto.apply = True
                try:
                    outcome = tuning.run(
                        engine,
                        on_progress=lambda phase, detail: app.state.jobs.progress(
                            job.id, phase=phase, detail=detail or phase, source="tuning"
                        ),
                        **kwargs,
                    )
                finally:
                    if req.apply:
                        engine.config.tuning.auto.apply = bool(config.tuning.auto.apply)
                if outcome.applied:
                    ranking_resolver.invalidate()
                app.state.jobs.finish(
                    job.id,
                    status="succeeded" if outcome.status != "failed" else "failed",
                    result={
                        "experiment_id": outcome.experiment_id,
                        "status": outcome.status,
                        "outcome": outcome.decision.outcome if outcome.decision else "",
                        "bundle_id": outcome.bundle_id,
                        "applied": outcome.applied,
                        "gates_passed": outcome.gates_passed,
                        "skipped_reason": outcome.skipped_reason,
                    },
                )
            except Exception as exc:  # noqa: BLE001 - a job records its own failure
                app.state.jobs.finish(job.id, status="failed", error=str(exc))

        from pheasant.telemetry.job_rows import job_target

        target = job_target(_run, "tuning:job", jobs=app.state.jobs, job_id=job.id)
        threading.Thread(
            target=background_target(target), name="pheasant-tuning", daemon=True
        ).start()
        return {"job_id": job.id, "status": "running"}

    @app.get(
        "/tuning/status", description="What a tuning batch is doing right now, read from `/state`."
    )
    def tuning_status(experiment: str | None = None) -> dict:
        import pheasant.tuning as tuning

        payload = tuning.progress(state, config.knowledge_base_id, experiment)
        payload["enabled"] = bool(config.tuning.enabled)
        payload["auto_enabled"] = bool(config.tuning.auto.enabled)
        payload["auto_apply"] = bool(config.tuning.auto.apply)
        payload["tracking_backend"] = str(config.tuning.tracking.backend)
        return payload

    @app.get("/tuning/report", description="The most recent tuning report, or a named one.")
    def tuning_report(experiment: str | None = None) -> dict:
        from pheasant.tuning import store as tuning_store

        row = (
            tuning_store.experiment_status(state, experiment)
            if experiment
            else tuning_store.latest_experiment(state, config.knowledge_base_id)
        )
        report = (row or {}).get("report")
        if not report:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"No tuning report for {experiment}"
                    if experiment
                    else "No tuning batch has completed yet"
                ),
            )
        return report

    @app.get("/tuning/experiments")
    def tuning_experiments(limit: int = 20) -> dict:
        from pheasant.tuning import store as tuning_store

        return {
            "experiments": tuning_store.list_experiments(
                state, config.knowledge_base_id, limit=max(1, min(int(limit), 200))
            )
        }

    @app.get(
        "/tuning/parameters",
        description=(
            "What this region is ranking with, where it came from, and what is tunable.\n"
            "\n"
            "The first question an operator looking at an unexpected ranking has to\n"
            "answer, and it must be answerable without running anything."
        ),
    )
    def tuning_parameters() -> dict:
        import pheasant.tuning as tuning
        from pheasant.tuning import glossary
        from pheasant.tuning import objective as objective_module
        from pheasant.tuning.bundle import as_config_fragment
        from pheasant.tuning.space import ParameterSpace

        active = tuning.active_parameters(state, config.knowledge_base_id, config)
        space = ParameterSpace(pinned=frozenset(config.tuning.pinned_parameters or ()))
        return {
            "active": active,
            "space": space.as_dict(),
            "config_fragment": as_config_fragment(active),
            "objective": objective_module.resolve(config.tuning.objective).as_dict(),
            "explanations": {entry["term"]: entry for entry in glossary.catalog()["parameters"]},
        }

    @app.get("/tuning/bundles")
    def tuning_bundles(limit: int = 20) -> dict:
        from pheasant.tuning import store as tuning_store

        return {
            "bundles": tuning_store.list_bundles(
                state, config.knowledge_base_id, limit=max(1, min(int(limit), 200))
            )
        }

    @app.post(
        "/tuning/bundles/apply",
        description=(
            "Make a bundle the fleet's live retrieval overlay.\n"
            "\n"
            "Fleet-scoped: one row, and every replica reading this `/state` resolves\n"
            "it within its refresh window. There is deliberately no per-principal or\n"
            "per-request variant of this endpoint — retrieval parameters that varied\n"
            "by caller would make two agents disagree about what the region holds."
        ),
    )
    def tuning_apply(req: TuningApplyRequest) -> dict:
        from pheasant.tuning import store as tuning_store

        try:
            payload = tuning_store.apply_bundle(
                state,
                config.knowledge_base_id,
                req.bundle_id,
                applied_by=req.applied_by or "api",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        ranking_resolver.invalidate()
        return {"applied": True, "bundle": payload}

    @app.post(
        "/tuning/bundles/rollback",
        description="Stand the active overlay down, to the base or an earlier bundle.",
    )
    def tuning_rollback(req: TuningRollbackRequest | None = None) -> dict:
        from pheasant.tuning import store as tuning_store

        target = (req.to if req else "base") or "base"
        if target != "base" and not tuning_store.load_bundle_row(
            state, config.knowledge_base_id, target
        ):
            raise HTTPException(status_code=404, detail=f"Unknown bundle: {target}")
        reverted = tuning_store.revert_bundle(
            state, config.knowledge_base_id, applied_by="api", to=target
        )
        ranking_resolver.invalidate()
        return {"reverted": reverted is not None, "bundle": reverted, "to": target}

    @app.get(
        "/tuning/lineage",
        description=(
            "Every configuration this region has served, newest first.\n"
            "\n"
            'The answer to "what changed, when, and what were we serving before" —\n'
            "which is the question people ask after a regression, at exactly the\n"
            "moment the active row no longer holds it."
        ),
    )
    def tuning_lineage(limit: int = 50) -> dict:
        from pheasant.tuning import store as tuning_store

        return {
            "lineage": tuning_store.lineage(
                state, config.knowledge_base_id, limit=max(1, min(int(limit), 200))
            ),
            "base_explanation": (
                "The oldest state is the configured base — `search.ranking` in "
                "the mounted pheasant.yaml. Every entry below it is a bundle "
                "that was promoted over it, and rolling back returns to the "
                "base or to any earlier entry."
            ),
        }

    @app.get(
        "/tuning/glossary",
        description=(
            "What every measure on this surface means, and what it does not.\n"
            "\n"
            "Served rather than documented because documentation a reader has to go\n"
            "and find arrives after the mistake. Each entry says what the number\n"
            "is, what to do if it moves, and — the field that is usually missing —\n"
            "the misreading it invites."
        ),
    )
    def tuning_glossary(term: str | None = None) -> dict:
        from pheasant.tuning import glossary

        if term:
            entry = glossary.lookup(term)
            if entry is None:
                raise HTTPException(status_code=404, detail=f"No explanation for {term!r}")
            return entry
        return glossary.catalog()

    @app.get(
        "/tuning/objectives",
        description=(
            'The definitions of "better" this region can tune for.\n'
            "\n"
            "Every entry states what it *trades away* as well as what it\n"
            "optimizes: an objective without a stated trade is a preference\n"
            "presented as an optimum, and picking one by its name alone is how a\n"
            "region ends up optimizing for a caller it does not have."
        ),
    )
    def tuning_objectives() -> dict:
        from pheasant.tuning import objective as objective_module

        return {
            "active": objective_module.resolve(config.tuning.objective).as_dict(),
            "available": objective_module.catalog(),
            "configured_by": "tuning.objective.metric, or tuning.objective.weights",
        }

    @app.get(
        "/tuning/health",
        description=(
            "Pipeline behaviour on live traffic, between batches.\n"
            "\n"
            "Read from the sampled stage digests on the interaction ledger, so it\n"
            "needs no cohort, no replay and no proof — and consequently says what\n"
            "the pipeline *did*, never whether an answer was correct. Its value is\n"
            "as a change detector: an empty-rate that moves after a bundle is\n"
            "applied is a fact about the bundle, visible without waiting for the\n"
            "next batch."
        ),
    )
    def tuning_health(since: str | None = None, limit: int = 5000) -> dict:
        from pheasant.tuning.health import stage_health

        payload = stage_health(
            state,
            config.knowledge_base_id,
            since=since,
            limit=max(1, min(int(limit), 50_000)),
        )
        from pheasant.tuning import glossary

        payload["sample_rate"] = config.observability.interactions.stage_sample_rate
        payload["observation_enabled"] = bool(config.observability.interactions.enabled)
        payload["explanations"] = {
            entry["term"]: entry for entry in (*glossary.HEALTH, *glossary.STAGES)
        }
        return payload

    @app.get(
        "/tuning/trials",
        description=(
            "Every trial in an experiment, for charting.\n"
            "\n"
            "This is what makes experiment observability native rather than a link\n"
            "to another system: `/state` already holds the parameter point, the\n"
            "score, the motivating stage and the rationale for every trial, so the\n"
            "sweep an operator wants to look at is a query, not an export."
        ),
    )
    def tuning_trials(experiment: str | None = None, limit: int = 500) -> dict:
        from pheasant.tuning import store as tuning_store

        experiment_id = experiment or (
            (tuning_store.latest_experiment(state, config.knowledge_base_id) or {}).get(
                "experiment_id"
            )
        )
        if not experiment_id:
            return {"experiment_id": "", "trials": [], "sweeps": {}, "primary_metric": ""}
        trials = tuning_store.load_trials(state, experiment_id)
        rows = sorted(
            (t for t in trials.values() if not t["failed"]),
            key=lambda t: -(t["metrics"].get(tuning_store.PRIMARY_METRIC) or 0.0),
        )
        return {
            "experiment_id": experiment_id,
            "primary_metric": tuning_store.PRIMARY_METRIC,
            "trials": rows[: max(1, min(int(limit), 2000))],
            "sweeps": _tuning_sweeps(rows, tuning_store.PRIMARY_METRIC),
        }

    @app.post(
        "/tuning/cancel",
        description=(
            "Ask the running batch to stand down at its next checkpoint.\n"
            "\n"
            "Lands as a column, not a signal to a thread: the replica serving this\n"
            "request is usually not the one running the batch. The batch stops with\n"
            "its trials already stored, so a cancel is resumable rather than\n"
            "destructive."
        ),
    )
    def tuning_cancel(req: TuningCancelRequest) -> dict:
        import pheasant.tuning as tuning
        from pheasant.tuning import store as tuning_store

        experiment_id = req.experiment_id or (
            tuning.progress(state, config.knowledge_base_id) or {}
        ).get("experiment_id")
        if not experiment_id:
            raise HTTPException(status_code=404, detail="No tuning batch is running")
        cancelled = tuning_store.request_cancel(
            state,
            config.knowledge_base_id,
            experiment_id,
            requested_by=req.requested_by or "api",
        )
        if not cancelled:
            raise HTTPException(
                status_code=409,
                detail=f"{experiment_id} is not running, so there is nothing to cancel",
            )
        return {"cancelled": True, "experiment_id": experiment_id}

    @app.patch(
        "/tuning/pinned",
        description=(
            "Pin parameters so no batch proposes them.\n"
            "\n"
            "Applies to the running process and is persisted with the rest of the\n"
            "config, so it survives a restart — a pin that evaporated on redeploy\n"
            "would be re-litigated by the next scheduled batch, which is the thing\n"
            "pinning exists to prevent."
        ),
    )
    def tuning_pin(req: TuningPinRequest) -> dict:
        from pheasant.search.ranking import PARAMETER_STAGES

        unknown = sorted(set(req.pinned) - set(PARAMETER_STAGES))
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Not ranking parameters: {', '.join(unknown)}",
            )
        config.tuning.pinned_parameters = sorted(set(req.pinned))
        wrote = _merge_into_config_file(
            {"tuning": {"pinned_parameters": config.tuning.pinned_parameters}}
        )
        return {"pinned": config.tuning.pinned_parameters, "persisted": wrote}

    @app.delete(
        "/tuning/experiments/{experiment_id}",
        description=(
            "Delete a finished experiment and its trials.\n"
            "\n"
            "Bundles survive on purpose: one of them may be the live overlay, and\n"
            "erasing the provenance of the configuration a fleet is serving is a\n"
            "worse outcome than keeping a row that points at a pruned experiment."
        ),
    )
    def tuning_prune(experiment_id: str) -> dict:
        from pheasant.tuning import store as tuning_store

        removed = tuning_store.prune_experiment(
            state,
            config.knowledge_base_id,
            experiment_id,
            exports_path=config.pheasant.exports_path,
        )
        if not removed["experiments"]:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{experiment_id} is unknown or still running; a running batch must be "
                    "cancelled before it can be pruned"
                ),
            )
        return {"pruned": experiment_id, "removed": removed}

    @app.get(
        "/evaluation/status",
        description=(
            "What a batch is doing right now — read from `/state`, not a process.\n"
            "\n"
            "This is the endpoint a progress bar polls, and the reason it reads the\n"
            "database rather than the in-process job registry is the two cases that\n"
            "actually happen: a browser talking to an API replica that did not start\n"
            "the run, and a watcher reconnecting after the container that *was*\n"
            "running it stopped. An in-memory registry answers neither.\n"
            "\n"
            "A batch whose heartbeat expired reports `interrupted`, with what it had\n"
            "finished and how far it got — never a spinner nobody will ever stop."
        ),
    )
    def evaluation_status(run: str | None = None, knowledge_base: str | None = None) -> dict:
        from pheasant.services import retrieval_quality

        return retrieval_quality.status(services, knowledge_base, run)

    @app.get(
        "/evaluation/cohorts",
        description=(
            "The query sets the last runs used, and what each one is for.\n"
            "\n"
            "Served because a reader looking at a number needs to know which\n"
            "questions produced it — and because a cohort that is empty (no anchor\n"
            "yet, no holdout yet) explains an `insufficient_evidence` far better\n"
            "than the metric can."
        ),
    )
    def evaluation_cohorts(limit: int = 20, knowledge_base: str | None = None) -> dict:
        from pheasant.evaluation import store as evaluation_store

        cohorts = evaluation_store.list_cohorts(
            state, services.knowledge_base(knowledge_base), limit=max(1, min(int(limit), 100))
        )
        return {
            "cohorts": [
                {
                    "cohort_id": cohort.cohort_id,
                    "name": cohort.name,
                    "purpose": cohort.purpose,
                    "query_count": cohort.query_count,
                    "frozen": cohort.frozen,
                    "created_at": cohort.created_at,
                    "window_start": cohort.window_start,
                    "window_end": cohort.window_end,
                }
                for cohort in cohorts
            ]
        }

    @app.get(
        "/evaluation/metrics",
        description=(
            "Per-query rows behind an aggregate: the audit trail, on demand.\n"
            "\n"
            "The report carries the aggregates; this is how a reader gets from one of\n"
            "them to the queries, ranks and proof events that produced it without\n"
            "downloading every per-query row in the document."
        ),
    )
    def evaluation_metrics(
        run: str | None = None,
        metric: str | None = None,
        cohort: str | None = None,
        variant: str | None = None,
        limit: int = 200,
        knowledge_base: str | None = None,
    ) -> dict:
        import pheasant.evaluation as evaluation
        from pheasant.evaluation import store as evaluation_store

        resolved = run
        if not resolved:
            latest = evaluation.latest_run(state, services.knowledge_base(knowledge_base))
            resolved = str(latest["run_id"]) if latest else None
        if not resolved:
            raise HTTPException(status_code=404, detail="No evaluation run has completed yet")
        return {
            "run_id": resolved,
            "results": evaluation_store.metric_rows(
                state,
                resolved,
                metric_id=metric,
                cohort_purpose=cohort,
                variant_id=variant,
                limit=max(1, min(int(limit), 1000)),
            ),
        }

    @app.get(
        "/evaluation/trend",
        description=(
            "One metric's history across snapshots, oldest first.\n"
            "\n"
            "Defaults to the anchor cohort because it is the only one whose\n"
            "membership is frozen: a rolling trend moves for two reasons at once and\n"
            'cannot separate "the region changed" from "the questions changed".'
        ),
    )
    def evaluation_trend(
        metric: str = "known_positive_reciprocal_rank",
        cohort: str = "anchor",
        variant: str = "B5",
        limit: int = 50,
        knowledge_base: str | None = None,
    ) -> dict:
        import pheasant.evaluation as evaluation

        return {
            "metric_id": metric,
            "cohort": cohort,
            "variant": variant,
            "points": evaluation.trend(
                state,
                services.knowledge_base(knowledge_base),
                metric,
                cohort_name=cohort,
                variant_id=variant,
                limit=max(1, min(int(limit), 500)),
            ),
        }

    @app.post("/artifacts/consolidate")
    def memory_consolidate() -> dict:
        from pheasant.artifacts.maintenance import run_memory_maintenance

        result = run_memory_maintenance(engine)
        if result is None:
            return {
                "skipped": (
                    "memory consolidation is disabled or no `type: memory` source is configured"
                )
            }
        audit(result["source"], "memory_consolidate", result["report"])
        return result

    @app.post(
        "/artifacts/synthesize",
        description=(
            "LLM-merge a near-duplicate memory cluster deterministic\n"
            "compaction could not resolve into one canonical record. Off by\n"
            "default (`memory.synthesis.enabled`) and never automatic — see\n"
            '`MemorySynthesisSettings`. 200 with `{"skipped": reason}` when\n'
            "synthesis is disabled, no memory source is configured, or no model\n"
            "is reachable — matching `POST /memory/consolidate`'s posture: this\n"
            "is a well-formed request the server declined by its own\n"
            "configuration, not a client error."
        ),
    )
    def memory_synthesize() -> dict:
        from pheasant.artifacts.store import MemoryStore, memory_source
        from pheasant.artifacts.synthesis import run_synthesis

        source = memory_source(config, state)
        if source is None:
            return {"skipped": "no `type: memory` source is configured"}
        records = MemoryStore(source.path).list_records()
        result = run_synthesis(engine, records, config.memory.synthesis, source)
        audit(source.name, "memory_synthesize", result)
        return result

    @app.post("/security/idp/sync")
    def idp_sync() -> dict:
        from pheasant.security.idp import run_idp_sync

        try:
            return run_idp_sync(config, state)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/security/idp/status")
    def idp_sync_status() -> dict:
        from pheasant.security.idp import idp_status

        return idp_status(config, state)

    @app.get("/jobs")
    def list_jobs(active: bool = False, limit: int = 50) -> dict:
        records = jobs.list(active_only=active, limit=limit)
        return {
            "jobs": records,
            "active_count": sum(1 for job in records if job["active"]),
        }

    @app.get(
        "/jobs/stream",
        description=(
            "Server-sent events, one per job update.\n"
            "\n"
            "The alternative — polling `/jobs` on a timer — is the wrong shape for\n"
            "something that changes hundreds of times over a few minutes and then\n"
            "not at all for an hour.\n"
            "\n"
            "Deliberately an **async** generator polling snapshots, not a sync\n"
            "generator blocking on ``queue.get(timeout=...)``. In fleet mode the\n"
            "writer is another process, so an in-process subscriber can never see\n"
            "its updates; the shared atomic snapshots are the source of truth for\n"
            "both local and remote jobs. Cancellation occurs at the next sleep."
        ),
    )
    def stream_jobs():
        import asyncio
        import json as json_module

        from starlette.responses import StreamingResponse

        poll_seconds = 1.0
        ping_every = 4.0

        async def publish():
            seen: dict[str, str] = {}
            since_ping = ping_every
            while True:
                changed = False
                for job in jobs.list(limit=50):
                    signature = json_module.dumps(job, sort_keys=True)
                    if seen.get(job["id"]) == signature:
                        continue
                    seen[job["id"]] = signature
                    changed = True
                    yield f"data: {json_module.dumps({'type': 'job', 'job': job})}\n\n"
                if changed:
                    since_ping = 0.0
                elif since_ping >= ping_every:
                    since_ping = 0.0
                    yield ": ping\n\n"
                await asyncio.sleep(poll_seconds)
                since_ping += poll_seconds

        return StreamingResponse(
            publish(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.delete("/jobs")
    def clear_finished_jobs() -> dict:
        mine = job_scope.reader() is not None
        cleared = jobs.clear()
        service = app.state.job_clear_service
        if service is not None and not mine:
            try:
                cleared += service.clear()
            except JobClearServiceError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"cleared": cleared}

    @app.delete("/jobs/{job_id}")
    def clear_job(job_id: str) -> dict:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Unknown job: {job_id}")
        if job["active"]:
            raise HTTPException(status_code=409, detail="A running job cannot be cleared")
        cleared = jobs.clear(job_id)
        service = app.state.job_clear_service
        if service is not None:
            try:
                cleared += service.clear(job_id)
            except JobClearServiceError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"cleared": cleared}

    def _authorize_job_clear_service(authorization: str | None) -> None:
        if role_policy.role is not Role.INDEXER:
            raise HTTPException(status_code=404, detail="job clear service is not enabled")
        token_env = config.ingestion.landing_service_token_env
        identity = config.security.service_identity
        if not inbound_configured(token_env, identity):
            raise HTTPException(
                status_code=503,
                detail=(
                    "The job clear service is not configured on this process: "
                    f"{token_env!r} is unset."
                ),
            )
        if inbound_method(authorization, token_env, INGESTION_LAND, identity) is None:
            raise HTTPException(status_code=401, detail="invalid job clear service token")

    @app.delete(
        JOBS_CLEAR_PATH,
        description="Remove terminal shared snapshots where the state volume is writable.",
    )
    def internal_clear_finished_jobs(
        job_id: str | None = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        _authorize_job_clear_service(authorization)
        return {"cleared": jobs.clear(job_id)}

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Unknown job: {job_id}")
        return job

    @app.get("/sync/status")
    def sync_status() -> dict:
        return {
            "sources": SourceRegistry(config, state).list_sources(),
            "checkpoints": state.list_source_checkpoints(),
        }

    @app.post(
        "/search",
        description=(
            "Transport adapter. The operation is `services.retrieval.search`.\n"
            "\n"
            "Everything that decides *what* a search returns — over-fetch, criteria,\n"
            "the memory policy, the metric, the graph generation — lives there, so\n"
            "the MCP tool of the same name cannot answer differently. What is left\n"
            "here is the two things that are genuinely HTTP's: turning a request\n"
            "model into the service's request, and recording the interaction against\n"
            "the `Request` that carried it."
        ),
    )
    def search_context(req: SearchRequest, request: Request) -> dict:
        payload = retrieval_service.search(services, req.service_request(req.query))
        record_retrieval(
            request,
            query=req.query,
            payload=payload,
            criteria={"mode": req.mode, **(payload.get("criteria") or {})},
        )
        return payload

    @app.post(
        "/search/batch",
        description=(
            "Transport adapter. The operation is `services.retrieval.search_batch`.\n"
            "\n"
            "Recorded as one interaction with no query text: the ledger's formation\n"
            "rules read a query's words against what it retrieved, and a batch's\n"
            "concatenated queries are not a query anybody asked. The merged hits are\n"
            "still recorded as served."
        ),
    )
    def search_batch(req: BatchSearchRequest, request: Request) -> dict:
        payload = retrieval_service.search_batch(
            services,
            retrieval_service.BatchSearchRequest(
                queries=tuple(req.queries),
                criteria=req.service_request(""),
                per_query=req.per_query,
            ),
        )
        record_retrieval(
            request,
            query=None,
            payload=payload,
            criteria={
                "mode": req.mode,
                "batch_queries": len(req.queries),
                **(payload.get("criteria") or {}),
            },
        )
        return payload

    @app.post(
        "/relevant-files",
        description="Transport adapter. The operation is `services.retrieval.relevant_files`.",
    )
    def relevant_files(req: SearchRequest, request: Request) -> dict:
        answer = retrieval_service.relevant_files(
            services,
            retrieval_service.FilesRequest(
                task=req.query,
                knowledge_base=req.knowledge_base,
                max_files=req.max_results,
                source_name=req.source_name,
                section=req.section,
                principal=req.principal,
                principal_groups=req.principal_groups,
                memory=req.artifact_policy,
            ),
        )
        record_retrieval(request, query=req.query, payload=answer, criteria={"mode": "hybrid"})
        return answer

    def _acl_guard(
        artifact_id: str | None,
        principal: str | None,
        principal_groups: list[str] | None = None,
    ) -> None:
        graph_service.require_readable(services, artifact_id, principal, principal_groups)

    @app.get(
        "/files/summary",
        description=(
            "Transport adapter. The operation is `services.graph.file_summary`.\n"
            "\n"
            "The ACL check moved with it: it was an HTTP-only guard, so the MCP tool\n"
            "of the same name served artifact rows without one."
        ),
    )
    def file_summary(
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
    ) -> dict:
        return graph_service.file_summary(services, path, source_name, principal)

    @app.get("/nodes/content")
    def node_content(node_id: str, principal: str | None = None) -> dict:
        graph = serving_graph
        attrs = graph.nodes.get(node_id)
        if attrs is None:
            raise HTTPException(status_code=404, detail=f"Unknown node: {node_id}")
        node = dict(attrs)
        if node.get("type") == "chunk":
            rows = state.rows(
                "SELECT artifact_id, text FROM chunks WHERE id=? LIMIT 1",
                (node_id,),
            )
            if rows:
                _acl_guard(str(rows[0]["artifact_id"]), principal)
            return {"node_id": node_id, "content": rows[0]["text"] if rows else None}
        _acl_guard(node_id, principal)
        artifact_rows = state.rows("SELECT path FROM artifacts WHERE id=? LIMIT 1", (node_id,))
        if artifact_rows:
            path = Path(artifact_rows[0]["path"])
            if path.exists() and path.is_file():
                content = read_text(path)
                if content:
                    return {"node_id": node_id, "content": content}
        rows = state.rows(
            "SELECT GROUP_CONCAT(text, '\n\n') AS content FROM "
            "(SELECT text FROM chunks WHERE artifact_id=? ORDER BY chunk_index)",
            (node_id,),
        )
        content = rows[0]["content"] if rows else None
        return {"node_id": node_id, "content": content}

    @app.get(
        "/taxonomy",
        description=(
            "The structural outline of taxonomy-enabled documents.\n"
            "\n"
            "Reads the `heading` nodes the sync emitted (it does not re-parse), so\n"
            "the tree served here is exactly what the graph and the chunks'\n"
            "`heading_path` agree on. Nests by the `level` each heading carries,\n"
            "which is the same nesting the graph's `contains` edges encode —\n"
            "rebuilt here rather than traversed so one document's outline is one\n"
            "response, in document order.\n"
            "\n"
            "`path` filters to a single document; `source` to one source. A source\n"
            "with taxonomy disabled simply has no heading nodes, so it returns an\n"
            "empty tree rather than an error."
        ),
    )
    def taxonomy(source: str | None = None, path: str | None = None, max_nodes: int = 2000) -> dict:
        from pheasant.services import fluid_cut_views

        return fluid_cut_views.outlined(
            services, lambda s, p: _outline(s, p, max_nodes), source, path
        )

    def _outline(source: str | None, path: str | None, max_nodes: int) -> dict:
        from pheasant.ingestion.taxonomy import (
            Ordinal,
            SectionHeading,
            reconcile_issues,
            taxonomy_tree,
        )

        graph_obj = serving_graph
        remote = getattr(graph_obj, "remote_taxonomy", None)
        if callable(remote):
            return remote(source=source, path=path, max_nodes=max_nodes)
        by_document: dict[str, list[SectionHeading]] = {}
        seen = 0
        max_nodes = max(1, min(max_nodes, 20_000))
        with graph_obj.reading():
            filtered = getattr(graph_obj, "filtered_nodes", None)
            nodes = (
                filtered(
                    node_type="heading",
                    source_id=source,
                    relative_path=path,
                    limit=max_nodes + 1,
                )
                if callable(filtered)
                else graph_obj.iter_nodes()
            )
            for _node_id, data in nodes:
                if data.get("type") != "heading":
                    continue
                if source and data.get("source_id") != source:
                    continue
                relative = str(data.get("relative_path") or "")
                if path and relative != path:
                    continue
                seen += 1
                if seen > max(1, max_nodes):
                    break
                parts = tuple(int(p) for p in (data.get("ordinal_parts") or []))
                ordinal = (
                    Ordinal(
                        parts=parts,
                        series=str(data.get("ordinal_series") or ""),
                        raw=str(data.get("number") or ""),
                        relative=bool(data.get("ordinal_relative")),
                        suffix=str(data.get("ordinal_suffix") or ""),
                    )
                    if parts
                    else None
                )
                by_document.setdefault(relative, []).append(
                    SectionHeading(
                        line=int(data.get("start_line") or 0),
                        level=int(data.get("level") or 1),
                        number=data.get("number"),
                        title=str(data.get("title") or ""),
                        kind=str(data.get("kind") or ""),
                        path=str(data.get("heading_path") or ""),
                        pattern_level=int(data.get("pattern_level") or 0),
                        ordinal=ordinal,
                    )
                )

        documents = []
        for relative in sorted(by_document):
            headings = sorted(by_document[relative], key=lambda h: h.line)
            issues = reconcile_issues(headings)
            documents.append(
                {
                    "relative_path": relative,
                    "heading_count": len(headings),
                    "tree": taxonomy_tree(headings),
                    "issues": issues,
                }
            )
        return {
            "documents": documents,
            "heading_count": sum(d["heading_count"] for d in documents),
            "issue_count": sum(len(d["issues"]) for d in documents),
            "truncated": seen > max(1, max_nodes),
        }

    @app.get("/graph")
    def graph(
        limit: int | None = None,
        link_limit: int | None = None,
        types: str | None = None,
        exclude_types: str | None = None,
        source: str | None = None,
    ) -> dict:
        def _set(value: str | None) -> set[str] | None:
            items = {t.strip() for t in (value or "").split(",") if t.strip()}
            return items or None

        scope = _graph_scope()
        if limit is not None and graph_views.stored(serving_graph, scope):
            shown = (_set(types), _set(exclude_types), source)
            kb_id = config.knowledge_base_id
            return graph_views.page(state, kb_id, scope, limit, link_limit, *shown)
        return graph_views.scope_node_link(
            node_link(
                serving_graph,
                node_limit=limit,
                link_limit=link_limit,
                node_types=_set(types),
                exclude_node_types=_set(exclude_types),
                source_id=source,
                **scope.wire(),
            ),
            scope,
        )

    @app.get("/graph/export/node-link-json")
    def graph_node_link() -> dict:
        scope = _graph_scope()
        if scope.artifact_ids is not None:
            return graph_views.export(state, config.knowledge_base_id, scope)
        return node_link(serving_graph)

    @app.get("/graph/export/cytoscape-json")
    def graph_cyto() -> dict:
        scope = _graph_scope()
        if scope.artifact_ids is not None:
            return graph_views.as_cytoscape(
                graph_views.export(state, config.knowledge_base_id, scope)
            )
        return cytoscape(serving_graph)

    @app.get("/graph/neighbors")
    def graph_neighbors_route(
        node_id: str,
        depth: int = 2,
        edge_types: str | None = None,
        exclude_edge_types: str | None = None,
        exclude_types: str | None = None,
        max_nodes: int | None = None,
    ) -> dict:
        types = [t for t in edge_types.split(",") if t] if edge_types else None
        payload = graph_neighbors(
            serving_graph,
            node_id,
            depth,
            types,
            max_nodes=max_nodes,
            exclude_edge_types=_edge_type_set(exclude_edge_types),
            exclude_node_types=_edge_type_set(exclude_types),
        )
        from pheasant.services.graph import _admit_private

        payload = _admit_private(state, payload, node_id)
        scope = _graph_scope()
        if scope.whole:
            return payload
        return graph_views.scope_neighbors(payload, scope, serving_graph.nodes.get(node_id))

    @app.get(
        "/graph/slice",
        description=(
            "A bounded sub-graph around a node.\n"
            "\n"
            "``exclude_edge_types`` drops edges from the *traversal*, not just the\n"
            "output — the canvas uses it to leave out `indexes`, the source→artifact\n"
            "shortcut that otherwise flattens the directory tree out of any bounded\n"
            "view of the graph."
        ),
    )
    def graph_slice_route(
        node_id: str,
        depth: int = 1,
        limit: int = 100,
        edge_types: str | None = None,
        exclude_edge_types: str | None = None,
        exclude_types: str | None = None,
    ) -> dict:
        types = [t for t in edge_types.split(",") if t] if edge_types else None
        from pheasant.services.graph import _admit_private

        return graph_views.scope_slice(
            _admit_private(
                state,
                graph_slice(
                    serving_graph,
                    node_id,
                    depth,
                    types,
                    limit,
                    exclude_edge_types=_edge_type_set(exclude_edge_types),
                    exclude_node_types=_edge_type_set(exclude_types),
                ),
                node_id,
            ),
            _graph_scope(),
        )

    def _graph_scope() -> graph_views.GraphScope:
        return graph_views.scope_for(
            state, config.knowledge_base_id, kb_scope.requested(), context=services
        )

    @app.get(
        "/graph/diagnostics",
        description=(
            "Structural health of the graph, for the full-screen workspace.\n"
            "\n"
            "Which nodes are hubs, how much is disconnected, which edge types carry\n"
            "weight -- for the knowledge base the request names, kept per published\n"
            "generation (`services/graph_views.py`), so an unchanged graph is\n"
            "summarized once rather than walked on every visit."
        ),
    )
    def graph_diagnostics(top: int = 20) -> dict:
        scope = _graph_scope()
        result = graph_views.diagnostics(
            serving_graph, scope, top, graph_views.generation_of(serving_graph, engine)
        )
        if not scope.whole and "scope" not in result:
            raise KnowledgeBaseScopeUnsupported(scope.knowledge_base or "")
        return result

    @app.get("/graph/path")
    def graph_path(source: str, target: str, max_depth: int = 8) -> dict:
        scope = _graph_scope()
        for end in (source, target) if not scope.whole else ():
            if not scope.admits((serving_graph.nodes.get(end) or {}).get("source_id")):
                raise HTTPException(status_code=404, detail=f"Unknown node: {end}")
        return graph_views.scope_path(_graph_path(source, target, max_depth), scope)

    def _graph_path(source: str, target: str, max_depth: int = 8) -> dict:
        graph_obj = serving_graph
        remote = getattr(graph_obj, "remote_path", None)
        if callable(remote):
            payload = remote(source=source, target=target, max_depth=max_depth)
            missing = payload.pop("missing", None)
            if missing:
                raise HTTPException(status_code=404, detail=f"Unknown node: {missing}")
            return payload
        if source not in graph_obj:
            raise HTTPException(status_code=404, detail=f"Unknown node: {source}")
        if target not in graph_obj:
            raise HTTPException(status_code=404, detail=f"Unknown node: {target}")
        path = _shortest_path(graph_obj, source, target, max_depth=max_depth)
        return {
            "source": source,
            "target": target,
            "found": path is not None,
            "hops": len(path) - 1 if path else None,
            "path": [
                {"node_id": node_id, **dict(graph_obj.nodes.get(node_id) or {})}
                for node_id in (path or [])
            ],
        }

    @app.get(
        "/nodes/explain",
        description="Transport adapter. The operation is `services.graph.explain_node`.",
    )
    def explain_node(node_id: str) -> dict:
        return graph_service.explain_node(services, node_id)

    def _authorize_graph_query(authorization: str | None) -> None:
        if role_policy.role is not Role.GRAPH:
            raise HTTPException(status_code=404, detail="graph query service is not enabled")
        env_name = config.graph.query_service_token_env
        identity = config.security.service_identity
        if not inbound_configured(env_name, identity):
            raise HTTPException(
                status_code=503,
                detail=f"graph query token environment variable {env_name!r} is empty",
            )
        if inbound_method(authorization, env_name, GRAPH_QUERY, identity) is None:
            raise HTTPException(status_code=401, detail="invalid graph query token")

    @app.post(
        "/internal/graph/query",
        description=(
            "Execute one graph operation where the snapshot is resident.\n"
            "\n"
            "The operation surface is intentionally query-shaped. There is no\n"
            "generic graph dump hidden behind search/neighbors, so API replicas\n"
            "cannot accidentally reconstruct and retain the full graph."
        ),
    )
    def internal_graph_query(
        req: GraphQueryRequest,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        _authorize_graph_query(authorization)
        parameters = dict(req.parameters or {})
        graph_obj = serving_graph
        operation = req.operation.strip().lower()
        if operation == "ping":
            result = {"ok": bool(state.rows("SELECT 1 AS ok", ()))}
        elif operation == "stats":
            with graph_obj.reading():
                result = {
                    "total_nodes": graph_obj.number_of_nodes(),
                    "total_links": graph_obj.number_of_edges(),
                    "node_types": graph_obj.type_counts(),
                }
        elif operation == "node":
            attrs = graph_obj.nodes.get(str(parameters.get("node_id") or ""))
            result = dict(attrs) if attrs is not None else None
        elif operation == "search":
            from pheasant.search.graph_search import search_graph

            result = search_graph(
                graph_obj,
                str(parameters.get("query") or ""),
                int(parameters.get("max_results") or 10),
                parameters.get("source_name"),
                bool(parameters.get("include_relationships", True)),
                node_index=engine.node_index,
                wasm_relationship_search=bool(parameters.get("wasm_relationship_search", False)),
                source_names=parameters.get("source_names"),
            )
        elif operation == "neighbors":
            result = graph_neighbors(
                graph_obj,
                str(parameters.get("node_id") or ""),
                int(parameters.get("depth") or 1),
                parameters.get("edge_types"),
                parameters.get("max_nodes"),
                set(parameters.get("exclude_edge_types") or []) or None,
                set(parameters.get("exclude_node_types") or []) or None,
            )
        elif operation == "neighbors_many":
            node_ids = parameters.get("node_ids")
            if not isinstance(node_ids, list) or len(node_ids) > 16:
                raise HTTPException(
                    status_code=400, detail="neighbors_many requires at most 16 nodes"
                )
            from pheasant.graph.traversal import neighbors_many

            limit = parameters.get("max_nodes")
            depth = int(parameters.get("depth") or 1)
            result = neighbors_many(graph_obj, node_ids, depth, int(limit) if limit else None)
        elif operation == "edges_batch":
            from pheasant.graph.query_service import edges_batch

            try:
                result = edges_batch(
                    graph_obj,
                    str(parameters.get("direction") or ""),
                    list(parameters.get("node_ids") or []),
                    set(parameters.get("exclude_types") or []),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        elif operation == "nodes_batch":
            from pheasant.graph.query_service import nodes_batch

            try:
                result = nodes_batch(graph_obj, list(parameters.get("node_ids") or []))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        elif operation == "slice":
            result = graph_slice(
                graph_obj,
                str(parameters.get("node_id") or ""),
                int(parameters.get("depth") or 1),
                parameters.get("edge_types"),
                int(parameters.get("limit") or 100),
                set(parameters.get("exclude_edge_types") or []) or None,
                set(parameters.get("exclude_node_types") or []) or None,
            )
        elif operation == "node_link":
            result = node_link(
                graph_obj,
                node_limit=parameters.get("node_limit"),
                link_limit=parameters.get("link_limit"),
                node_types=set(parameters.get("node_types") or []) or None,
                exclude_node_types=set(parameters.get("exclude_node_types") or []) or None,
                source_id=parameters.get("source_id"),
                source_ids=parameters.get("source_ids"),
                exclude_source_ids=parameters.get("exclude_source_ids"),
            )
        elif operation == "cytoscape":
            result = cytoscape(graph_obj)
        elif operation == "diagnostics":
            result = graph_views.diagnostics(
                graph_obj,
                graph_views.GraphScope.from_wire(parameters),
                int(parameters.get("top") or 20),
                graph_views.generation_of(graph_obj, engine),
            )
        elif operation == "taxonomy":
            result = taxonomy(
                source=parameters.get("source"),
                path=parameters.get("path"),
                max_nodes=int(parameters.get("max_nodes") or 2000),
            )
        elif operation == "path":
            source_id = str(parameters.get("source") or "")
            target_id = str(parameters.get("target") or "")
            missing = source_id if source_id not in graph_obj else None
            if missing is None and target_id not in graph_obj:
                missing = target_id
            if missing is not None:
                result = {"source": source_id, "target": target_id, "missing": missing}
            else:
                path_nodes = _shortest_path(
                    graph_obj,
                    source_id,
                    target_id,
                    max_depth=int(parameters.get("max_depth") or 8),
                )
                result = {
                    "source": source_id,
                    "target": target_id,
                    "found": path_nodes is not None,
                    "hops": len(path_nodes) - 1 if path_nodes else None,
                    "path": [
                        {"node_id": node_id, **dict(graph_obj.nodes.get(node_id) or {})}
                        for node_id in (path_nodes or [])
                    ],
                }
        elif operation == "facts":
            from pheasant.assistant.chat import collect_facts

            result = collect_facts(
                graph_obj,
                [str(item) for item in parameters.get("node_ids") or []],
                int(parameters.get("limit") or 12),
            )
        elif operation == "figures":
            from pheasant.graph.figures import collect_figures

            result = collect_figures(
                graph_obj,
                [str(item) for item in parameters.get("node_ids") or []],
                int(parameters.get("limit") or 8),
            )
        elif operation == "okf_index":
            from pheasant.graph.okf_index import collect as okf_index_collect

            result = okf_index_collect(
                graph_obj, [str(item) for item in parameters.get("artifact_ids") or []]
            )
        elif operation == "memory_coverage":
            from pheasant.services.artifact_graph import coverage

            result = coverage(
                graph_obj, [str(item) for item in parameters.get("artifact_ids") or []]
            )
        else:
            raise HTTPException(status_code=400, detail=f"unknown graph operation: {operation}")
        return {"result": result}

    @app.get("/fs/list")
    def fs_list(path: str | None = None) -> dict:
        roots = _allowed_roots(config)
        if not path:
            browse_roots = _configured_roots(config)
            return {
                "path": None,
                "parent": None,
                "roots": [str(root) for root in browse_roots],
                "entries": [
                    {
                        "name": root.name or str(root),
                        "path": str(root),
                        "is_dir": True,
                        "mounted": root.exists(),
                    }
                    for root in browse_roots
                ],
            }
        try:
            resolved = _resolve_source_path(path, config)
        except PathPolicyError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not resolved.exists() or not resolved.is_dir():
            raise HTTPException(status_code=404, detail=f"Not a directory: {resolved}")
        entries = []
        for child in sorted(resolved.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name.startswith("."):
                continue
            entries.append({"name": child.name, "path": str(child), "is_dir": child.is_dir()})
        parent = resolved.parent
        parent_allowed = config.security.allow_user_selected_source_paths or any(
            parent == r or r in parent.parents or parent == r for r in roots
        )
        return {
            "path": str(resolved),
            "parent": str(parent) if parent_allowed and parent != resolved else None,
            "roots": [str(root) for root in roots],
            "entries": entries,
        }

    @app.get("/config")
    def get_config() -> dict:
        raw_yaml = None
        path = Path(app.state.config_path)
        company = workspace_scope.is_company_caller()
        if path.exists() and not company:
            raw_yaml = path.read_text(encoding="utf-8")
        return {
            "path": "" if company else str(path),
            "effective": config_view.effective(config),
            "raw_yaml": raw_yaml,
            "profiles": profile_names(),
        }

    @app.put("/config")
    def put_config(req: ConfigWriteRequest) -> dict:
        if req.yaml_text is not None:
            try:
                data = yaml.safe_load(req.yaml_text) or {}
            except yaml.YAMLError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid YAML: {exc}") from exc
        elif req.config is not None:
            data = req.config
        else:
            raise HTTPException(status_code=400, detail="Provide config or yaml_text")
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Config root must be a mapping")
        try:
            candidate = PheasantConfig.model_validate(data)
        except (ConfigError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid config: {exc}") from exc
        from pheasant.security.authorization import require_configuration_change

        require_configuration_change(
            config.model_dump(mode="json"), candidate.model_dump(mode="json")
        )
        errors = validate_source_paths(candidate, require_exists=False)
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))
        path = Path(app.state.config_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        rendered = req.yaml_text if req.yaml_text is not None else dump_config_yaml(data)
        path.write_text(rendered, encoding="utf-8")
        audit(None, "write_config", {"path": str(path)})
        return {
            "status": "written",
            "path": str(path),
            "restart_required": True,
            "effective": candidate.model_dump(mode="json"),
        }

    store_probe_error: dict[str, str | None] = {"error": None}

    def _reload_vector_stack() -> None:
        from pheasant.search.vector_store import vector_indexer_from_config

        indexer = vector_indexer_from_config(config)
        if indexer is not None:
            try:
                indexer.store.count()
            except Exception as exc:
                store_probe_error["error"] = str(exc)
                engine.vectors = None
                search.vector = None
                raise
        store_probe_error["error"] = None
        engine.vectors = indexer
        search.vector = engine.vector_searcher()

    def _embeddings_status() -> dict:
        from pheasant.search.vector_store import (
            VECTOR_STORE_PROVIDERS,
            vector_store_available,
        )

        settings = config.search.embeddings
        vector_count = 0
        dimensions_on_disk: int | None = None
        store_error: str | None = store_probe_error["error"]
        active = engine.vectors is not None and store_error is None
        if engine.vectors is not None:
            try:
                vector_count = int(engine.vectors.store.count())
                dimensions = getattr(engine.vectors.store, "dimensions", None)
                if callable(dimensions):
                    dimensions_on_disk = dimensions()
            except Exception as exc:
                store_error = str(exc)
                active = False
        chunk_rows = state.rows("SELECT COUNT(*) AS n FROM chunks")
        chunk_count = int(chunk_rows[0]["n"]) if chunk_rows else 0
        return {
            "enabled": settings.enabled,
            "active": active,
            "provider": settings.provider,
            "model": settings.model,
            "base_url": settings.base_url,
            "api_key_env": settings.api_key_env,
            "api_key_present": bool(connection_secret(settings.api_key_env)),
            "dimensions": settings.dimensions,
            "batch_size": settings.batch_size,
            "store_provider": config.search.vector_store.provider,
            "store_path": str(config.search.vector_store.path or ""),
            "vector_count": vector_count,
            "chunk_count": chunk_count,
            "coverage": round(vector_count / chunk_count, 4) if chunk_count else 0.0,
            "dimensions_on_disk": dimensions_on_disk,
            "store_error": store_error,
            "providers": [
                {
                    "id": "stub",
                    "label": "Deterministic stub (offline)",
                    "needs_key": False,
                    "description": "No network, no model. Useful for trying semantic "
                    "search out and for tests.",
                },
                {
                    "id": "openai-spec",
                    "label": "OpenAI-spec endpoint",
                    "needs_key": True,
                    "description": "POST {base_url}/embeddings — OpenAI, or any "
                    "gateway or self-hosted server speaking the same shape.",
                },
            ],
            "store_providers": [
                {
                    "id": name,
                    "label": label,
                    "available": vector_store_available(name),
                    "hint": hint,
                }
                for name, label, hint in VECTOR_STORE_PROVIDERS
            ],
        }

    @app.get("/search/embeddings")
    def embeddings_status() -> dict:
        return _embeddings_status()

    @app.put("/search/embeddings")
    def embeddings_update(req: EmbeddingsRequest) -> dict:
        from pheasant.search.vector_store import (
            VECTOR_STORE_PROVIDERS,
            vector_store_available,
        )

        settings = config.search.embeddings
        target_store = req.store_provider or config.search.vector_store.provider
        wants_on = settings.enabled if req.enabled is None else req.enabled
        if wants_on and not vector_store_available(target_store):
            hint = next(
                (hint for name, _, hint in VECTOR_STORE_PROVIDERS if name == target_store),
                None,
            )
            raise HTTPException(
                status_code=400,
                detail=f"Vector store {target_store!r} is not available in this deployment"
                + (f" — {hint}" if hint else "")
                + ". The 'numpy' store needs no extra dependencies.",
            )
        requested = {
            "enabled": req.enabled,
            "provider": req.provider,
            "model": req.model,
            "base_url": req.base_url,
            "api_key_env": req.api_key_env,
            "dimensions": req.dimensions,
            "batch_size": req.batch_size,
        }
        changes = {
            key: value
            for key, value in requested.items()
            if value is not None or (key == "dimensions" and key in req.model_fields_set)
        }
        vector_space_change = any(
            key in changes and changes[key] != getattr(settings, key)
            for key in ("provider", "base_url", "model", "dimensions")
        ) or (
            req.store_provider is not None
            and req.store_provider != config.search.vector_store.provider
        )

        for key, value in changes.items():
            setattr(settings, key, value)
        if req.store_provider is not None:
            config.search.vector_store.provider = req.store_provider

        try:
            _reload_vector_stack()
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail=f"Could not enable embeddings: {exc}"
            ) from exc

        dropped_vectors = 0
        if vector_space_change and engine.vectors is not None:
            dropped_vectors = engine.vectors.reset()

        wrote_config = False
        if req.persist:
            payload = {
                "search": {
                    "embeddings": settings.model_dump(mode="json"),
                    "vector_store": config.search.vector_store.model_dump(mode="json"),
                }
            }
            wrote_config = _merge_into_config_file(payload)
        audit(None, "update_embeddings", {"changes": list(changes), "persisted": wrote_config})

        result = {
            "status": "updated",
            "wrote_config": wrote_config,
            "vectors_invalidated": vector_space_change,
            "vectors_dropped": dropped_vectors,
            **_embeddings_status(),
        }
        if req.reindex and engine.vectors is not None:
            result["reindex"] = _rebuild_vectors(drop_existing=False)
            state.set_fingerprint(EMBEDDING_SCOPE, embedding_fingerprint(config), utc_now())
        return result

    def _rebuild_vectors(drop_existing: bool = False) -> dict:
        if engine.vectors is None:
            raise HTTPException(
                status_code=400,
                detail=store_probe_error["error"]
                or "Embeddings are not enabled — turn them on first.",
            )
        embedded = 0
        artifacts = state.rows("SELECT id, source_id FROM artifacts ORDER BY id")
        try:
            if drop_existing:
                for source_id in {
                    str(row["source_id"])
                    for row in state.rows("SELECT DISTINCT source_id FROM artifacts")
                }:
                    engine.vectors.prune_source(source_id, set())

            for artifact in artifacts:
                chunks = state.rows(
                    "SELECT id, text, text_hash FROM chunks WHERE artifact_id=? "
                    "ORDER BY chunk_index",
                    (artifact["id"],),
                )
                if not chunks:
                    continue
                embedded += engine.vectors.index_artifact(
                    str(artifact["source_id"]),
                    str(artifact["id"]),
                    [dict(chunk) for chunk in chunks],
                )
            engine.vectors.flush()
            vector_count = int(engine.vectors.store.count())
        except (ModuleNotFoundError, ValueError) as exc:
            store_probe_error["error"] = str(exc)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        audit(None, "rebuild_vectors", {"embedded_chunks": embedded})
        return {
            "embedded_chunks": embedded,
            "artifacts_scanned": len(artifacts),
            "vector_count": vector_count,
        }

    @app.post("/search/embeddings/reindex")
    def embeddings_reindex(drop_existing: bool = False) -> dict:
        return {**_rebuild_vectors(drop_existing=drop_existing), **_embeddings_status()}

    def _merge_into_config_file(patch: dict) -> bool:
        from pheasant.config.loader import deep_merge

        path = Path(app.state.config_path)
        if not path.exists():
            return False
        yaml_error = getattr(yaml, "YAMLError", ValueError)
        try:
            existing = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except OSError as exc:
            raise HTTPException(
                status_code=409,
                detail=f"Configuration file cannot be read for persistence: {path}",
            ) from exc
        except yaml_error:
            return False
        if not isinstance(existing, dict):
            return False
        merged = deep_merge(existing, patch)
        try:
            path.write_text(dump_config_yaml(merged), encoding="utf-8")
        except OSError as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Configuration file is not writable: {path}. "
                    "Mount it read-write or save with persistence disabled."
                ),
            ) from exc
        return True

    @app.get("/config/sections")
    def config_sections() -> dict:
        effective = config_view.effective(config)
        return {
            "sections": [
                {
                    "id": name,
                    "values": effective.get(name, {}),
                    "live_applicable": live,
                    "deprecated": name == "memory",
                    "replacement": "artifacts.learning" if name == "memory" else None,
                }
                for name, live in LIVE_APPLICABLE_SECTIONS.items()
            ]
        }

    @app.patch(
        "/config/section/{section}",
        description=(
            "Validate, persist and (where safe) hot-apply one config section.\n"
            "\n"
            "Validation goes through the *whole* config rather than the section\n"
            "alone: sections are not independent (``storage`` paths derive from\n"
            "``pheasant.state_path``), and validating a fragment in isolation\n"
            "accepts combinations the loader would reject."
        ),
    )
    def patch_config_section(section: str, req: ConfigSectionRequest) -> dict:
        if section not in LIVE_APPLICABLE_SECTIONS:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown config section: {section}. Known sections: "
                + ", ".join(sorted(LIVE_APPLICABLE_SECTIONS)),
            )
        if not isinstance(req.values, dict):
            raise HTTPException(status_code=400, detail="values must be a mapping")

        from pheasant.config.loader import deep_merge

        current = config.model_dump(mode="json")
        candidate_data = deep_merge(current, {section: req.values})
        if section == "memory":
            candidate_data["artifacts"]["learning"] = candidate_data["memory"]
        try:
            candidate = PheasantConfig.model_validate(candidate_data)
        except (ConfigError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid {section}: {exc}") from exc

        from pheasant.security.authorization import require_configuration_change

        require_configuration_change(current, candidate.model_dump(mode="json"))
        live = LIVE_APPLICABLE_SECTIONS[section]
        applied = False
        if live:
            setattr(config, section, getattr(candidate, section))
            if section in {"memory", "artifacts"}:
                config.memory = candidate.memory
                config.artifacts.learning = config.memory
                search.steering_enabled = config.memory.steering_enabled
                search.default_memory_policy = config.memory.default_policy
                search.usage_tracking = config.memory.usage_tracking
                if section == "artifacts" and "taxonomy_enabled" in req.values:
                    from pheasant.services.artifact_settings import apply_taxonomy

                    apply_taxonomy(services)
            applied = True
            if section == "search":
                try:
                    _reload_vector_stack()
                except Exception as exc:
                    logger.warning("search section applied but vectors not reloaded: %s", exc)
        wrote = False
        if req.persist:
            wrote = _merge_into_config_file({section: req.values})
        audit(None, "patch_config_section", {"section": section, "persisted": wrote})
        return {
            "status": "updated",
            "section": section,
            "applied": applied,
            "restart_required": not live,
            "wrote_config": wrote,
            "values": candidate.model_dump(mode="json").get(section, {}),
        }

    @app.get("/knowledge-base")
    def knowledge_base() -> dict:
        return {
            "id": config.knowledge_base_id,
            "name": config.pheasant.name,
            "display_name": config.knowledge_base_name,
            "description": config.pheasant.description,
            "environment": config.pheasant.environment,
            "version": __version__,
            "state_path": str(config.pheasant.state_path),
            "config_path": str(app.state.config_path),
        }

    @app.put(
        "/knowledge-base",
        description=(
            "Edit this knowledge base's identity.\n"
            "\n"
            "``description`` is free to change. ``name`` is not cosmetic — it *is*\n"
            "``kb_id``: the graph's root node id, the key every stable artifact ID\n"
            "hangs off, and the identity a Synapse router routes to (CLAUDE.md §4\n"
            "rule 3). Renaming is allowed, but it is reported as what it is: the\n"
            "existing graph belongs to the old name and a full re-index is needed\n"
            "to rebuild it under the new one. Silently accepting the rename and\n"
            "leaving an orphaned graph behind would be the actual bug."
        ),
    )
    def update_knowledge_base(req: KnowledgeBaseRequest) -> dict:
        changes: dict = {}
        if req.description is not None:
            config.pheasant.description = req.description
            changes["description"] = req.description
        rename = None
        if req.name is not None and req.name != config.pheasant.name:
            previous = config.pheasant.name
            if not req.name.strip():
                raise HTTPException(status_code=400, detail="name must not be empty")
            changes["name"] = req.name
            rename = {
                "previous": previous,
                "current": req.name,
                "reindex_required": True,
                "detail": (
                    f"The indexed graph is stored under {previous!r}. Run a full "
                    f"sync (`pheasant sync --all --mode full`) to rebuild it under "
                    f"{req.name!r}; until then this knowledge base will look empty."
                ),
            }
        if not changes:
            return {"status": "unchanged", **knowledge_base()}
        wrote = False
        if req.persist:
            wrote = _merge_into_config_file({"pheasant": changes})
        if rename:
            config.pheasant.name = rename["previous"]
        audit(None, "update_knowledge_base", {"changes": sorted(changes), "persisted": wrote})
        return {
            "status": "updated",
            "changed": sorted(changes),
            "wrote_config": wrote,
            "restart_required": rename is not None,
            "rename": rename,
            **knowledge_base(),
        }

    @app.get("/config/effective")
    def config_effective(profile: str = "quickstart") -> dict:
        try:
            return effective_config_dict(app.state.config_path, profile, {})
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/overview")
    def overview() -> dict:
        from pheasant.services import fluid_cut, fluid_cut_views

        if (cut := fluid_cut.cut_for(services, None)) is not None:
            page = fluid_cut_views.page_overview(services, cut)
            rows = _with_sync_state(fluid_cut_views.sources(services, cut))
            return {**page, "sources": rows, "version": __version__}
        graph_obj = serving_graph
        with graph_obj.reading():
            counts = graph_obj.type_counts()
            total_nodes = graph_obj.number_of_nodes()
            total_links = graph_obj.number_of_edges()
        from pheasant.services import kb_scope

        kb_id = services.knowledge_base(None)
        registered = _with_sync_state(
            SourceRegistry(config, state).list_sources(limit=10_000, knowledge_base=kb_id)
        )
        owned, owned_params = kb_scope.artifact_clause(services, kb_id, "source_id")
        artifacts = state.rows(
            f"SELECT COUNT(*) AS n FROM artifacts WHERE 1=1{owned}", tuple(owned_params)
        )
        chunks = state.rows(
            f"SELECT COUNT(*) AS n FROM chunks WHERE 1=1{owned}", tuple(owned_params)
        )
        indexed = int(artifacts[0]["n"]) if artifacts else 0
        structural = counts.get("knowledge_base", 0) + counts.get("source", 0)
        return {
            "knowledge_base": config.knowledge_base_id,
            "name": config.pheasant.name,
            "description": config.pheasant.description,
            "version": __version__,
            "sources": registered,
            "source_count": len(registered),
            "indexed_artifacts": indexed,
            "chunk_count": int(chunks[0]["n"]) if chunks else 0,
            "node_counts": counts,
            "total_nodes": total_nodes,
            "total_links": total_links,
            "has_content": total_nodes > structural and indexed > 0,
            "config_path": str(app.state.config_path),
        }

    @app.get("/assistant/status")
    def assistant_status(session_id: str | None = None) -> dict:
        from pheasant.assistant.keywords import keyword_catalog
        from pheasant.assistant.providers import PROVIDERS, resolve_auto_provider

        settings = config.assistant
        providers = [
            {
                "id": spec.id,
                "label": spec.label,
                "default_model": spec.default_model,
                "api_key_env": spec.api_key_env,
                "key_hint": spec.key_hint,
                "env_key_present": bool(connection_secret(spec.api_key_env)),
            }
            for spec in PROVIDERS.values()
        ]
        from pheasant.assistant.chat import resolve_provider

        credential = app.state.session_keys.get(session_id)
        configured = settings.provider
        if configured == "auto":
            configured = resolve_auto_provider(connection_environment())
        selected = resolve_provider(config, credential, connection_environment())
        return {
            "enabled": settings.enabled,
            "providers": providers,
            "configured_provider": configured,
            "configured_model": settings.model,
            "allow_session_keys": settings.allow_session_keys,
            "session": credential.redacted() if credential else None,
            "ready": selected is not None,
            "credential_source": selected.get("source") if selected else None,
            "keywords": keyword_catalog(settings) + live_sources.keyword_rows(services),
        }

    @app.post(
        "/assistant/key",
        description=(
            "Hold a user-supplied key in memory for this session only.\n"
            "\n"
            "The key never leaves this process: not to disk, not to the config,\n"
            "not into any response body. The caller gets an opaque session id."
        ),
    )
    def assistant_key(req: AssistantKeyRequest) -> dict:
        from pheasant.assistant.providers import PROVIDERS

        if not config.assistant.allow_session_keys:
            raise HTTPException(
                status_code=403,
                detail="Session-supplied API keys are disabled (assistant.allow_session_keys)",
            )
        if req.provider not in PROVIDERS:
            raise HTTPException(status_code=400, detail=f"Unknown provider: {req.provider}")
        if not req.api_key.strip():
            raise HTTPException(status_code=400, detail="API key must not be empty")
        token, credential = app.state.session_keys.put(
            req.provider,
            req.api_key.strip(),
            model=req.model,
            base_url=req.base_url,
        )
        return {"session_id": token, "session": credential.redacted()}

    @app.delete("/assistant/key")
    def assistant_key_revoke(session_id: str | None = None) -> dict:
        return {"revoked": app.state.session_keys.revoke(session_id)}

    register_assistant_routes(
        app,
        services=services,
        session_keys=lambda: app.state.session_keys,
        stream_rows=StreamRows(interaction_buffer, record_retrieval),
    )

    def _retrieval_payload() -> dict:
        from pheasant.assistant.workflows.agentic import DEFAULTS as AGENTIC_DEFAULTS

        settings = config.assistant.retrieval
        return {
            "retrieval": settings.model_dump(mode="json"),
            "effective": {
                **settings.as_options(),
                **{
                    key: value
                    for key, value in (config.assistant.workflow_options or {}).items()
                    if not isinstance(value, dict)
                },
            },
            "workflow_options": dict(config.assistant.workflow_options or {}),
            "defaults": AGENTIC_DEFAULTS,
            "field_help": RETRIEVAL_FIELD_HELP,
        }

    @app.get("/assistant/retrieval")
    def assistant_retrieval() -> dict:
        return _retrieval_payload()

    @app.put("/assistant/retrieval")
    def assistant_retrieval_update(req: RetrievalRequest) -> dict:
        settings = config.assistant.retrieval
        changes = req.model_dump(exclude={"persist"}, exclude_none=True)
        if "grader_model" in req.model_fields_set:
            changes["grader_model"] = req.grader_model
        previous = {key: getattr(settings, key) for key in changes}
        for key, value in changes.items():
            setattr(settings, key, value)
        wrote = False
        try:
            if req.persist and changes:
                wrote = _merge_into_config_file(
                    {"assistant": {"retrieval": settings.model_dump(mode="json")}}
                )
        except HTTPException:
            for key, value in previous.items():
                setattr(settings, key, value)
            raise
        audit(None, "update_retrieval", {"changes": sorted(changes), "persisted": wrote})
        return {
            "status": "updated",
            "changed": sorted(changes),
            "wrote_config": wrote,
            "applied": True,
            **_retrieval_payload(),
        }

    @app.get(
        "/assistant/workflows",
        description="Every question-answering workflow this deployment can run.",
    )
    def assistant_workflows() -> dict:
        from pheasant.assistant.chat import resolve_provider
        from pheasant.assistant.workflows import (
            langgraph_available,
            list_workflows,
            resolve_workflow_name,
        )
        from pheasant.assistant.workflows.agentic import DEFAULTS as AGENTIC_DEFAULTS

        selected = resolve_provider(config, None, connection_environment())
        return {
            "workflows": list_workflows(),
            "configured": config.assistant.workflow,
            "active": resolve_workflow_name(
                config.assistant.workflow, has_llm=selected is not None
            ),
            "agent_extra_installed": langgraph_available(),
            "options": dict(config.assistant.workflow_options or {}),
            "option_defaults": {"agentic": AGENTIC_DEFAULTS},
        }

    @app.get("/mcp/info")
    def mcp_info(request: Request) -> dict:
        from pheasant.api.mcp_connect import connection_info, request_origin
        from pheasant.services import my_agent

        return connection_info(
            config,
            identity_service,
            origin=request_origin(request.headers, request.url.scheme, request.url.netloc),
            config_path=str(app.state.config_path),
            tools=_mcp_tool_summaries(),
            knowledge_base=kb_scope.requested() or config.knowledge_base_id,
            own_tools=my_agent.tools_on(services),
        )

    @app.post("/sources/quick-add")
    def quick_add(req: QuickAddRequest) -> dict:
        from pheasant.services.errors import InvalidRequest
        from pheasant.services.quick_add import AddTargetRequest, add_many, add_targets

        try:
            adding = AddTargetRequest(
                target=req.target,
                name=req.name,
                split=req.split,
                taxonomy=req.taxonomy,
                connection=req.connection,
            )
            registered = (
                add_many(services, adding, req.targets)
                if req.targets
                else add_targets(services, adding)
            )
        except ServiceError as exc:
            status = 400 if isinstance(exc, InvalidRequest) else exc.status
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        created = registered["sources"]
        extended = set(registered["extended"])

        results = []
        syncing: list[str] = []
        job_ids: list[str] = []
        tokens: list[dict[str, Any]] = []
        queued_tasks: list[str] = []
        if req.sync_now:
            if req.wait:
                for entry in created:
                    try:
                        results.extend(_index(entry["name"], req.sync_mode)["results"])
                    except Exception as exc:
                        results.append(
                            {"source_id": entry["name"], "status": "error", "error": str(exc)}
                        )
            else:
                for entry in created:
                    tokens.append(visibility.issue(state, entry["name"]))
                    job_id, queued = _start_background_sync(entry["name"], req.sync_mode)
                    if job_id:
                        job_ids.append(job_id)
                    queued_tasks.extend(queued)
                    syncing.append(entry["name"])
        return {
            "status": registered["status"],
            "sources": created,
            "extended": sorted(extended),
            **({"refused": registered["refused"]} if req.targets else {}),
            "sync_results": results,
            "syncing": syncing,
            "job_ids": job_ids,
            "queued_tasks": queued_tasks,
            "visibility": tokens,
        }

    register_artifact_routes(app, services=services)
    register_draft_routes(app, services=services)
    start_fluid_upkeep(app, services=services)
    register_web_research_routes(app, services=services)
    register_exa_routes(app, services=services)
    register_setting_scope_routes(app, services=services)
    register_answer_routes(app, services=services)
    register_guard_routes(app, services=services)
    register_watch_routes(app, services=services)
    register_team_routes(
        app,
        services=services,
        start_sync=lambda name: _start_sync_receipt(name),
    )
    register_knowledge_base_routes(app, services=services, remove_source=remove_source)
    register_pack_routes(app, services=services)
    register_a2a_routes(app, services=services, remove_source=remove_source)

    if mcp_asgi_app is not None:

        @app.api_route(
            "/mcp",
            methods=["GET", "POST", "DELETE"],
            include_in_schema=False,
            description=(
                "Send the slash-less form to the mount, preserving method + body.\n"
                "\n"
                "Starlette's ``Mount`` only matches paths that continue past the\n"
                "prefix, so the ``/mcp`` we advertise would 405 while ``/mcp/``\n"
                "worked. 307 (not 302) is what keeps a POST a POST and carries the\n"
                "JSON-RPC body with it."
            ),
        )
        async def _mcp_no_slash():
            from starlette.responses import RedirectResponse

            return RedirectResponse(url="/mcp/", status_code=307)

        app.mount("/mcp", mcp_asgi_app)
    from pheasant.api.authorization import install_authorization

    register_extension_routes(app, services)
    from pheasant.api.desk_calls import fill_desk

    fill_desk(services.desk, app)
    install_authorization(app)
    _mount_ui(app, config)
    install_knowledge_base_binding(app, services=services)
    return app


def _mcp_tool_summaries() -> list[dict]:
    from pheasant.mcp_server.descriptions import FACADE_SUMMARIES
    from pheasant.mcp_server.tools import PheasantTools

    summaries = []
    for name in sorted(dir(PheasantTools)):
        if name.startswith("_"):
            continue
        member = getattr(PheasantTools, name, None)
        if not callable(member):
            continue
        summaries.append({"name": name, "description": FACADE_SUMMARIES.get(name, "")})
    return summaries


def _mcp_asgi_app(config: PheasantConfig, vector: Any = None):
    try:
        from pheasant.mcp_server.server import streamable_http_app

        return streamable_http_app(config, vector)
    except Exception:  # pragma: no cover - depends on the optional [mcp] extra
        logger.warning("MCP streamable-http app unavailable; /mcp not mounted", exc_info=True)
        return None


UI_ROUTES = frozenset(
    {
        "/activity",
        "/agent",
        "/graph",
        "/artifacts",
        "/watches",
        "/wiki",
        "/schedules",
        "/evaluation",
        "/tuning",
        "/sources",
        "/syncs",
        "/config",
        "/admin",
        "/workspace",
        "/builder",
        "/boards",
        "/gaps",
    }
)


def is_ui_route(path: str) -> bool:
    return path in UI_ROUTES or path in extension_ui_routes()


def is_document_navigation(request: Request) -> bool:
    mode = request.headers.get("sec-fetch-mode")
    if mode is not None:
        return mode == "navigate"
    accept = request.headers.get("accept", "")
    return accept.split(",", 1)[0].strip().lower() == "text/html"


def _mount_ui(app: FastAPI, config: PheasantConfig) -> None:
    app.state.ui_dist = None
    if not config.server.ui.enabled:
        return
    dist = os.environ.get("PHEASANT_UI_DIST")
    candidates = [Path(dist)] if dist else []
    candidates.append(Path(__file__).resolve().parents[3] / "ui" / "dist")
    target = next((c for c in candidates if c.exists() and c.is_dir()), None)
    if target is None:
        return
    from pheasant.api.ui_files import UiFiles

    app.mount("/", UiFiles(app=app, directory=str(target)), name="ui")
    app.state.ui_dist = str(target)

    index = target / "index.html"

    @app.middleware("http")
    async def _ui_api_prefix(request: Request, call_next: Any) -> Response:
        path = request.scope.get("path", "")
        if path.startswith("/api/") and not path.startswith("/api/internal/"):
            request.scope["path"] = path[4:]
            raw_path = request.scope.get("raw_path")
            if isinstance(raw_path, bytes) and raw_path.startswith(b"/api/"):
                request.scope["raw_path"] = raw_path[4:]
        return await call_next(request)

    @app.middleware("http")
    async def _ui_navigation(request: Request, call_next: Any) -> Response:
        path = request.url.path.rstrip("/") or "/"
        if request.method == "GET" and is_ui_route(path) and is_document_navigation(request):
            return FileResponse(index)
        return await call_next(request)

    @app.exception_handler(404)
    async def _spa_fallback(request: Request, exc: Any) -> Response:
        accepts_html = "text/html" in request.headers.get("accept", "")
        looks_like_a_file = "." in request.url.path.rsplit("/", 1)[-1]
        if request.method == "GET" and accepts_html and not looks_like_a_file:
            return FileResponse(index)
        return JSONResponse({"detail": getattr(exc, "detail", "Not Found")}, status_code=404)

    logger.info("Serving pheasant UI bundle from %s", target)
