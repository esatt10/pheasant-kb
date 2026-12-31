from __future__ import annotations

import re
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any, get_args, get_origin, get_type_hints

from pheasant.config.a2a import A2ASettings
from pheasant.config.agents import AgentsSettings
from pheasant.config.artifact_learning import (
    MemoryFormationSettings as MemoryFormationSettings,
)
from pheasant.config.artifact_learning import (
    MemorySettings as MemorySettings,
)
from pheasant.config.artifact_learning import (
    MemorySynthesisSettings as MemorySynthesisSettings,
)
from pheasant.config.assistant_answers import AssistantConflictSettings, AssistantReuseSettings
from pheasant.config.assistant_decisions import AssistantDecisionsSettings
from pheasant.config.assistant_reranker import AssistantRerankerSettings
from pheasant.config.assistant_speech import AssistantSpeechSettings
from pheasant.config.assistant_voice import AssistantVoiceSettings
from pheasant.config.assistant_web import AssistantWebSettings
from pheasant.config.connections import ConnectionSettings
from pheasant.config.content_guard import ContentGuardSettings
from pheasant.config.exa_webset import ExaWebsetSettings
from pheasant.config.exclusions import (
    DEFAULT_EXCLUDES as DEFAULT_EXCLUDES,
)
from pheasant.config.exclusions import (
    NOISE_EXCLUDES as NOISE_EXCLUDES,
)
from pheasant.config.exclusions import (
    SECRET_EXCLUDES as SECRET_EXCLUDES,
)
from pheasant.config.flagship import with_table_defaults
from pheasant.config.fleet import FleetSettings
from pheasant.config.identity import (
    ApiAuthSettings,
    EntraSettings,
    IdPSettings,
    ServiceIdentitySettings,
)
from pheasant.config.knowledge_bases import KnowledgeBaseSettings
from pheasant.config.live_sources import LiveSearchSettings, LiveSourceSettings
from pheasant.config.media import MediaSettings
from pheasant.config.model import ModelMixin
from pheasant.config.models import ModelsSettings
from pheasant.config.outbound import OutboundSettings
from pheasant.config.retired import resolve_source_type
from pheasant.config.sharing import PackSourceSettings, SourceSharingSettings
from pheasant.config.upkeep import UpkeepSettings
from pheasant.config.vector_store import VectorStoreSettings  # noqa: F401 - re-exported
from pheasant.config.wiki import WikiSettings
from pheasant.ingestion.content_types import default_include_globs


class SourceType(StrEnum):
    repository = "repository"
    markdown_folder = "markdown_folder"
    document_folder = "document_folder"
    web_collection = "web_collection"
    single_file = "single_file"
    api = "api"
    memory = "memory"
    artifact = "artifact"


class PluginSourceType(str):
    @property
    def value(self) -> str:
        return str(self)


DEFAULT_INCLUDES: tuple[str, ...] = default_include_globs()

PLACEHOLDER_SOURCE_PATH = "/unused"

FILESYSTEM_SOURCE_TYPES = frozenset(
    {
        SourceType.repository,
        SourceType.markdown_folder,
        SourceType.document_folder,
        SourceType.single_file,
        SourceType.memory,
        SourceType.artifact,
    }
)


_TRUTHY = {"true", "yes", "on", "1"}
_FALSY = {"false", "no", "off", "0"}


@cache
def _field_types(dc: type) -> dict[str, Any]:
    return get_type_hints(dc)


def _model_type(annotation: Any) -> type | None:
    if get_origin(annotation) in {list, tuple, dict, set}:
        return None
    for candidate in get_args(annotation) or (annotation,):
        if isinstance(candidate, type) and issubclass(candidate, ModelMixin):
            return candidate
    return None


def _is_path(annotation: Any) -> bool:
    if get_origin(annotation) is list:
        return False
    return any(candidate is Path for candidate in (get_args(annotation) or (annotation,)))


def _is_path_list(annotation: Any) -> bool:
    return get_origin(annotation) is list and get_args(annotation)[:1] == (Path,)


def _build(annotation: Any, raw: Any) -> Any:
    model = _model_type(annotation)
    if model is not None:
        if not isinstance(raw, dict):
            return raw if isinstance(raw, model) else model()
        values = dict(raw)
        _coerce_scalar_fields(model, values)
        hints = _field_types(model)
        return model(
            **{
                name: _build(hints[name], value)
                for name, value in values.items()
                if name in model.__dataclass_fields__
            }
        )
    if raw is None:
        return None
    if get_origin(annotation) is list:
        item = _model_type(get_args(annotation)[0])
        if item is not None:
            return [
                _build(item, entry) if isinstance(entry, dict) else entry for entry in raw or []
            ]
    if _is_path(annotation):
        return Path(raw)
    if _is_path_list(annotation):
        return [Path(item) for item in raw or []]
    return raw


