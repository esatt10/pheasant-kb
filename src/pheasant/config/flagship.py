from __future__ import annotations

import copy
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

FLAGSHIP = "flagship"
STANDALONE = "standalone"
DEFAULTS_PROFILES = (FLAGSHIP, STANDALONE)
DEFAULTS_ENV = "PHEASANT_DEFAULTS"

_SELECTED: ContextVar[str | None] = ContextVar("pheasant_defaults", default=None)


def resolve_defaults(explicit: Any = None) -> str:
    for candidate in (explicit, _SELECTED.get(), os.environ.get(DEFAULTS_ENV)):
        if candidate in (None, ""):
            continue
        value = str(candidate).strip().lower()
        if value not in DEFAULTS_PROFILES:
            raise ValueError(
                f"defaults must be one of {', '.join(DEFAULTS_PROFILES)}, not {candidate!r}"
                f" (set by pheasant.defaults or {DEFAULTS_ENV})"
            )
        return value
    return FLAGSHIP


@contextmanager
def using_defaults(profile: str | None) -> Iterator[None]:
    token = _SELECTED.set(resolve_defaults(profile) if profile else _SELECTED.get())
    try:
        yield
    finally:
        _SELECTED.reset(token)


def with_table_defaults(data: dict[str, Any]) -> tuple[dict[str, Any], str]:
    identity = data.get("pheasant") if isinstance(data.get("pheasant"), dict) else {}
    table = resolve_defaults(identity.get("defaults"))
    return (with_flagship_defaults(data) if table == FLAGSHIP else data), table


def default_config(table: str | None = None) -> Any:
    from pheasant.config.schema import PheasantConfig

    with using_defaults(table):
        return PheasantConfig.model_validate({})


def default_config_data(table: str | None = None) -> dict[str, Any]:
    data = default_config(table).model_dump(mode="json")
    for key in ("graph_path", "manifest_path"):
        data["storage"][key] = None
    return data


def with_flagship_defaults(data: dict[str, Any]) -> dict[str, Any]:
    return _merge(copy.deepcopy(FLAGSHIP_DEFAULTS), data)


def _merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = _merge(base[key], value)
        else:
            base[key] = value
    return base