def _coerce_scalar_fields(dc: type, raw: dict[str, Any]) -> None:
    for f in dataclass_fields(dc):
        if f.name not in raw or raw[f.name] is None:
            continue
        annotation = f.type if isinstance(f.type, str) else getattr(f.type, "__name__", "")
        base = annotation.replace(" ", "").removesuffix("|None")
        value = raw[f.name]
        try:
            if base == "int" and not isinstance(value, bool) and not isinstance(value, int):
                raw[f.name] = int(value)
            elif base == "float" and not isinstance(value, (int, float)):
                raw[f.name] = float(value)
            elif base == "bool" and not isinstance(value, bool):
                text = str(value).strip().lower()
                if text in _TRUTHY:
                    raw[f.name] = True
                elif text in _FALSY:
                    raw[f.name] = False
                else:
                    raise ValueError(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{dc.__name__}.{f.name} expects {base}, got {value!r}") from exc


@dataclass
class PheasantSettings(ModelMixin):
    name: str = "local-pheasant"
    display_name: str | None = None
    description: str = "Lightweight MCP knowledge graph and retrieval server"
    environment: str = "local"
    log_level: str = "INFO"
    state_path: Path = Path("/state")
    workspace_root: Path = Path("/workspace")
    exports_path: Path = Path("/exports")
    defaults: str | None = None


@dataclass
class McpSettings(ModelMixin):
    enabled: bool = True
    max_request_body_size_mb: int = 64
    transports: dict[str, bool] = field(
        default_factory=lambda: {"stdio": True, "streamable_http": True, "sse": False}
    )

    def __post_init__(self) -> None:
        if self.max_request_body_size_mb <= 0:
            raise ValueError("server.mcp.max_request_body_size_mb must be positive")


@dataclass
class ApiSettings(ModelMixin):
    enabled: bool = True
    openapi: bool = True
    cors_origins: list[str] = field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8765",
            "http://127.0.0.1:8765",
            "http://localhost:8080",
            "http://127.0.0.1:8080",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]
    )
    cors_allow_all_origins: bool = False
    max_concurrent_requests: int = 0
    drain_seconds: int = 0
    graph_refresh_seconds: int = 30


@dataclass
class UiSettings(ModelMixin):
    enabled: bool = True
    graph_visualization: bool = True


@dataclass
class ServerSettings(ModelMixin):
    host: str = "0.0.0.0"
    port: int = 8765
    role: str = "all"
    mcp: McpSettings = field(default_factory=McpSettings)
    api: ApiSettings = field(default_factory=ApiSettings)
    ui: UiSettings = field(default_factory=UiSettings)
    a2a: A2ASettings = field(default_factory=A2ASettings)


@dataclass
class HistorySettings(ModelMixin):
    enabled: bool = True
    keep_days: int | None = 365

    def __post_init__(self) -> None:
        if self.keep_days is not None and self.keep_days < 1:
            raise ValueError("storage.history.keep_days must be 1 or more, or null to keep all")


@dataclass
class StorageSettings(ModelMixin):
    graph_format: str = "rows"
    graph_snapshots: bool = True
    graph_snapshot_interval_seconds: int = 900
    graph_checkpoint_seconds: int = 60
    checkpoint_mtbf_seconds: int = 86_400
    graph_checkpoint_max_seconds: int = 1_800
    compression: str = "zstd"
    graph_path: Path | None = None
    manifest_path: Path | None = None
    max_state_size_gb: float = 0
    knowledge_base_limit_gb: float | None = None

    backend: str = "postgres"
    dsn_env: str = "PHEASANT_DATABASE_URL"
    pool_size: int = 10
    lexical_index: str = "pg_textsearch"
    keep_tsvector_index: bool = True
    row_security: bool = False
    manage_schema: bool = True
    history: HistorySettings = field(default_factory=HistorySettings)


@dataclass
class EmbeddingsSettings(ModelMixin):
    enabled: bool = False
    provider: str = "openai-spec"
    model: str = "text-embedding-3-small"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"
    dimensions: int | None = None
    batch_size: int = 64
    timeout_seconds: float = 30.0
    max_retries: int = 4
    retry_backoff_seconds: float = 1.0
    rate_limit_max_wait_seconds: float = 300.0
    query_timeout_seconds: float | None = None
    query_max_retries: int | None = None
    query_rate_limit_max_wait_seconds: float | None = None
    reuse_vectors: bool = True

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("search.embeddings.timeout_seconds must be greater than zero")
        if self.query_timeout_seconds is not None and self.query_timeout_seconds <= 0:
            raise ValueError("search.embeddings.query_timeout_seconds must be greater than zero")
        if self.query_max_retries is not None and self.query_max_retries < 0:
            raise ValueError("search.embeddings.query_max_retries cannot be negative")
        if (
            self.query_rate_limit_max_wait_seconds is not None
            and self.query_rate_limit_max_wait_seconds < 0
        ):
            raise ValueError(
                "search.embeddings.query_rate_limit_max_wait_seconds cannot be negative"
            )


@dataclass
class SearchRankingSettings(ModelMixin):
    title_weight: float = 8.0
    path_weight: float = 3.0
    heading_weight: float = 2.0
    text_weight: float = 1.0
    depth_prior: float = 0.05
    test_prior: float = 0.60
    sample_prior: float = 0.30
    prefer_bonus: float = 0.35
    prior_floor: float = 0.25
    rrf_k: float = 60.0
    text_arm_weight: float = 1.0
    vector_arm_weight: float = 1.0
    graph_arm_weight: float = 1.0
    filter_overfetch: float = 3.0


@dataclass
class SearchSettings(ModelMixin):
    default_mode: str = "hybrid"
    max_results_default: int = 10
    embeddings: EmbeddingsSettings = field(default_factory=EmbeddingsSettings)
    vector_store: VectorStoreSettings = field(default_factory=VectorStoreSettings)
    ranking: SearchRankingSettings = field(default_factory=SearchRankingSettings)
    wasm_relationship_search: bool = False
    graph_budget_ms: float | None = None
    live: LiveSearchSettings = field(default_factory=LiveSearchSettings)

    def __post_init__(self) -> None:
        if self.graph_budget_ms is not None and not 20 <= float(self.graph_budget_ms) <= 30000:
            raise ValueError("search.graph_budget_ms must be from 20 to 30000, or null")


@dataclass
class CaptionerSettings(ModelMixin):
    provider: str = "stub"
    model: str = "gpt-6-luna"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"
    prompt: str = "Describe this image in one concise sentence for search indexing."


@dataclass
class TranscriberSettings(ModelMixin):
    provider: str = "stub"
    model: str = "gpt-transcribe"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"


@dataclass
class ExtractorSettings(ModelMixin):
    provider: str = "auto"
    html_text: bool = False
    html_chrome: str = "keep"
    math: str = "off"

    def __post_init__(self) -> None:
        self.math = str(self.math or "off").strip().lower()
        if self.math not in ("off", "latex"):
            raise ValueError(
                f"ingestion.extractor.math must be 'off' or 'latex', not {self.math!r}"
            )
        self.html_chrome = str(self.html_chrome or "keep").strip().lower()
        if self.html_chrome not in ("keep", "strip"):
            raise ValueError(
                "ingestion.extractor.html_chrome must be 'keep' or 'strip', "
                f"not {self.html_chrome!r}"
            )


@dataclass
class IngestionSettings(ModelMixin):
    captioner: CaptionerSettings = field(default_factory=CaptionerSettings)
    transcriber: TranscriberSettings = field(default_factory=TranscriberSettings)
    extractor: ExtractorSettings = field(default_factory=ExtractorSettings)
    media: MediaSettings = field(default_factory=MediaSettings)

    landing_service_url: str | None = None
    landing_service_token_env: str = "PHEASANT_INGESTION_SERVICE_TOKEN"
    landing_service_timeout_seconds: float = 120.0


@dataclass
class WatcherSettings(ModelMixin):
    enabled: bool = True
    max_watch_paths: int = 100
    debounce_ms: int = 1500
    batch_window_ms: int = 5000


@dataclass
class GitSettings(ModelMixin):
    enabled: bool = True
    detect_commit_changes: bool = True
    detect_branch_switch: bool = True
    reindex_on_commit: bool = True


@dataclass
class SchedulerSettings(ModelMixin):
    enabled: bool = True
    interval_seconds: int = 900
    default_source_interval_seconds: int | None = None
    startup_sync: bool = True


@dataclass
class SyncLimitsSettings(ModelMixin):
    max_files: int | None = 50_000
    max_file_size_mb: int | None = 1024
    max_total_mb: int | None = 4096
    follow_symlinks: bool = False


@dataclass
class SyncConcurrencySettings(ModelMixin):
    max_parallel_sources: int = 4
    index_lanes: int = 1
    live_lanes: int = 1
    lane_buffer: int = 32
    max_parallel_files: int = 8
    max_parallel_embeddings: int = 4
    file_executor: str = "thread"
    remote_worker_urls: list[str] = field(default_factory=list)
    remote_worker_enabled: bool = False
    remote_worker_token_env: str = "PHEASANT_INDEX_WORKER_TOKEN"
    remote_worker_timeout_seconds: int = 120
    remote_worker_batch_size: int = 8
    remote_worker_max_inflight_batches: int = 0
    worker_transport: str = "http"
    remote_worker_pdf_pages_per_task: int = 500
    lock_timeout_seconds: int = 120
    cancel_grace_seconds: float = 60.0