FLAGSHIP_DEFAULTS: dict[str, Any] = {
    "pheasant": {
        "name": "pheasant-kb",
        "description": "pheasant-kb: the flagship stack. PostgreSQL, NATS "
        "JetStream, a graph service, gRPC preparation workers, "
        "LanceDB, GPT-6 Luna, taxonomy and durable memory",
        "environment": "compose",
    },
    "server": {
        "mcp": {
            "max_request_body_size_mb": 128,
            "transports": {"stdio": False, "streamable_http": True, "sse": False},
        },
        "api": {
            "max_concurrent_requests": 64,
            "drain_seconds": 20,
            "cors_origins": [
                "http://localhost:5173",
                "http://127.0.0.1:5173",
                "http://localhost:8765",
                "http://127.0.0.1:8765",
                "http://localhost:8080",
                "http://127.0.0.1:8080",
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                "http://api:8765",
                "http://host.docker.internal:8765",
            ],
        },
    },
    "storage": {
        "backend": "postgres",
        "pool_size": 16,
        "graph_checkpoint_seconds": 120,
        "graph_checkpoint_max_seconds": 300,
        "max_state_size_gb": 0,
        "row_security": True,
    },
    "upkeep": {"restart_when_stuck": True},
    "wiki": {"enabled": True},
    "search": {
        "max_results_default": 100,
        "embeddings": {
            "enabled": True,
            "dimensions": 1536,
            "batch_size": 128,
            "query_timeout_seconds": 1.0,
            "query_max_retries": 0,
            "query_rate_limit_max_wait_seconds": 0.0,
            "max_retries": 10,
            "retry_backoff_seconds": 2.0,
            "rate_limit_max_wait_seconds": 900.0,
        },
        "vector_store": {"path": "/state/vectors", "resident": True, "ann_index": "ivf_hnsw_sq"},
        "wasm_relationship_search": True,
    },
    "ingestion": {
        "captioner": {"provider": "openai-spec", "model": "gpt-6-luna"},
        "transcriber": {"provider": "openai-spec"},
        "extractor": {"html_text": True},
        "landing_service_url": "http://indexer:8765",
    },
    "sync": {
        "watcher": {"max_watch_paths": 20000, "debounce_ms": 250, "batch_window_ms": 1000},
        "limits": {"max_files": None, "max_total_mb": None},
        "source_processing": {
            "chunk_max_chars": 2000,
            "taxonomy_enabled": True,
            "chunk_strategy": "auto",
        },
        "concurrency": {
            "max_parallel_files": 16,
            "max_parallel_embeddings": 8,
            "index_lanes": 4,
            "live_lanes": 1,
            "file_executor": "remote",
            "remote_worker_urls": ["grpc://worker:8766"],
            "remote_worker_enabled": True,
            "remote_worker_batch_size": 16,
            "remote_worker_max_inflight_batches": 8,
            "worker_transport": "grpc",
            "lock_timeout_seconds": 300,
        },
        "queue": {
            "enabled": True,
            "backend": "nats",
            "max_attempts": 5,
            "nats_servers": ["nats://nats:4222"],
        },
    },
    "graph": {
        "wasm_cross_source_resolution": True,
        "query_service_url": "http://graph:8765",
        "max_nodes": None,
    },
    "security": {
        "allow_workspace_roots": ["/workspace", "/memory", "/state", "/exports", "/data"],
        "allow_user_selected_source_paths": False,
        "acl_enforced": True,
        "content_guard": {"enabled": True},
    },
    "memory": {
        "default_policy": "prefer",
        "steering_enabled": True,
        "usage_tracking": True,
        "about_max_targets": 12,
        "gaps": {"enabled": True},
    },
    "assistant": {
        "provider": "openai",
        "model": "gpt-6-luna",
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "allow_session_keys": False,
        "max_context_chunks": 16,
        "max_output_tokens": 16384,
        "request_timeout_seconds": 300.0,
        "max_facts": 16,
        "workflow": "agentic",
        "workflow_options": {
            "agentic": {
                "staged_retrieval": True,
                "combine_grade_and_answer": True,
                "defer_graph_until_insufficient": True,
                "output_tokens_by_depth": {"short": 512, "medium": 1024},
                "answer_max_words": {"short": 150, "medium": 400},
                "compose_options": {
                    "planned_queries": 24,
                    "followup_queries": 4,
                    "per_query_results": 10,
                    "max_context_passages": 64,
                    "passages_per_document": "auto",
                    "document_fraction": 0.25,
                    "document_floor": 2,
                    "document_window_share": 0.75,
                    "scale_document_chars": True,
                    "chars_per_passage": 4000,
                    "context_budget_chars": 400000,
                    "max_output_tokens": 24000,
                },
            }
        },
        "latency": {"max_concurrent_answers": 16},
        "conflicts": {"mode": "on"},
        "reranker": {"mode": "auto"},
        "reuse": {"mode": "auto"},
        "retrieval": {
            "max_rounds": 2,
            "per_query_results": 10,
            "max_context_passages": 16,
            "retrieval_modes": ["hybrid", "graph", "vector"],
            "grader_model": "gpt-6-luna",
            "max_facts": 16,
        },
    },
    "evaluation": {"enabled": True},
    "tuning": {"enabled": True},
    "observability": {
        "interactions": {"enabled": True, "queue": {"enabled": True, "backend": "nats"}},
        "otlp_endpoint": "",
    },
    "readiness": {"enabled": True, "corpus_denylist": ["benchmark/*", "*.answers.json"]},
    "sources": [
        {
            "name": "uploads",
            "type": "document_folder",
            "path": "/state/uploads/uploads",
            "enabled": True,
            "include": ["**/*"],
            "sync": {
                "on_startup": True,
                "on_file_change": "debounce",
                "on_git_commit": True,
                "interval_seconds": None,
            },
        },
    ],
}


def defaults_table() -> str:
    import json

    from pheasant.config.schema import PheasantConfig

    standalone = PheasantConfig().model_dump(mode="json")

    def leaves(data: dict[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
        for key, value in data.items():
            dotted = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict) and value and not dotted.endswith("transports"):
                yield from leaves(value, dotted)
            else:
                yield dotted, value

    def lookup(dotted: str) -> Any:
        cursor: Any = standalone
        for part in dotted.split("."):
            cursor = cursor.get(part) if isinstance(cursor, dict) else None
        return cursor

    def reference_paths(value: Any) -> Any:
        if isinstance(value, list):
            return [reference_paths(item) for item in value]
        if isinstance(value, dict):
            return {key: reference_paths(item) for key, item in value.items()}
        if isinstance(value, str) and value.startswith("\\"):
            return value.replace("\\", "/")
        return value

    def cell(value: Any) -> str:
        if value is None:
            return "unset"
        value = reference_paths(value)
        text = json.dumps(value) if not isinstance(value, str) else value
        return f"`{text}`".replace("|", "\\|")

    rows = ["| Key | pheasant-kb (default) | standalone |", "|---|---|---|"]
    for dotted, value in leaves({k: v for k, v in FLAGSHIP_DEFAULTS.items() if k != "sources"}):
        rows.append(f"| `{dotted}` | {cell(value)} | {cell(lookup(dotted))} |")
    names = ", ".join(f"`{source['name']}`" for source in FLAGSHIP_DEFAULTS["sources"])
    rows.append(f"| `sources` | {names} | none |")
    return "\n".join(rows) + "\n"