@dataclass
class SyncQueueSettings(ModelMixin):
    enabled: bool = False
    backend: str = "nats"
    visibility_seconds: int = 300
    max_attempts: int = 3
    nats_servers: list[str] = field(default_factory=list)
    nats_stream: str = "PHEASANT_INDEX"
    nats_subject: str = "pheasant.index.tasks"
    nats_durable: str = "pheasant-indexers"
    nats_graph_subject: str = "pheasant.graph.committed"


@dataclass
class SourceProcessingSettings(ModelMixin):
    chunk_max_chars: int | None = None
    taxonomy_enabled: bool | None = None
    chunk_strategy: str | None = None


@dataclass
class SyncSettings(ModelMixin):
    watcher: WatcherSettings = field(default_factory=WatcherSettings)
    git: GitSettings = field(default_factory=GitSettings)
    scheduler: SchedulerSettings = field(default_factory=SchedulerSettings)
    limits: SyncLimitsSettings = field(default_factory=SyncLimitsSettings)
    source_processing: SourceProcessingSettings = field(default_factory=SourceProcessingSettings)
    concurrency: SyncConcurrencySettings = field(default_factory=SyncConcurrencySettings)
    queue: SyncQueueSettings = field(default_factory=SyncQueueSettings)


@dataclass
class GraphSettings(ModelMixin):
    query_service_url: str | None = None
    query_service_token_env: str = "PHEASANT_GRAPH_SERVICE_TOKEN"
    query_service_timeout_seconds: float = 30.0

    memory_entity_bridging: bool = True
    okf_bundles: bool = True
    wasm_cross_source_resolution: bool = False

    max_nodes: int | None = 1_500_000


@dataclass
class RetrievalSettings(ModelMixin):
    max_rounds: int | None = 3
    per_query_results: int | None = 8
    max_context_passages: int | None = 12
    retrieval_modes: list[str] | None = field(default_factory=lambda: ["text", "vector"])
    expand_graph: bool | None = True
    expand_depth: int | None = 2
    expand_per_node: int | None = 4
    grade_evidence: bool | None = True
    grader_model: str | None = None
    planner_reasoning_effort: str | None = None
    grader_reasoning_effort: str | None = None
    verify_citations: bool | None = True
    max_facts: int | None = 12

    def __post_init__(self) -> None:
        for name in ("planner_reasoning_effort", "grader_reasoning_effort"):
            value = getattr(self, name)
            if value is not None and value not in {"none", "low"}:
                raise ValueError(f"assistant.retrieval.{name} must be 'none', 'low', or unset")

    def as_options(self) -> dict[str, Any]:
        return {key: value for key, value in self.model_dump().items() if value is not None}


@dataclass
class AssistantInventorySettings(ModelMixin):
    mode: str = "auto"
    max_items: int = 50

    def __post_init__(self) -> None:
        if self.mode not in {"auto", "keyword", "off"}:
            raise ValueError("assistant.inventory.mode must be 'auto', 'keyword' or 'off'")


@dataclass
class AssistantSettings(ModelMixin):
    enabled: bool = True
    provider: str = "auto"
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    allow_session_keys: bool = True
    session_key_ttl_minutes: int = 720
    max_context_chunks: int = 8
    max_output_tokens: int = 4096
    request_timeout_seconds: float = 90.0
    reasoning_effort: str | None = None
    latency: AssistantLatencySettings = field(default_factory=lambda: AssistantLatencySettings())
    inventory: AssistantInventorySettings = field(default_factory=AssistantInventorySettings)
    keywords: bool = True
    max_facts: int = 12
    workflow: str = "auto"
    workflow_options: dict[str, Any] = field(default_factory=dict)
    retrieval: RetrievalSettings = field(default_factory=RetrievalSettings)
    decisions: AssistantDecisionsSettings = field(default_factory=AssistantDecisionsSettings)
    reranker: AssistantRerankerSettings = field(default_factory=AssistantRerankerSettings)
    voice: AssistantVoiceSettings = field(default_factory=lambda: AssistantVoiceSettings())
    speech: AssistantSpeechSettings = field(default_factory=lambda: AssistantSpeechSettings())
    web: AssistantWebSettings = field(default_factory=lambda: AssistantWebSettings())
    conflicts: AssistantConflictSettings = field(default_factory=AssistantConflictSettings)
    reuse: AssistantReuseSettings = field(default_factory=AssistantReuseSettings)

    def __post_init__(self) -> None:
        if self.reasoning_effort is not None and self.reasoning_effort not in {"none", "low"}:
            raise ValueError("assistant.reasoning_effort must be 'none', 'low', or unset")


@dataclass
class AssistantLatencySettings(ModelMixin):
    short_deadline_seconds: float | None = None
    medium_deadline_seconds: float | None = None
    long_deadline_seconds: float | None = None
    max_concurrent_answers: int = 0
    admission_wait_seconds: float = 15.0
    max_concurrent_deep_answers: int = 2

    def __post_init__(self) -> None:
        if self.max_concurrent_deep_answers < 0:
            raise ValueError("assistant.latency.max_concurrent_deep_answers cannot be negative")
        for name in (
            "short_deadline_seconds",
            "medium_deadline_seconds",
            "long_deadline_seconds",
        ):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"assistant.latency.{name} must be greater than zero")
        if self.max_concurrent_answers < 0:
            raise ValueError("assistant.latency.max_concurrent_answers cannot be negative")
        if self.admission_wait_seconds < 0:
            raise ValueError("assistant.latency.admission_wait_seconds cannot be negative")


@dataclass
class SecuritySettings(ModelMixin):
    allow_workspace_roots: list[Path] = field(
        default_factory=lambda: [Path("/workspace"), Path("/exports")]
    )
    acl_enforced: bool = False
    default_visibility: str = "public"
    groups: dict[str, list[str]] = field(default_factory=dict)
    idp: IdPSettings = field(default_factory=IdPSettings)
    api_auth: ApiAuthSettings = field(default_factory=ApiAuthSettings)
    entra: EntraSettings = field(default_factory=EntraSettings)
    service_identity: ServiceIdentitySettings = field(default_factory=ServiceIdentitySettings)
    connections: ConnectionSettings = field(default_factory=ConnectionSettings)
    outbound: OutboundSettings = field(default_factory=OutboundSettings)
    allow_user_selected_source_paths: bool = True
    allow_agent_private_urls: bool = False
    read_only_sources: bool = True
    deny_path_traversal: bool = True
    default_exclude_secrets: bool = True
    content_guard: ContentGuardSettings = field(default_factory=ContentGuardSettings)


@dataclass
class RepoSettings(ModelMixin):
    branch_policy: str = "current"
    include_uncommitted: bool = True
    commit_trigger: bool = True
    dependency_graph: dict[str, Any] = field(default_factory=dict)
    clone_url: str | None = None
    clone_path: str | None = None
    clone_ref: str | None = None


@dataclass
class ChunkingSettings(ModelMixin):
    enabled: bool = True
    strategy: str = "semantic"
    max_chars: int = 4000
    overlap_chars: int = 400


@dataclass
class SourceSyncSettings(ModelMixin):
    on_startup: bool = True
    on_file_change: str | bool = "debounce"
    on_git_commit: bool = True
    interval_seconds: int | None = None
    schedule: str = "auto"
    paused: bool = False
    pipeline: bool = True
    max_items_per_run: int | None = None
    min_request_interval_seconds: float | None = None
    respect_robots: bool = True
    min_interval_seconds: int | None = None
    yield_to_content: bool = False
    fetch: str = "direct"


@dataclass
class SourceConnectorSettings(ModelMixin):
    allow_experimental: bool = False
    request_timeout_seconds: int = 10
    headers: dict[str, str] = field(default_factory=dict)
    api_key_env: str | None = None
    connection: str | None = None
    api_endpoint: str | None = None
    api_items_field: str = "items"
    api_content_field: str = "content"
    runtime: str = "native"
    allowed_hosts: list[str] = field(default_factory=list)
    wasm_module_path: str | None = None
    max_refresh_seconds: int = 259200
    site_adapters: bool = True
    crawl: bool = False
    crawl_depth: int = 8
    crawl_max_urls: int = 20000


@dataclass
class TaxonomySettings(ModelMixin):
    enabled: bool = False
    max_depth: int = 6
    detect: list[str] = field(default_factory=list)
    graph_nodes: bool = True
    split_on_sections: bool = True


@dataclass
class SourceConfig(ModelMixin):
    name: str
    type: SourceType | PluginSourceType
    path: Path
    description: str | None = None
    enabled: bool = True
    max_depth: int | None = None
    include: list[str] = field(default_factory=lambda: list(DEFAULT_INCLUDES))
    exclude: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))
    repo: RepoSettings = field(default_factory=RepoSettings)
    chunking: ChunkingSettings = field(default_factory=ChunkingSettings)
    sync: SourceSyncSettings = field(default_factory=SourceSyncSettings)
    connector: SourceConnectorSettings = field(default_factory=SourceConnectorSettings)
    taxonomy: TaxonomySettings = field(default_factory=TaxonomySettings)
    urls: list[str] = field(default_factory=list)
    extension_settings: dict[str, Any] | None = None
    limits: SyncLimitsSettings | None = None
    live: LiveSourceSettings | None = None
    exa_webset: ExaWebsetSettings | None = None
    sharing: SourceSharingSettings = field(default_factory=SourceSharingSettings)
    pack: PackSourceSettings | None = None


@dataclass
class LogQueueSettings(ModelMixin):
    enabled: bool = False
    backend: str = "nats"
    visibility_seconds: int = 120
    max_attempts: int = 2
    nats_stream: str = "PHEASANT_LOGS"
    nats_subject: str = "pheasant.logs.batches"
    nats_durable: str = "pheasant-loggers"


@dataclass
class InteractionSettings(ModelMixin):
    enabled: bool = False
    stage_sample_rate: float = 0.0
    redact_text: bool = False
    max_answer_chars: int = 4000
    internal_hops: str = "summarize"
    polls: str = "sample"
    poll_sample_seconds: int = 300

    buffer_size: int = 10_000
    flush_interval_seconds: float = 5.0
    flush_batch_size: int = 500
    max_queue_depth: int = 50_000

    hot_retention_days: int = 7
    cold_enabled: bool = False
    cold_retention_days: int | None = None
    max_rows_per_pass: int = 50_000
    spool_path: Path | None = None

    queue: LogQueueSettings = field(default_factory=LogQueueSettings)


@dataclass
class ObservabilitySettings(ModelMixin):
    otlp_endpoint: str | None = None
    otlp_protocol: str = "http/protobuf"
    otlp_headers_env: str = "PHEASANT_OTLP_HEADERS"
    service_name: str = "pheasant"
    sample_ratio: float = 1.0
    ui_events: bool = False
    usage: bool = False

    interactions: InteractionSettings = field(default_factory=InteractionSettings)


@dataclass
class EvaluationProofSettings(ModelMixin):
    event_weights: dict[str, float] = field(
        default_factory=lambda: {
            "considered": 0.0,
            "served": 0.0,
            "included_in_context": 0.0,
            "cited": 0.25,
            "selected": 0.5,
            "explicit_accept": 1.0,
            "downstream_success": 1.0,
            "deterministic_validation_pass": 1.0,
            "explicit_reject": -1.0,
            "downstream_failure": -1.0,
            "deterministic_validation_fail": -1.0,
            "explicit_correction": -1.0,
            "superseded": -1.0,
            "immediate_reformulation": 0.0,
            "not_selected": 0.0,
        }
    )
    strength_multipliers: dict[str, float] = field(
        default_factory=lambda: {
            "weak": 0.25,
            "moderate": 0.5,
            "strong": 1.0,
            "conclusive": 1.0,
        }
    )
    unknown_is_negative: bool = False
    non_selection_is_negative: bool = False
    temporal_decay_enabled: bool = False
    temporal_half_life_days: float = 180.0
    positive_floor: float = 0.2
    minimum_eligible_queries: int = 10
    minimum_evidenced_queries: int = 5
    minimum_independent_interactions: int = 5
    maximum_single_query_proof_share: float = 0.5


@dataclass
class EvaluationCohortSettings(ModelMixin):
    anchor: bool = True
    anchor_minimum_queries: int = 20
    rolling: bool = True
    rolling_lookback_days: int = 30
    learned: bool = True
    temporal_holdout: bool = True
    holdout_minimum_separation_days: float = 0.0
    holdout_minimum_queries: int = 5
    control: bool = True
    control_minimum_queries: int = 10
    synthetic_invariants: bool = True
    maximum_queries_per_cohort: int = 200


@dataclass
class EvaluationVariantSettings(ModelMixin):
    memory_content: bool = True
    alias_only: bool = True
    preference_only: bool = True
    exclusion_only: bool = True
    full_memory: bool = True
    candidate_shadow: bool = True
    leave_one_memory_out: bool = False
    leave_one_cluster_out: bool = False


@dataclass
class EvaluationGateSettings(ModelMixin):
    acl_leak_maximum: int = 0
    stale_current_leak_maximum: int = 0
    temporal_invariant_failures_maximum: int = 0
    known_positive_exclusion_maximum: int = 0
    abstention_failures_maximum: int = 0
    control_regression_tolerance: float = 0.0
    negative_exposure_increase_tolerance: float = 0.0
    incomplete_snapshot_blocks_run: bool = True


@dataclass
class EvaluationPromotionSettings(ModelMixin):
    enabled: bool = False
    require_shadow_replay: bool = True
    require_all_hard_gates: bool = True
    minimum_independent_queries: int = 3
    minimum_temporal_holdout_queries: int = 1
    minimum_target_metric_gain: float = 0.0
    maximum_control_regression: float = 0.0
    maximum_negative_exposure_increase: float = 0.0
    allow_originating_query_only_promotion: bool = False
    insufficient_evidence_action: str = "retain_candidate"


@dataclass
class EvaluationSettings(ModelMixin):
    enabled: bool = False
    on_material_snapshot: bool = False
    minimum_interval_seconds: int = 3600
    on_release_boundary: bool = True
    historical_reconstruction: bool = True
    max_results: int = 10
    mode: str = "hybrid"
    maximum_queries_per_run: int = 500
    maximum_runtime_seconds: int = 900
    maximum_stored_per_query_results: int = 200
    run_stale_seconds: float = 90.0
    retrieval_diagnostics: bool = False
    binary_preference: bool = False
    composite_weights: dict[str, float] = field(default_factory=dict)
    proof: EvaluationProofSettings = field(default_factory=EvaluationProofSettings)
    cohorts: EvaluationCohortSettings = field(default_factory=EvaluationCohortSettings)
    variants: EvaluationVariantSettings = field(default_factory=EvaluationVariantSettings)
    gates: EvaluationGateSettings = field(default_factory=EvaluationGateSettings)
    promotion: EvaluationPromotionSettings = field(default_factory=EvaluationPromotionSettings)


@dataclass
class TuningTrackingSettings(ModelMixin):
    backend: str = "off"
    tracking_uri: str = ""
    experiment_name: str = "pheasant-retrieval-tuning"


@dataclass
class TuningAutoSettings(ModelMixin):
    enabled: bool = False
    apply: bool = False
    on_material_snapshot: bool = False
    minimum_interval_seconds: int = 86400


@dataclass
class TuningObjectiveSettings(ModelMixin):
    metric: str = "reciprocal_rank"
    weights: dict[str, float] = field(default_factory=dict)
    higher_is_better: bool = True


@dataclass
class TuningSettings(ModelMixin):
    enabled: bool = False
    max_results: int = 10
    mode: str = "hybrid"
    refusion_trials: int = 400
    requery_trials: int = 24
    max_searches: int = 5000
    minimum_paired_queries: int = 20
    pinned_parameters: list[str] = field(default_factory=list)
    max_index_queue_depth: int = 1
    yield_to_sync: bool = True
    stale_seconds: float = 90.0
    objective: TuningObjectiveSettings = field(default_factory=TuningObjectiveSettings)
    tracking: TuningTrackingSettings = field(default_factory=TuningTrackingSettings)
    auto: TuningAutoSettings = field(default_factory=TuningAutoSettings)


@dataclass
class ReadinessSettings(ModelMixin):
    enabled: bool = False
    corpus_denylist: list[str] = field(default_factory=list)
    max_search_latency_ms: float = 5000.0
    max_ingest_ack_ms: float = 30000.0
    max_index_lag_ms: float = 120000.0
    latency_probe_queries: int = 12
    concurrency_probe_writers: int = 4
    concurrency_probe_items: int = 5


ARTIFACT_KINDS = ("files", "report", "thread", "question", "draft")


@dataclass
class ArtifactsSettings(ModelMixin):
    enabled: bool = True
    auto_save: bool = False
    index_on_save: bool = True
    index_interval_seconds: int = 1800
    yield_to_content: bool = True
    retention_days: int = 0
    retention_kinds: list[str] = field(default_factory=list)
    learning: MemorySettings | None = None
    job_retention_days: int = 30
    taxonomy_enabled: bool = True
    watches_enabled: bool = True
    watch_recheck_seconds: float = 15.0
    watch_reanswers_per_pass: int = 8

    def __post_init__(self) -> None:
        if self.job_retention_days < 0:
            raise ValueError("artifacts.job_retention_days cannot be negative")
        if self.watch_recheck_seconds < 0:
            raise ValueError("artifacts.watch_recheck_seconds cannot be negative")
        if self.watch_reanswers_per_pass < 1:
            raise ValueError("artifacts.watch_reanswers_per_pass must be at least 1")


@dataclass
class PheasantConfig(ModelMixin):
    pheasant: PheasantSettings = field(default_factory=PheasantSettings)
    server: ServerSettings = field(default_factory=ServerSettings)
    storage: StorageSettings = field(default_factory=StorageSettings)
    search: SearchSettings = field(default_factory=SearchSettings)
    ingestion: IngestionSettings = field(default_factory=IngestionSettings)
    sync: SyncSettings = field(default_factory=SyncSettings)
    graph: GraphSettings = field(default_factory=GraphSettings)
    security: SecuritySettings = field(default_factory=SecuritySettings)
    memory: MemorySettings = field(default_factory=MemorySettings)
    observability: ObservabilitySettings = field(default_factory=ObservabilitySettings)
    assistant: AssistantSettings = field(default_factory=AssistantSettings)
    evaluation: EvaluationSettings = field(default_factory=EvaluationSettings)
    upkeep: UpkeepSettings = field(default_factory=UpkeepSettings)
    agents: AgentsSettings = field(default_factory=AgentsSettings)
    wiki: WikiSettings = field(default_factory=WikiSettings)
    tuning: TuningSettings = field(default_factory=TuningSettings)
    readiness: ReadinessSettings = field(default_factory=ReadinessSettings)
    artifacts: ArtifactsSettings = field(default_factory=ArtifactsSettings)
    models: ModelsSettings = field(default_factory=ModelsSettings)
    fleet: FleetSettings = field(default_factory=FleetSettings)
    knowledge_bases: KnowledgeBaseSettings = field(default_factory=KnowledgeBaseSettings)
    sources: list[SourceConfig] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.artifacts.learning is None:
            self.artifacts.learning = self.memory
        else:
            self.memory = self.artifacts.learning

    @classmethod
    def model_validate(cls, data: dict[str, Any]) -> PheasantConfig:
        data, table = with_table_defaults(data)
        cfg = cls(
            **{
                name: _build(annotation, data.get(name))
                for name, annotation in _field_types(cls).items()
                if name != "sources"
            }
        )
        cfg.sources = []
        for raw in data.get("sources", []) or []:
            raw = dict(raw)
            try:
                raw["type"] = SourceType(resolve_source_type(raw.get("type", "single_file")))
            except ValueError:
                raw["type"] = PluginSourceType(str(raw.get("type")))
                from pheasant.extensions import extension_sources, source_settings

                contribution = extension_sources().get(raw["type"])
                if contribution is not None:
                    raw["extension_settings"] = source_settings(raw, contribution)
            if raw.get("path") in (None, ""):
                if raw["type"] in FILESYSTEM_SOURCE_TYPES:
                    raise ValueError(
                        f"source {raw.get('name')!r} (type {raw['type'].value}) needs a path"
                    )
                raw["path"] = PLACEHOLDER_SOURCE_PATH
            src_path = Path(raw["path"])
            if not src_path.is_absolute() and raw["type"] in FILESYSTEM_SOURCE_TYPES:
                src_path = cfg.pheasant.workspace_root / src_path
            raw["path"] = src_path
            hints = _field_types(SourceConfig)
            for key, value in list(raw.items()):
                if key in {"type", "path"} or key not in hints:
                    continue
                nested = _model_type(hints[key])
                if nested is not None and isinstance(value, dict):
                    raw[key] = _build(hints[key], value)
            _coerce_scalar_fields(SourceConfig, raw)
            cfg.sources.append(
                SourceConfig(
                    **{k: v for k, v in raw.items() if k in SourceConfig.__dataclass_fields__}
                )
            )
        state = cfg.pheasant.state_path
        cfg.storage.graph_path = cfg.storage.graph_path or state / "graphs"
        cfg.storage.manifest_path = cfg.storage.manifest_path or state / "manifests"
        cfg.pheasant.defaults = table
        return cfg

    def effective_source(
        self,
        source: SourceConfig,
        *,
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> SourceConfig:
        import copy

        resolved = copy.deepcopy(source)
        processing = self.sync.source_processing
        if processing.chunk_max_chars is not None:
            if processing.chunk_max_chars <= resolved.chunking.overlap_chars:
                raise ValueError(
                    "sync.source_processing.chunk_max_chars must exceed "
                    f"{source.name}'s chunking.overlap_chars"
                )
            resolved.chunking.max_chars = processing.chunk_max_chars
        if processing.taxonomy_enabled is not None:
            resolved.taxonomy.enabled = processing.taxonomy_enabled
        if processing.chunk_strategy is not None:
            resolved.chunking.strategy = processing.chunk_strategy
        if self.security.default_exclude_secrets:
            existing = list(resolved.exclude or [])
            for pattern in SECRET_EXCLUDES:
                if pattern not in existing:
                    existing.append(pattern)
            resolved.exclude = existing
        if full_scan:
            inherited = resolved.limits or self.sync.limits
            resolved.max_depth = None
            resolved.limits = SyncLimitsSettings(
                max_files=None,
                max_file_size_mb=None,
                max_total_mb=None,
                follow_symlinks=bool(getattr(inherited, "follow_symlinks", False)),
            )
            return resolved
        if max_depth is not None:
            resolved.max_depth = max_depth
        if resolved.limits is None:
            resolved.limits = self.sync.limits
        return resolved

    @property
    def knowledge_base_id(self) -> str:
        return self.pheasant.name

    @property
    def knowledge_base_name(self) -> str:
        return (self.pheasant.display_name or "").strip() or self.pheasant.name

    @property
    def knowledge_base_alias(self) -> str | None:
        label = (self.pheasant.display_name or "").strip().lower()
        alias = re.sub(r"[^a-z0-9]+", "-", label).strip("-")[:48].strip("-")
        return alias if alias and alias != self.pheasant.name else None

    @property
    def state_path(self) -> Path:
        return self.pheasant.state_path
