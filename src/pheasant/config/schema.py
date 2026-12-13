from __future__ import annotations

import re
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any, get_args, get_origin, get_type_hints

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
from pheasant.config.assistant_voice import AssistantVoiceSettings
from pheasant.config.assistant_web import AssistantWebSettings
from pheasant.config.connections import ConnectionSettings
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
from pheasant.config.model import ModelMixin
from pheasant.config.models import ModelsSettings
from pheasant.config.retired import resolve_source_type
from pheasant.config.vector_store import VectorStoreSettings  # noqa: F401 - re-exported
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
    """A connector-plugin source type outside the built-in enum (Step 31.1).

    Behaves as its plain string everywhere, plus a ``.value`` property so
    every existing ``source.type.value`` call site works unchanged. Whether
    a connector actually exists for the name is checked at dispatch time
    (``connector_for_source``), not at config load — config stays loadable
    on a machine that hasn't installed the plugin yet.
    """

    @property
    def value(self) -> str:
        return str(self)


# Source types whose ``path`` is a real local directory/file (as opposed to
# the URL/connector-backed web/api types). A relative ``path`` on one of
# these is anchored to ``pheasant.workspace_root`` at config-load time.
#: A source's ``include`` when none is given: every code, prose and
#: configuration text format (``content_types.default_include_globs``). A web
#: collection does not apply it to its URLs (see ``WebCollectionConnector``),
#: because a listed URL was already chosen.
DEFAULT_INCLUDES: tuple[str, ...] = default_include_globs()

#: What a source whose connector never opens ``path`` carries in that field.
#: The schema requires a path on every source; a web collection, an API or a
#: plugin connector fetches its content elsewhere, so this is the value the
#: API, the UI and the config loader all agree on instead of each inventing
#: a directory.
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
    """Resolved annotations for a config dataclass.

    ``from __future__ import annotations`` makes every annotation in this file
    a string, so the nesting has to be resolved rather than read. Cached
    because it is resolved once per class and then consulted on every config
    load, including the live-edit path.

    Resolution is against the defining module's namespace, so a config
    dataclass has to live at module level — which every one of them does, and
    which is the arrangement this whole scheme assumes. A section defined
    inside a function raises here rather than silently loading as its
    defaults, and that is the right direction to fail in: the silent version
    is the bug this replaced.
    """

    return get_type_hints(dc)


def _model_type(annotation: Any) -> type | None:
    """The nested config dataclass an annotation names, ignoring ``| None``.

    A container of them is **not** one: `get_args(list[SourceConfig])` is also
    `(SourceConfig,)`, so without the origin check a list field would be
    handed to the dataclass constructor as though it were a single section.
    `sources` is the only such field today and `model_validate` skips it by
    name, which is exactly why this needs to be right rather than incidentally
    unreached — the second one would be a silent misconstruction.
    """

    if get_origin(annotation) in {list, tuple, dict, set}:
        return None
    for candidate in get_args(annotation) or (annotation,):
        if isinstance(candidate, type) and issubclass(candidate, ModelMixin):
            return candidate
    return None


def _is_path(annotation: Any) -> bool:
    """``Path`` or ``Path | None`` — deliberately not ``list[Path]``.

    `get_args(list[Path])` is also `(Path,)`, so a union check alone matches
    the list annotation and hands the whole list to `Path()`. The container
    case is answered by :func:`_is_path_list` and excluded here.
    """

    if get_origin(annotation) is list:
        return False
    return any(candidate is Path for candidate in (get_args(annotation) or (annotation,)))


def _is_path_list(annotation: Any) -> bool:
    return get_origin(annotation) is list and get_args(annotation)[:1] == (Path,)


def _build(annotation: Any, raw: Any) -> Any:
    """One value of a config tree, from plain data.

    Recursive and derived: a nested section is built because its annotation
    says it is one, not because a branch upstream remembered to name it. Paths
    are coerced the same way, so a new ``Path`` field needs no edit either.

    ``None`` and non-mapping values pass through: a section absent from YAML
    gets the dataclass's own default, which is what makes every field's
    default the single source of truth the wizard already reads.
    """

    model = _model_type(annotation)
    if model is not None:
        if not isinstance(raw, dict):
            # Absent, or already built (the live-edit path hands over
            # instances). Either way the caller's default stands.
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
        # A list of sections (`models.chat`): each mapping is built as one.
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
    """Coerce int/float/bool fields in-place; raise ValueError on garbage.

    The dataclass constructors accept whatever they are given, so without
    this a config (or a UI payload) carrying e.g. ``max_chars: "oops"``
    validates "successfully" and only blows up mid-sync. Coercion keeps the
    friendly behaviours (``"8765"`` → 8765, ``"true"`` → True) while turning
    unusable values into an immediate, catchable error.
    """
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
    #: The configured knowledge base's label; ``name`` stays its id. Its slug
    #: names it wherever a knowledge base is named (docs/how-to/knowledge-bases.md).
    display_name: str | None = None
    description: str = "Lightweight MCP knowledge graph and retrieval server"
    environment: str = "local"
    log_level: str = "INFO"
    state_path: Path = Path("/state")
    workspace_root: Path = Path("/workspace")
    exports_path: Path = Path("/exports")
    #: ``flagship`` (pheasant-kb's, the default) or ``standalone`` (the values
    #: written in this module); see :mod:`pheasant.config.flagship`.
    defaults: str | None = None


@dataclass
class McpSettings(ModelMixin):
    enabled: bool = True
    #: Whole HTTP MCP request limit, including JSON and base64 overhead.
    #: Separate from the per-file sync limit. Keep bounded because the SDK
    #: parses each accepted request in memory.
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
    # Browser origins allowed to call this API. The API is unauthenticated by
    # design (a local-first tool behind the operator's own perimeter), which
    # is exactly why the origin list must not be "*": with a wildcard, any
    # page the user happens to visit can script the whole surface — read the
    # index, rewrite the config, point the embedder at an attacker's host and
    # ship a server-side API key with it. The defaults cover the UI sidecar
    # and local dev; add explicit origins for anything else.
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
    # Escape hatch for deployments that genuinely front this with their own
    # authenticating ingress and need `*` back. Opt-in, never the default.
    cors_allow_all_origins: bool = False
    #: Requests allowed to be in flight at once before the surplus is refused
    #: with 429 + Retry-After. **0 disables it**, which is the pre-35.6
    #: behavior and the right answer for one container: a 429 to the only user
    #: is worse than making them wait. Set it on replicas, where shedding lets
    #: a load balancer retry elsewhere instead of every replica queueing.
    max_concurrent_requests: int = 0
    #: Seconds to keep serving after SIGTERM while `/ready` already reports
    #: 503, so a load balancer stops sending new work before the process
    #: stops accepting it. 0 disables the delay. Must be shorter than the
    #: orchestrator's termination grace period or the pod is killed mid-drain.
    drain_seconds: int = 0
    #: Seconds between checks for a graph written by another process, for the
    #: ``api`` role only. 30 by default because an api replica that never
    #: re-reads the graph answers graph queries from whatever the graph was
    #: when its pod started, forever and silently. 0 disables it; the other
    #: roles ignore it, because they index their own graph and reload it
    #: through the sync worker.
    graph_refresh_seconds: int = 30


@dataclass
class UiSettings(ModelMixin):
    enabled: bool = True
    graph_visualization: bool = True


@dataclass
class ServerSettings(ModelMixin):
    host: str = "0.0.0.0"
    port: int = 8765
    #: Which jobs this process takes on: ``all`` (the default and today's
    #: behavior), ``api`` (serve only — publishes index work instead of
    #: running it), ``indexer`` (watch, schedule and drain the queue),
    #: ``graph`` (serve the resident graph only), or ``worker`` (preparation
    #: only). `pheasant serve --role` overrides this.
    #: See :mod:`pheasant.deployment.roles`.
    role: str = "all"
    mcp: McpSettings = field(default_factory=McpSettings)
    api: ApiSettings = field(default_factory=ApiSettings)
    ui: UiSettings = field(default_factory=UiSettings)


@dataclass
class StorageSettings(ModelMixin):
    """On-disk state layout + graph snapshot/retention policy (Synapse 21.6A).

    - ``graph_snapshots`` toggles zstd-compressed timestamped graph snapshots
      requested after a successful sync. Row-backed fleet writers stream interval
      snapshots in the background; interval zero and standalone stay inline.
      Defaults **on**, with additive history bounded by the retention cap below.
    - ``graph_snapshot_interval_seconds`` is the minimum spacing between
      snapshots; syncs closer together than this reuse the most recent snapshot.
    - ``compression`` selects the snapshot codec (``zstd`` only, for now).
    - ``max_state_size_gb`` caps total snapshot bytes per KB; oldest snapshots
      are evicted first when exceeded. ``graph.latest.json``, the SQLite db, and
      the contract are never evicted.
    - ``graph_checkpoint_seconds`` is the minimum spacing between mid-sync
      writes of ``graph.latest.json``. The graph used to reach disk only when a
      sync *completed*, so stopping the container during a first index threw
      that work away. 0 disables checkpointing (end-of-sync save only).
    """

    #: Where the published knowledge graph lives: ``rows``, the only value.
    #:
    #: It is in ``graph_nodes``/``graph_edges`` in the state
    #: database, beside the artifacts it describes. A commit then writes only
    #: what changed and a serving replica holds nothing: measured on this
    #: repo's own benchmark at 100k files, the commit after a one-file change
    #: went from 9.1s to 10ms and stopped growing with the graph, and the
    #: 1.5GB every query-answering process had to be given went away. The
    #: trade is disk — the rows and their two indexes are larger than the
    #: compressed file they replace — which is stated in
    #: ``pheasant.capacity`` and reported by ``pheasant scan``.
    #:
    #: The whole-file ``node_link_json`` backend was removed in 2.0. A region
    #: still holding its file imports it once at boot and keeps it as
    #: ``*.migrated``.
    graph_format: str = "rows"
    graph_snapshots: bool = True
    graph_snapshot_interval_seconds: int = 900
    graph_checkpoint_seconds: int = 60
    #: Expected seconds between interruptions — a container restart, a
    #: redeploy, an OOM kill. This is the one number an operator actually
    #: knows, and it is what sets the checkpoint interval (see
    #: ``optimal_checkpoint_interval``). 24h suits a normally-running
    #: deployment; lower it on spot/preemptible instances, which is exactly
    #: the case where more frequent checkpoints pay for themselves.
    checkpoint_mtbf_seconds: int = 86_400
    #: Ceiling on the derived interval, so worst-case rework stays bounded no
    #: matter what the formula returns. 30 minutes of lost indexing is
    #: recoverable; an unbounded interval on a very large graph is not.
    graph_checkpoint_max_seconds: int = 1_800
    compression: str = "zstd"
    graph_path: Path | None = None
    manifest_path: Path | None = None
    max_state_size_gb: float = 10
    #: A ceiling on indexed content, in GB (the documents' sizes, summed).
    #: At it the region keeps what it has and takes no more: syncs that add
    #: content are skipped and submissions refused (KNOWLEDGE_BASE_FULL)
    #: until content is removed or the limit raised. ``None``: no ceiling.
    #: Not ``max_state_size_gb``, which bounds snapshot history by eviction.
    knowledge_base_limit_gb: float | None = None

    # -- where state lives ---------------------------------------------------
    #: Always ``postgres``: the state store is PostgreSQL 17 with pg_textsearch
    #: preloaded (``deploy/postgres``). Kept so existing configs that name it
    #: still load; anything else is refused when the store is opened.
    backend: str = "postgres"
    #: Name of the environment variable holding the libpq DSN. A DSN carries a
    #: password, so — like every other credential in pheasant — only the
    #: variable *name* is ever written to YAML. There is deliberately no field
    #: to paste the DSN itself into.
    dsn_env: str = "PHEASANT_DATABASE_URL"
    #: Server-side connections this process may hold. Unlike a SQLite file
    #: handle a Postgres connection is a server process, so this is a real
    #: resource on the database, not just on the client.
    pool_size: int = 10
    #: Postgres lexical arm: ``pg_textsearch`` (BM25, PG 17+) or ``tsvector``.
    lexical_index: str = "pg_textsearch"
    #: Keep the tsvector GIN index under ``pg_textsearch``. False drops it to
    #: save its bytes and write cost; only tsvector fallbacks then scan
    #: (`persistence.lexical_index.reconcile_tsvector_index`).
    keep_tsvector_index: bool = True


@dataclass
class EmbeddingsSettings(ModelMixin):
    """Optional embed-on-sync provider (Synapse 21.4). Off by default.

    ``provider`` is ``openai-spec`` (POST {base_url}/embeddings, the same
    wire format the pheasant-flock router uses) or ``stub``
    (deterministic, offline). The API key is read from the environment
    variable named by ``api_key_env`` and never stored in config/state.

    ``dimensions`` is unset (``None``) by default: the ``dimensions``
    parameter is simply omitted from the embedding request, so the
    provider returns the model's own native size (1536 for
    ``text-embedding-3-small``, 3072 for ``text-embedding-3-large``, ...) —
    changing ``model`` therefore changes the vector width without a second
    edit. Set an explicit number only to shrink vectors for storage
    (OpenAI's ``-3`` models support Matryoshka truncation) or to pin an
    exact size across a Synapse fleet.
    """

    enabled: bool = False
    provider: str = "openai-spec"
    model: str = "text-embedding-3-small"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"
    dimensions: int | None = None
    batch_size: int = 64
    timeout_seconds: float = 30.0
    #: Bounded retry on *transient* embedding failures (TLS blips, 429s, 5xx).
    #: Indexing a large corpus is hundreds of HTTPS calls, and without this a
    #: single flaky one aborts the whole sync — a real 12,667-file run died
    #: ~45 minutes in on an `SSLV3_ALERT_BAD_RECORD_MAC`. A wrong key or a
    #: malformed request is never retried.
    max_retries: int = 4
    retry_backoff_seconds: float = 1.0
    #: A 429 during bulk indexing is provider flow control, not a failed
    #: source.  Keep retrying within this cumulative wait budget before the
    #: error is allowed to escape and let the durable source queue retry it.
    #: Zero restores the ordinary ``max_retries`` behavior.
    rate_limit_max_wait_seconds: float = 300.0
    #: Query-time vector search has a tighter failure budget than bulk
    #: indexing. None inherits the indexing values for backward compatibility.
    query_timeout_seconds: float | None = None
    query_max_retries: int | None = None
    query_rate_limit_max_wait_seconds: float | None = None
    #: A chunk whose exact text is already embedded reuses the stored vector
    #: instead of a model call (`search.embedding_reuse`).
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
    """The numbers ranking reads. Every default is the shipped constant.

    These were module constants in ``pheasant.search.text_store`` and
    ``pheasant.search.hybrid`` until the tuning plane needed to address them:
    a parameter no surface can name is a parameter no experiment can change.
    Leaving this whole block unset reproduces the 2026-08-03 retrieval
    overhaul's measured values exactly, so a region that never opens it ranks
    as it always did.

    **Fleet-scoped by construction.** These apply to the region, and an
    applied tuning bundle overlays them for every replica reading that
    ``/state``. There is deliberately no per-request or per-principal
    override: retrieval parameters that varied by caller would make two agents
    disagree about what the region contains, and would make every number the
    evaluation plane publishes a measurement of whoever happened to ask.

    Bounds are enforced in :mod:`pheasant.search.ranking`, not here, because
    a proposed bundle has to be clamped by the same rule as a hand-edited
    config and there can only be one home for that rule.
    """

    #: BM25 / ``ts_rank_cd`` column weights. ``title`` is the file's basename.
    title_weight: float = 8.0
    path_weight: float = 3.0
    heading_weight: float = 2.0
    text_weight: float = 1.0
    #: Structural priors, applied as a divisor on the negative BM25 cost so
    #: they scale a match rather than displacing it.
    depth_prior: float = 0.05
    test_prior: float = 0.60
    sample_prior: float = 0.30
    prefer_bonus: float = 0.35
    prior_floor: float = 0.25
    #: Reciprocal-rank-fusion constant and the per-arm fusion weights.
    rrf_k: float = 60.0
    text_arm_weight: float = 1.0
    vector_arm_weight: float = 1.0
    graph_arm_weight: float = 1.0
    #: Over-fetch multiplier applied when a filter will drop candidates.
    filter_overfetch: float = 3.0


@dataclass
class SearchSettings(ModelMixin):
    default_mode: str = "hybrid"
    max_results_default: int = 10
    embeddings: EmbeddingsSettings = field(default_factory=EmbeddingsSettings)
    vector_store: VectorStoreSettings = field(default_factory=VectorStoreSettings)
    ranking: SearchRankingSettings = field(default_factory=SearchRankingSettings)
    # Synapse Step 34.5b: run search.graph_search._scan_edges through the
    # vendored WASM accelerator instead of pure Python. Default off — needs
    # the [wasm] extra; falls back to pure Python on any failure or if the
    # extra isn't installed. 34.4 benchmark: a consistent 2-8x win, growing
    # with edge count, at every scale tested (500-64,000 edges).
    wasm_relationship_search: bool = False
    live: LiveSearchSettings = field(default_factory=LiveSearchSettings)  # live sources


@dataclass
class CaptionerSettings(ModelMixin):
    """Image captioner for multi-modal ingestion (Synapse 25.4 session A).

    When an image source is configured, image files are captioned into text
    that flows through the normal chunk -> embed -> graph path (architecture
    §8). ``provider`` is ``stub`` (default; deterministic + offline, the only
    path used by tests) or ``openai-spec`` (POST {base_url}/chat/completions
    with an ``image_url`` content part — a vision-capable chat model). The API
    key is read from the environment variable named by ``api_key_env`` and
    never stored. A sidecar ``<image>.caption.txt`` always wins, providing an
    authored caption with no model or network.
    """

    provider: str = "stub"
    model: str = "gpt-4o-mini"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"
    prompt: str = "Describe this image in one concise sentence for search indexing."


@dataclass
class TranscriberSettings(ModelMixin):
    """Audio transcriber for multi-modal ingestion (Synapse 25.4 session B).

    When an audio source is configured, audio files are transcribed into text
    that flows through the normal chunk -> embed -> graph path (architecture
    §8). ``provider`` is ``stub`` (default; deterministic + offline, the only
    path used by tests — no audio library required) or ``openai-spec`` (POST
    {base_url}/audio/transcriptions, a multipart upload to a speech-to-text
    model). The API key is read from the environment variable named by
    ``api_key_env`` and never stored. A sidecar ``<audio>.transcript.txt``
    always wins, providing an authored transcript with no model or network.
    """

    provider: str = "stub"
    model: str = "whisper-1"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"


@dataclass
class ExtractorSettings(ModelMixin):
    """Document text extractor for PDF/DOCX (and optionally HTML) ingestion.

    Before this existed, ``.pdf`` and ``.docx`` were *accepted* by the
    ingestion pipeline and then produced no text at all: the artifact was
    discovered, hashed and given a graph node, but ``read_text`` returned
    ``""``, so it contributed zero chunks and was unfindable by content.

    Unlike the captioner/transcriber, no provider here makes a network call or
    uses a model — the text is already in the file — so every option is fully
    offline and deterministic.

    ``provider``:

    - ``auto`` (default) — PDFium (``pypdfium2``)/``python-docx`` when importable (both
      already core deps), falling back to the pure-stdlib builtin. Never
      raises into a sync.
    - ``native`` — prefer the third-party libraries (best fidelity on PDFs
      with CID/Type0 fonts or complex layout).
    - ``builtin`` — standard library only: ``zlib`` + content-stream scanning
      for PDF, ``zipfile`` + ``xml.etree`` for DOCX. No third-party imports.
    - ``sandboxed`` — the builtin PDF tokenizer inside the Phase-34 WASM
      sandbox (fuel + memory cap, zero host capabilities). For regions
      ingesting PDFs from untrusted connector sources; needs the ``[wasm]``
      extra and raises with a hint if it is missing rather than silently
      running unsandboxed.

    ``html_text`` strips markup from ``.html``/``.htm``/``.xhtml`` so their
    prose indexes instead of their tags. It defaults to **false** because
    those extensions have always been indexed as raw markup: turning it on
    changes the indexed text (and therefore chunk boundaries) of an existing
    knowledge base, so it is an explicit operator choice rather than a
    surprise on upgrade.

    ``math`` is ``off`` (default) or ``latex``. With ``latex``, equations are
    written as TeX in the extracted text — ``$…$`` inline, ``$$…$$`` displayed
    — so they are searchable and the UI typesets them. A DOCX equation is
    converted from its Office Math XML (:mod:`pheasant.ingestion.omml`); a PDF
    equation is rebuilt from its glyphs' fonts and positions
    (:mod:`pheasant.ingestion.pdf_math`), by every provider. Off by default
    for the reason ``html_text`` is: it changes the indexed text of documents
    that hold equations. Turning it on re-reads document sources once (it is
    part of their fingerprint); text with no equation in it is unchanged.

    ``html_chrome`` is ``keep`` (default) or ``strip``, and acts only with
    ``html_text`` on. With ``strip``, extracted HTML loses the site around
    the page: menus, page-level headers and footers, cookie banners and
    hidden elements, by per-page rules (``extract_html_text``). On a
    marketing site that chrome is most of every page and matches nearly
    every query. Keep by default for the reason ``html_text`` is off by
    default; turning it on re-reads web collections once (it is part of
    their fingerprint). A local ``.html`` file is re-extracted when it next
    changes or on a ``full`` sync.

    A sidecar ``<file>.extract.txt`` always wins, providing authored text with
    no extractor at all (mirrors the caption/transcript sidecars).
    """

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
    """Ingestion-path enrichment knobs. Standalone-safe defaults.

    ``captioner`` only takes effect for sources that include image files,
    ``transcriber`` only for sources that include audio files, and
    ``extractor`` only for sources that include PDF/DOCX files (or when
    ``extractor.html_text`` is on); a text-only region never builds any of
    them (and the defaults need no extra dependency anyway).
    """

    captioner: CaptionerSettings = field(default_factory=CaptionerSettings)
    transcriber: TranscriberSettings = field(default_factory=TranscriberSettings)
    extractor: ExtractorSettings = field(default_factory=ExtractorSettings)

    #: Optional internal landing service. Manual ingestion — the UI drop zone,
    #: an agent's ``ingest_submit``, a readiness probe's scratch source — has
    #: to write bytes into ``<state_path>/uploads`` before the normal pipeline
    #: can index them. In the role-split fleet the tier a browser or an agent
    #: can reach is ``api``, which mounts ``/state`` read-only precisely
    #: because the indexer is the sole writer of committed state. When this is
    #: set, such a process forwards the bytes to the tier that *can* write
    #: them instead of writing locally, so the serving tier needs no write
    #: access anywhere.
    #:
    #: ``None`` — the default — keeps the local write, so a single container
    #: and every standalone install behave exactly as they always have. The
    #: process that *serves* this endpoint never forwards to itself.
    landing_service_url: str | None = None
    #: Bearer token environment variable shared by landing clients and the tier
    #: that serves the endpoint. Its own boundary: holding it means being able
    #: to put bytes into the corpus, which is why it is neither the API token
    #: nor the graph token. The secret itself never belongs in YAML.
    landing_service_token_env: str = "PHEASANT_INGESTION_SERVICE_TOKEN"
    #: Per-file deadline. Generous next to the graph service's, because this
    #: carries a document body rather than a query — a 100 MB upload over a
    #: cluster network is a different order of operation from a node lookup.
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
    #: How often the beat ticks: the finest cadence any source can have.
    interval_seconds: int = 900
    #: How often each source syncs on the beat unless its own
    #: ``sync.min_interval_seconds`` says otherwise (``None``: every beat).
    #: The Syncs page changes it at runtime for every replica.
    default_source_interval_seconds: int | None = None
    #: Sync sources when a process starts. Off: only the schedule (and file
    #: changes, commits, Run now) syncs them -- for a region that scales to zero.
    startup_sync: bool = True


@dataclass
class SyncLimitsSettings(ModelMixin):
    """Guardrails on how much one filesystem source may pull in.

    pheasant lets a source point at any readable path, which makes
    "accidentally indexed my home directory" a realistic mistake rather than
    a hypothetical one. These limits turn that mistake into a refusal with an
    actionable message instead of a process that consumes memory until it
    dies. They are checked *during* traversal, before any file is read.

    Any field set to ``None`` disables that particular limit. A sync that
    trips a limit indexes nothing — a partial index would be
    non-deterministic, and silently indexing the first N files of a home
    directory is a worse outcome than a clear stop. Pass ``full_scan`` on the
    sync surfaces (or raise the limits here) to index it anyway.
    """

    #: Matching files, after include/exclude. A large monorepo is ~100k.
    max_files: int | None = 50_000
    #: Skip any single file bigger than this — a multi-gigabyte model checkpoint or
    #: database dump has no business in a text index and would be read whole.
    max_file_size_mb: int | None = 1024
    #: Total matched content. Chunking and embedding both scale off this.
    max_total_mb: int | None = 4096
    #: Symlinks are not followed by default: a home directory routinely
    #: contains links that escape the source root or form loops.
    follow_symlinks: bool = False


@dataclass
class SyncConcurrencySettings(ModelMixin):
    """Bounded indexing concurrency, shared by every configuration surface.

    File workers only prepare immutable parse results. SQLite, graph,
    manifest, and vector-store mutations remain coordinated by the engine so
    increasing a cap cannot change stable IDs or persisted graph bytes.
    """

    max_parallel_sources: int = 4
    max_parallel_files: int = 8
    max_parallel_embeddings: int = 4
    file_executor: str = "thread"
    remote_worker_urls: list[str] = field(default_factory=list)
    remote_worker_enabled: bool = False
    remote_worker_token_env: str = "PHEASANT_INDEX_WORKER_TOKEN"
    remote_worker_timeout_seconds: int = 120
    #: Files per request to a remote worker. A batch amortizes the request
    #: overhead and carries one deadline for the group, but every task in it
    #: holds its file's bytes in memory on both sides — so this is a memory
    #: knob as much as a throughput one. With a 1 GiB file limit, a batch of
    #: eight can hold 8 GiB before parser overhead, so keep it low for large
    #: documents.
    remote_worker_batch_size: int = 8
    #: Batches in flight to the worker fleet, per source. ``0`` (the default)
    #: keeps the long-standing rule of two per configured URL, which is right
    #: when each URL is one worker. It is wrong when one URL is a *Service*
    #: fronting many pods -- the shipped Kubernetes and Compose fleet profiles
    #: -- because the rule cannot see the pods: a source kept two batches in
    #: flight whether the autoscaler had given it two workers or twenty, and
    #: the rest sat idle. Set it to roughly the worker replicas you expect a
    #: source to use. Still capped by ``max_parallel_files``; the memory on
    #: each side is about ``2 * this * remote_worker_batch_size`` files.
    remote_worker_max_inflight_batches: int = 0
    #: ``http`` (stdlib, no extra) or ``grpc`` (needs the ``[grpc]`` extra).
    #: Retry, failover, breakers and deadlines are transport-independent, so
    #: this changes bytes on the wire and nothing about durability.
    worker_transport: str = "http"
    #: A PDF longer than this many pages is read by the worker fleet in ranges
    #: of this many, several workers at once, instead of whole by one thread
    #: (``file_executor: remote``, either transport; ``0`` turns it off). The
    #: indexed text is identical either way: see ``sync/pdf_split.py``.
    remote_worker_pdf_pages_per_task: int = 500
    lock_timeout_seconds: int = 120
    #: Seconds a cancelled sync is given to stop by itself before the process
    #: supervising its worker ends the worker (`sync/cancellation.py`). A sync
    #: stops between items within a second, and inside a long one (a paced
    #: page, a PDF page range) within a few; this is for one that cannot -- a
    #: hung socket, a native call over one enormous page. Committed items are
    #: kept either way; the next sync of the source repairs what an ended
    #: worker leaves. ``0`` never ends a worker.
    cancel_grace_seconds: float = 60.0


@dataclass
class SyncQueueSettings(ModelMixin):
    """The durable index work queue (Phase 35.5).

    Off in the standalone table: ``sync_all`` then indexes in-process. On
    (pheasant-kb), it buys three things a list cannot give: a backlog that
    survives a restart, a depth other processes can read (and a scheduler can
    scale on), and a source that keeps failing being dead-lettered instead of
    retried forever. An ``api`` role requires it.

    ``backend`` is ``nats`` (JetStream), the only queue. The database-backed
    ``local`` queue was removed in 2.0.
    """

    enabled: bool = False
    backend: str = "nats"
    #: Seconds a claimed task stays invisible to other workers. Heartbeats
    #: extend it, so this bounds *silence* from a claimer, not work.
    visibility_seconds: int = 300
    #: Attempts before a task is dead-lettered. A dead task is kept, never
    #: deleted, so it can be replayed once the cause is fixed.
    max_attempts: int = 3
    nats_servers: list[str] = field(default_factory=list)
    nats_stream: str = "PHEASANT_INDEX"
    nats_subject: str = "pheasant.index.tasks"
    nats_durable: str = "pheasant-indexers"
    #: Subject prefix for graph-commit announcements (the kb id is appended).
    #: Core NATS pub/sub rather than a JetStream stream, because every replica
    #: must hear it and a dropped one costs a poll interval — see
    #: :mod:`pheasant.sync.graph_events`.
    nats_graph_subject: str = "pheasant.graph.committed"


@dataclass
class SourceProcessingSettings(ModelMixin):
    """Optional region-wide overrides for every source's indexing pipeline."""

    chunk_max_chars: int | None = None
    taxonomy_enabled: bool | None = None
    #: ``fixed`` | ``sections`` | ``auto`` for every source; see
    #: ``ingestion/chunk_plan.py``. Changing it re-indexes the sources it moves.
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
    """How much graph the knowledge graph should actually keep."""

    #: Optional internal graph-query service. When set, API and MCP serving
    #: processes keep no persisted graph in RAM and send graph reads to this
    #: endpoint instead. Standalone remains in-process when this is ``None``.
    query_service_url: str | None = None
    #: Bearer token environment variable shared by graph clients and the
    #: graph-service role. The secret itself never belongs in YAML.
    query_service_token_env: str = "PHEASANT_GRAPH_SERVICE_TOKEN"
    #: Per-call deadline. Graph/hybrid search fails explicitly at this bound;
    #: it never falls back to loading a full graph into an API replica.
    query_service_timeout_seconds: float = 30.0

    #: Wire agent-memory records into the graph (Step 33.7): `about` edges to
    #: what a record refers to, plus `supersedes` between corrections. A no-op
    #: without a memory source, so turning it off only matters to a region that
    #: has one and would rather keep memory out of its graph.
    memory_entity_bridging: bool = True
    #: Detect Open Knowledge Format bundles inside any source and draw their
    #: relationships -- concept types, tags, links, provenance, attested
    #: computations, index listings and log history (`graph/okf.py`). A source
    #: holding no bundle is unaffected either way; turning this off retracts
    #: the OKF structure on the next sync of each source that had one.
    okf_bundles: bool = True
    # Synapse Step 34.5a: run graph.enrichment.resolve_cross_source_edges
    # through the vendored WASM accelerator instead of pure Python. Default
    # off — needs the [wasm] extra; falls back to pure Python on any
    # failure or if the extra isn't installed. 34.4 benchmark: a
    # conditional win — loses to Python below ~1,300-2,500 edges (today's
    # demo corpus sits at ~2,900, right at the breakeven point), wins
    # modestly above that. Opt in for large/growing multi-source graphs.
    wasm_cross_source_resolution: bool = False

    # -- Phase 35.3: the in-RAM graph has a measured ceiling ------------------
    #: Warn once per sync when the graph passes this many nodes. **Not a
    #: refusal** — unlike `sync.limits`, which stops a source before any work
    #: happens, by the time this trips the graph already exists and refusing
    #: would throw away a completed index.
    #:
    #: The default is derived from measurement, not taste. `graph/capacity.py`
    #: measured a real-shaped graph at four scales and found a flat ~2.4 KB of
    #: process RSS per node. The shipped container limit is 6 Gi, and the graph
    #: is roughly 60% of process RSS, so ~1.5M nodes (~240k files) is where a
    #: default container is genuinely full — past that it is OOM-killed
    #: mid-sync, which presents as an unexplained restart rather than as a
    #: capacity problem. Raise both together for a larger container; shard once
    #: raising them stops being comfortable. Set to None to disable.
    max_nodes: int | None = 1_500_000


@dataclass
class RetrievalSettings(ModelMixin):
    """How hard the answering workflows look before they answer.

    These knobs already existed — as untyped keys inside
    ``assistant.workflow_options``, documented only in a workflow module's
    ``DEFAULTS`` dict. That made them invisible to the config surface: not in
    the schema, not validated, not editable from the UI, and not something an
    MCP client could ask about. This block is their typed home.

    Precedence is deliberately *low*: these are merged **under**
    ``assistant.workflow_options``, which is merged under the per-request
    ``options``. So an existing config that tuned ``workflow_options`` keeps
    winning, and an agent overriding a criterion for one call still wins over
    both (see :func:`pheasant.assistant.workflows.resolve_options`).

    A field left at ``None`` is not merged at all — the workflow's own
    ``DEFAULTS`` apply, which is what makes this block additive rather than a
    second source of truth for values it does not care about.
    """

    #: plan → retrieve → grade turns before answering with what is in hand.
    max_rounds: int | None = 3
    #: Passages fetched per query per search mode.
    per_query_results: int | None = 8
    #: Total passages offered to the synthesis step.
    max_context_passages: int | None = 12
    #: Search modes to fan out over. "vector" is dropped automatically when
    #: no vector index is built, so leaving it on is safe.
    retrieval_modes: list[str] | None = field(default_factory=lambda: ["text", "vector"])
    #: Walk the graph out of the best hits for structurally-related material.
    expand_graph: bool | None = True
    expand_depth: int | None = 2
    expand_per_node: int | None = 4
    #: Ask the model to grade its own evidence before answering.
    grade_evidence: bool | None = True
    #: Optional model for evidence sufficiency checks; the assistant model
    #: still plans retrieval and writes the final answer.
    grader_model: str | None = None
    #: Optional provider reasoning control for the planning turn.
    planner_reasoning_effort: str | None = None
    #: Optional provider reasoning control for evidence grading.
    grader_reasoning_effort: str | None = None
    #: Drop [n] markers that do not resolve to a real citation.
    verify_citations: bool | None = True
    #: Graph facts surfaced alongside the answer.
    max_facts: int | None = 12

    def __post_init__(self) -> None:
        for name in ("planner_reasoning_effort", "grader_reasoning_effort"):
            value = getattr(self, name)
            if value is not None and value not in {"none", "low"}:
                raise ValueError(f"assistant.retrieval.{name} must be 'none', 'low', or unset")

    def as_options(self) -> dict[str, Any]:
        """The subset that is actually set, as workflow-option keys."""
        return {key: value for key, value in self.model_dump().items() if value is not None}


@dataclass
class AssistantInventorySettings(ModelMixin):
    """Questions like "list the sources", answered from the index, not a search.
    ``mode``: ``auto`` (rules and ``@pheasant``), ``keyword`` (``@pheasant`` only)
    or ``off``. ``max_items`` caps a listing."""

    mode: str = "auto"
    max_items: int = 50

    def __post_init__(self) -> None:
        if self.mode not in {"auto", "keyword", "off"}:
            raise ValueError("assistant.inventory.mode must be 'auto', 'keyword' or 'off'")


@dataclass
class AssistantSettings(ModelMixin):
    """Grounded chat over the knowledge graph (query-time only).

    The assistant is a **retrieval-time** surface: it runs the ordinary
    hybrid self-search, assembles the hits into a grounded prompt, and asks
    a chat model to answer with citations. It is never part of the indexing
    path, so determinism there is untouched — and with no provider
    configured it falls back to a deterministic extractive answer, which is
    what the offline test suite exercises.

    ``provider: "auto"`` picks the first provider whose ``api_key_env`` is
    populated in the server environment (Anthropic, then OpenAI, then
    Gemini). ``allow_session_keys`` lets a UI user paste a key for the
    lifetime of a browser session: it is held in process memory only, keyed
    by an opaque token, and is never written to config, state, or logs.
    """

    enabled: bool = True
    provider: str = "auto"  # auto | anthropic | openai | gemini | none
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    allow_session_keys: bool = True
    session_key_ttl_minutes: int = 720
    max_context_chunks: int = 8
    max_output_tokens: int = 4096
    request_timeout_seconds: float = 90.0
    #: Optional default provider reasoning level. Unset preserves provider defaults.
    reasoning_effort: str | None = None
    #: Optional end-to-end request budgets and concurrent-answer admission.
    latency: AssistantLatencySettings = field(default_factory=lambda: AssistantLatencySettings())
    #: Questions about the knowledge base itself, answered from the index.
    inventory: AssistantInventorySettings = field(default_factory=AssistantInventorySettings)
    keywords: bool = True  # first-word ``@table``, ``@doc`` … (assistant.keywords)
    max_facts: int = 12
    # Which question-answering workflow runs. "auto" picks the LangGraph
    # agent when the [agent] extra is installed AND a model is reachable,
    # else the single-pass workflow. Any name registered through the
    # `pheasant.agent_workflows` entry-point group is also valid.
    workflow: str = "auto"
    # Per-workflow knobs, passed through untouched (see the workflow's
    # DEFAULTS for the keys it honors). Merged OVER `retrieval` below, so a
    # config that already tuned these keeps behaving exactly as it did.
    workflow_options: dict[str, Any] = field(default_factory=dict)
    # Typed retrieval criteria (rounds, depth, breadth). See RetrievalSettings.
    retrieval: RetrievalSettings = field(default_factory=RetrievalSettings)
    # The agent loop's judgements through the Decisions API (beta by default;
    # `mode: off` keeps the loop exactly as it was).
    decisions: AssistantDecisionsSettings = field(default_factory=AssistantDecisionsSettings)
    # Dictation in the composer through a live transcription model.
    voice: AssistantVoiceSettings = field(default_factory=lambda: AssistantVoiceSettings())
    # Web research when the knowledge base cannot answer (off by default).
    web: AssistantWebSettings = field(default_factory=lambda: AssistantWebSettings())
    # Whether cited sources disagree, and serving a repeat again (both off).
    conflicts: AssistantConflictSettings = field(default_factory=AssistantConflictSettings)
    reuse: AssistantReuseSettings = field(default_factory=AssistantReuseSettings)

    def __post_init__(self) -> None:
        if self.reasoning_effort is not None and self.reasoning_effort not in {"none", "low"}:
            raise ValueError("assistant.reasoning_effort must be 'none', 'low', or unset")


@dataclass
class AssistantLatencySettings(ModelMixin):
    """Optional end-to-end assistant budgets and admission controls."""

    short_deadline_seconds: float | None = None
    medium_deadline_seconds: float | None = None
    long_deadline_seconds: float | None = None
    max_concurrent_answers: int = 0
    #: How long an answer waits for a slot when all ``max_concurrent_answers``
    #: are taken, before ``ASSISTANT_BUSY`` (``services/answer_admission.py``).
    admission_wait_seconds: float = 15.0
    #: Deep-research answers (``@detailed`` / ``@deep``) one process runs at
    #: once, within ``max_concurrent_answers``; past it the caller is refused
    #: ``DEEP_RESEARCH_BUSY`` (429, retryable). An operator admin overrides it
    #: at runtime (``PUT /region/controls``). ``0``: no separate cap.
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
class ContentGuardSettings(ModelMixin):
    """The sensitive content guard (``security/content_guard.py``).

    Off on the standalone table, so its payloads stay byte-identical; on in
    pheasant-kb. ``actions`` maps a category (secrets, identifiers, contact,
    personal, custom) to mask, hold, block or allow; an Admin overrides any
    of it at runtime, per knowledge base (``region_settings`` section
    ``content_guard``).
    """

    enabled: bool = False
    actions: dict[str, str] = field(default_factory=dict)
    custom_patterns: list[str] = field(default_factory=list)
    #: Whether a connector declaring the business-contact exception (GTM's
    #: company research) keeps company emails and phone numbers.
    business_contact_exception: bool = True

    def __post_init__(self) -> None:
        from pheasant.security.content_guard import validate_actions, validate_patterns

        self.actions = validate_actions(self.actions or {})
        self.custom_patterns = validate_patterns(self.custom_patterns or [])


@dataclass
class SecuritySettings(ModelMixin):
    allow_workspace_roots: list[Path] = field(
        default_factory=lambda: [Path("/workspace"), Path("/exports")]
    )
    # Step 32.2 — principal-aware retrieval. Off by default: a standalone /
    # single-user region behaves byte-identically to pre-32. When enforced,
    # un-ACL'd artifacts follow default_visibility ("public" keeps local
    # sources searchable; "private" requires an authenticated principal),
    # and `groups` maps principal ids to group identities (IdP sync = 32.4).
    acl_enforced: bool = False
    default_visibility: str = "public"
    groups: dict[str, list[str]] = field(default_factory=dict)
    idp: IdPSettings = field(default_factory=IdPSettings)
    api_auth: ApiAuthSettings = field(default_factory=ApiAuthSettings)
    entra: EntraSettings = field(default_factory=EntraSettings)
    service_identity: ServiceIdentitySettings = field(default_factory=ServiceIdentitySettings)
    #: Accounts connected while the region runs (``config/connections.py``).
    connections: ConnectionSettings = field(default_factory=ConnectionSettings)
    allow_user_selected_source_paths: bool = True
    #: Whether a web source registered over MCP may name a loopback, private,
    #: link-local or otherwise non-public address. Off: an agent steered by a
    #: page it read cannot make the region fetch (and index) internal
    #: endpoints such as a cloud metadata service. Config, UI and `pheasant
    #: up` registrations are unaffected. See ``security/url_policy.py``.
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
    # Populated by URL quick-add. Local repository sources leave these unset.
    # Keeping the materialization recipe with the source is what lets every
    # later sync advance the managed checkout before it indexes it.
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
    """A source's pipeline (`sync/pipeline.py`); the Syncs page edits these."""

    on_startup: bool = True
    on_file_change: str | bool = "debounce"
    on_git_commit: bool = True
    interval_seconds: int | None = None
    #: ``auto`` runs on the scheduler beat and the triggers above; ``manual``
    #: only when asked ("Delete schedule"). ``paused`` holds ``auto`` for now.
    schedule: str = "auto"
    paused: bool = False
    #: False is a deleted pipeline: nothing syncs it, its documents stay.
    pipeline: bool = True
    #: Web: pages fetched per run at most (``None``: as many as ~55 min of a
    #: site's crawl delay allows); the rest stay due for the next run.
    max_items_per_run: int | None = None
    #: Web: seconds between requests to one host; ``None`` reads robots.txt.
    min_request_interval_seconds: float | None = None
    respect_robots: bool = True
    #: The scheduler beat syncs this source at most this often (``None``:
    #: every beat). A save, a file change or *Run now* is not held to it.
    min_interval_seconds: int | None = None
    #: Give way on the beat while another source's sync is running or
    #: queued, so this source never delays the content it sits beside;
    #: after four intervals of giving way it runs anyway.
    yield_to_content: bool = False


@dataclass
class SourceConnectorSettings(ModelMixin):
    allow_experimental: bool = False
    request_timeout_seconds: int = 10
    headers: dict[str, str] = field(default_factory=dict)
    # Name of the environment variable holding the connector's API token
    # (Step 31.2+ SaaS connectors). The secret itself never lands in config.
    api_key_env: str | None = None
    #: A connection's name (``security.connections``): the account this source
    #: is read with -- a git token, a Drive sign-in, an API token. It wins over
    #: ``api_key_env`` and over any ambient environment variable.
    connection: str | None = None
    api_endpoint: str | None = None
    api_items_field: str = "items"
    api_content_field: str = "content"
    # Synapse Step 34.1+: "native" (default, in-process trusted Python) or
    # "sandboxed" (fuel/memory-capped WASM guest via pheasant.sandbox).
    # Opt-in per source; unset is byte-identical to pre-34.1.
    runtime: str = "native"
    # Hostnames a sandboxed connector's guest may reach via host_fetch.
    # Empty (default) denies every fetch.
    allowed_hosts: list[str] = field(default_factory=list)
    # Path to a guest module (.wat text or compiled .wasm) for a sandboxed
    # connector. None uses the connector class's bundled reference guest.
    wasm_module_path: str | None = None
    #: Web collections: the longest a listed page goes unchecked. Each URL is
    #: revalidated on its own schedule, from ``sources[].sync.interval_seconds``
    #: (default one hour), doubling while unchanged up to this and reset by a
    #: change; a page that is not due costs no request (``WebCollectionConnector``).
    max_refresh_seconds: int = 259200
    #: Web collections: read JavaScript-shell pages from the site's API (``web_adapters``).
    site_adapters: bool = True
    #: Web collections: discover public pages from the seed domains and their subdomains.
    crawl: bool = False
    #: Maximum link hops from a seed. Sitemaps contribute pages at the first hop.
    crawl_depth: int = 8
    #: Maximum discovered URLs retained by one source.
    crawl_max_urls: int = 20000


@dataclass
class TaxonomySettings(ModelMixin):
    """Structural taxonomy extraction for one source (books, procedures, legal).

    Highly structured documents carry their own outline — Part / Chapter /
    Article / Section / § / 1.2.3 / (a). With this on, that outline is
    detected per artifact and used three ways: each chunk is labelled with the
    section it falls inside (``chunks.heading_path``, which ``chunks_fts``
    already weights at 2.0 — double the body text), `heading` graph nodes and
    `has_heading` edges are emitted so the taxonomy is traversable, and
    ``GET /taxonomy`` can render the tree.

    Detection is rule-based, deterministic and offline — no model, no network.

    ``enabled`` defaults to **false**, and is a *per-source* switch rather than
    a global one, because the numbering rules are genuinely ambiguous on
    ordinary prose: ``1. Introduction`` in a standards document is a section,
    ``1. Buy milk`` in a note is a list item, and nothing in the line tells
    them apart. Turning it on per source is how the operator says "this
    source really is structured". Enabling it also changes what the FTS index
    holds for that source, so it wants a deliberate re-sync.

    ``detect`` narrows the rule set when a corpus only uses some conventions;
    an empty list means all rules. Valid names: ``markdown``, ``keyword``
    (Chapter/Article/Section/...), ``code`` (``§``), ``numbered``
    (``1.2.3``), ``lettered`` (``(a)``/``(iv)``), ``caps`` (ALL-CAPS lines —
    the noisiest, and the first one to drop if a corpus shouts).
    """

    enabled: bool = False
    max_depth: int = 6
    detect: list[str] = field(default_factory=list)
    #: Emit `heading` graph nodes + `has_heading` edges. Chunk labelling is
    #: independent of this: a source can populate `heading_path` for search
    #: without growing the graph.
    graph_nodes: bool = True
    #: Cut chunks at section boundaries so one chunk is one section (still
    #: subdivided when a section exceeds ``chunking.max_chars``).
    #:
    #: On by default *within* an enabled taxonomy, because it is what makes
    #: the feature useful rather than decorative. Without it a whole contract
    #: that fits in one 4000-char chunk gets a single ``heading_path`` — its
    #: first heading — and a chunk spanning several sections is labelled with
    #: only the section its first line falls in, which is actively
    #: misleading. With it, "what does § 12.3 say" retrieves § 12.3.
    #:
    #: It does change chunk boundaries for the source, but enabling taxonomy
    #: is already a deliberate re-index; set it false to keep the existing
    #: boundaries and accept coarser labels.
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
    #: Extension-owned source settings, supplied through its registration surface.
    extension_settings: dict[str, Any] | None = None
    #: Per-source override of ``sync.limits``. ``None`` inherits the global
    #: block; set it to widen or tighten one source without touching others.
    limits: SyncLimitsSettings | None = None
    #: A ``live`` source's adapter, mode and @key (``config/live_sources.py``).
    live: LiveSourceSettings | None = None


@dataclass
class LogQueueSettings(ModelMixin):
    """The log tier's own durable queue — deliberately not the index queue.

    Request-rate churn in ``index_tasks`` would mean vacuum pressure on
    PostgreSQL and constant churn on the index claim path, which is exactly
    the burden this tier exists to avoid. The cost of separating is small:
    ``drain()`` is already task-agnostic and is reused verbatim, and the
    race-free conditional-``UPDATE`` claim stays one implementation
    parameterized by table.
    """

    #: Off, batches are written by whoever produced them, if `/state` is
    #: writable. On, they are published and a ``--role logger`` drains them.
    enabled: bool = False
    backend: str = "nats"  # NATS JetStream, the only log queue
    visibility_seconds: int = 120
    #: Lower than the index queue's 3. A log batch is best-effort by
    #: construction, and retrying a poisoned one three times costs more than
    #: the data is worth.
    max_attempts: int = 2
    nats_stream: str = "PHEASANT_LOGS"
    nats_subject: str = "pheasant.logs.batches"
    nats_durable: str = "pheasant-loggers"


@dataclass
class InteractionSettings(ModelMixin):
    """The observation plane: what was asked, on which surface, by whom, and
    what came back.

    **Off by default, because it records queries and principals.** An
    operator turning this on is choosing to keep that; `redact_text` exists
    for regions that want the shape of the traffic without its content.

    Observations are rows, never files. They are not chunked, not indexed,
    and never returned by ``search_context`` — a UI session's chat does not
    become knowledge because it was observed. See ``docs/observation-and-formation.md``.
    """

    enabled: bool = False
    #: Fraction of observed searches that carry a per-stage digest.
    #:
    #: The digest names what each retrieval stage did — arm candidate counts,
    #: what each filter removed, the fused depth, and the bundle the search
    #: ranked under. It is what lets a stage regression be traced to the
    #: configuration change that caused it, and it gives the tuning plane a
    #: *live* diagnosis source rather than one that is only as fresh as the
    #: last batch.
    #:
    #: Sampled rather than universal because the digest is a few hundred bytes
    #: on a row that is already a couple of kilobytes, and a ledger sized for
    #: search traffic should not be resized by a diagnostic. Sampling is
    #: deterministic on the trace id, so every hop of one call agrees about
    #: whether it is sampled — a per-hop random draw produces traces that
    #: cannot be joined. 0.0 disables it; the always-on Prometheus stage
    #: counters are unaffected either way.
    stage_sample_rate: float = 0.0
    #: Record no free text at all -- neither the question nor the answer.
    #:
    #: Named for what it does rather than for one of the two fields it
    #: covers: redacting a question while keeping the answer that quotes the
    #: corpus back at it would be incoherent, so this is deliberately not
    #: `redact_query_text`. Identity, modality, criteria, result ids and
    #: paths are still recorded, so `path-affinity-v1` and
    #: `retrieval-gap-v1` still work; only the lexical rule
    #: (`alias-cooccurrence-v1`) goes quiet.
    redact_text: bool = False
    #: Cap on a recorded answer, in characters. **`0` records no answers at
    #: all** -- the same "0 means off" shape `hot_retention_days` and
    #: `supersede_retention_days` already use.
    #:
    #: A cap rather than an unbounded field because an answer is model output
    #: and runs 10-50x a question's bytes; left unbounded, chat traffic would
    #: dominate the ledger's size on a corpus that barely changed. Truncation
    #: is honest: a truncated answer is marked in `attributes`.
    max_answer_chars: int = 4000
    #: The tiers' own calls to each other (``/internal/*``): ``record`` keeps
    #: a row per hop; ``summarize`` (default) folds each into the calling
    #: row's ``internal_hops`` and keeps a row only for a hop that failed
    #: (status 500 or more); ``off`` keeps neither. Measured on production,
    #: hops and polling were ~98% of a week's rows.
    internal_hops: str = "summarize"
    #: What a page repeats on a timer (``/jobs``, ``/queue``, ``/overview``,
    #: and any read sent with ``x-pheasant-poll: 1``): ``sample`` (default)
    #: keeps a row when a caller's status for the route changes or once per
    #: ``poll_sample_seconds``, and counts the rest; ``record`` keeps every
    #: one; ``off`` keeps none (all are still counted).
    polls: str = "sample"
    poll_sample_seconds: int = 300

    # --- the request path ---------------------------------------------------
    #: Events held in memory before a flush. **This is a backpressure knob,
    #: not a throughput one**: the buffer is bounded and overflow drops the
    #: oldest event rather than blocking a request. A log tier falling
    #: behind must degrade to data loss, never to request latency — the same
    #: posture `bound_concurrency` takes when it answers 429 under
    #: saturation.
    buffer_size: int = 10_000
    flush_interval_seconds: float = 5.0
    #: Events per published batch. Batching is what keeps the ledger off the
    #: request path: one publish per N events rather than one write per
    #: request, mirroring the batched fan-out `sync.worker_pool` already
    #: does for file preparation.
    flush_batch_size: int = 500
    #: Stop publishing (and start dropping, counted separately) when the log
    #: queue is this deep. Without it a stalled log tier turns into unbounded
    #: queue growth, which is the same failure wearing a different hat.
    max_queue_depth: int = 50_000

    # --- storage tiers ------------------------------------------------------
    #: How long events stay queryable in `/state`.
    #:
    #: ``0`` is **cold-only mode**: batches go straight to Parquet and
    #: `/state` never grows at all. Formation then reads cold on its own
    #: pass — slower, batch-only, which is fine because formation is a beat,
    #: not a request.
    hot_retention_days: int = 7
    #: Roll hot rows past their retention into Parquet under
    #: ``<exports_path>/interactions/dt=YYYY-MM-DD/`` before deleting them.
    #: Off, they are simply deleted.
    #:
    #: This does not make DuckDB a storage backend (CLAUDE.md rule 12): the
    #: destination is `/exports`, the writer is `analytics.py`'s, the pass
    #: runs on the log tier rather than the sync path, and nothing
    #: operational lives there.
    cold_enabled: bool = False
    #: ``None`` keeps cold partitions forever. Set it and whole ``dt=``
    #: directories are dropped once past it — never individual rows.
    cold_retention_days: int | None = None
    #: Upper bound on rows one roll pass moves. Load-bearing in a single
    #: container, where the roll runs on the scheduler beat *under
    #: ``sync_lock``*: an unbounded roll there stalls incremental sync for
    #: every source. Same argument as `MEMORY_TARGETED_ARCHIVE_MAX`.
    max_rows_per_pass: int = 50_000
    #: Where an API replica spools batches when `/state` is read-only and no
    #: queue is configured — the degraded path for a custom SQLite
    #: multi-process deployment. ``None`` disables it, and such a replica
    #: then drops rather than spools. The shipped fleet needs none of this:
    #: it runs PostgreSQL, so every replica can write directly.
    spool_path: Path | None = None

    queue: LogQueueSettings = field(default_factory=LogQueueSettings)


@dataclass
class ObservabilitySettings(ModelMixin):
    """Tracing and the observation plane.

    Two independent things share this block because they share a source:
    one span per API/MCP call feeds both the operator's collector (if they
    run one) and the region's own interaction ledger (if they enable it).
    Neither requires the other, and both are off by default.

    ``pytest`` stays network-free by construction rather than by mocking:
    the OTLP exporter is attached only when an endpoint is configured or injected, and the
    default is ``None``.
    """

    #: OTLP collector endpoint. ``None`` attaches no exporter at all — spans
    #: are still created and still feed the interaction ledger, they just go
    #: nowhere off-box.
    otlp_endpoint: str | None = None
    otlp_protocol: str = "http/protobuf"
    #: Environment variable holding ``key=value,key=value`` exporter headers.
    #: The **name**, never the value — same rule as `storage.dsn_env`.
    otlp_headers_env: str = "PHEASANT_OTLP_HEADERS"
    service_name: str = "pheasant"
    #: Head sampling ratio for exported spans. Does not affect the
    #: interaction ledger, which has its own bounded buffer: sampling out a
    #: span the operator's collector does not need should not also cost the
    #: region a data point it counts on.
    sample_ratio: float = 1.0
    #: Bounded UI navigation/action spans, without DOM text or form values.
    ui_events: bool = False
    #: Keep daily totals of tokens by model and caller, questions, searches and
    #: answer latency (`telemetry/usage.py`; `GET /usage`). Totals only.
    usage: bool = False

    interactions: InteractionSettings = field(default_factory=InteractionSettings)


@dataclass
class EvaluationProofSettings(ModelMixin):
    """How observed events become weighted evidence.

    Every default here is a refusal to over-claim, and each one has a failure
    mode attached:

    ``unknown_is_negative`` off -- an artifact served and neither selected nor
    rejected stays *unjudged*. Turned on, every metric below silently changes
    meaning: precision improves whenever the region returns fewer results,
    because the unshown items stop counting as failures.

    ``non_selection_is_negative`` off -- the reader may have found the answer
    at rank one and stopped. This is the single most tempting inference in the
    whole system and the one with no evidence behind it.

    ``temporal_decay_enabled`` off -- an operator who has not chosen a
    half-life should not discover that a year-old conclusive test result
    quietly stopped counting.

    The event weights are the specification's defaults. Renaming an event type
    orphans every proof row referencing it, so the *names* are stable API even
    though the numbers are configuration.
    """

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
    #: Net weight below which a target is neither a known positive nor a known
    #: negative. Not zero: one weak citation is not a "known positive", and a
    #: metric named `known_positive_recall` that counted one would over-claim
    #: in its own name.
    positive_floor: float = 0.2
    minimum_eligible_queries: int = 10
    minimum_evidenced_queries: int = 5
    minimum_independent_interactions: int = 5
    maximum_single_query_proof_share: float = 0.5


@dataclass
class EvaluationCohortSettings(ModelMixin):
    """Which query cohorts a run materializes, and how large each may be.

    ``anchor_minimum_queries`` is a floor on *freezing*, not on running: an
    anchor of four questions is not a baseline, and freezing one means being
    stuck with it at every future snapshot.

    ``holdout_minimum_separation_days`` defaults to 0 because "how long must a
    temporal holdout remain independent" is an open policy decision the
    specification flags explicitly. A hidden non-zero default would be this
    package answering it on an operator's behalf.
    """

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
    """Which ablations run. ``B0`` (corpus baseline) is not optional.

    Every attribution number in the report is a paired difference against the
    corpus baseline. Without it the treatment numbers have nothing to subtract,
    and an absolute retrieval score published on its own gets read as accuracy.
    """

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
    """Hard invariants, checked before any score is aggregated.

    Zero tolerance on the first four is the point of having them: an ACL leak
    is not offset by good recall, and any arithmetic that lets it be is the
    arithmetic these exist to sit outside of.
    """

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
    """When a validated candidate may reach production retrieval.

    Off by default, the same posture ``memory.formation.auto_admit`` takes and
    for the same reason: promotion changes what a *default* query returns.

    ``allow_originating_query_only_promotion`` off is the anti-self-reward
    rule. A candidate that improves only the query that created it has
    demonstrated recall of its own evidence and nothing else, and promoting on
    that basis is the feedback loop this whole plane is built to keep closed.
    """

    enabled: bool = False
    require_shadow_replay: bool = True
    require_all_hard_gates: bool = True
    minimum_independent_queries: int = 3
    minimum_temporal_holdout_queries: int = 1
    minimum_target_metric_gain: float = 0.0
    maximum_control_regression: float = 0.0
    maximum_negative_exposure_increase: float = 0.0
    allow_originating_query_only_promotion: bool = False
    #: What happens to a candidate the evidence cannot yet decide:
    #: ``retain_candidate`` (default) or ``reject``. Retention is right --
    #: a rejection is permanent by design, and rejecting for *absence* of
    #: evidence would make a review queue that forgets things nobody has
    #: had a chance to demonstrate yet.
    insufficient_evidence_action: str = "retain_candidate"


@dataclass
class EvaluationSettings(ModelMixin):
    """The evaluation plane: measuring whether this region is getting better.

    Off by default and read-only when on. A run replays cohorts through the
    real search path, computes evidence-bearing metrics, and writes rows to the
    ``evaluation_*`` tables -- which are never indexed, never chunked and never
    returned by a search, because a region must not retrieve its own
    measurements as knowledge.

    **Fleet-safe by construction.** A run takes the evaluation lease
    (``pheasant.evaluation.runner.EVALUATION_LEASE``), so several API replicas
    pointed at one ``/state`` produce one run rather than N. It never takes
    ``sync_lock``: the scheduler holds that across all its work, and a
    thousand-query replay inside it would stall incremental sync for every
    source in the region -- exactly the mistake the observation plane's
    hot-to-cold roll was moved outside the lock to avoid.

    See ``docs/knowledge-effectiveness.md``.
    """

    enabled: bool = False
    #: Fire a run on the scheduler beat when the snapshot manifest shows a
    #: material change. Off by default: a run costs one search per query per
    #: variant, which is real work to start doing on a timer without asking.
    on_material_snapshot: bool = False
    #: …and never more often than this, whatever the trigger says. A corpus
    #: under active indexing changes materially every beat.
    minimum_interval_seconds: int = 3600
    on_release_boundary: bool = True
    #: Historical reconstruction ("what could the region have known at t")
    #: alongside current-state replay ("how does it handle that question now").
    #: Both are supported; a report always says which it ran.
    historical_reconstruction: bool = True
    #: Results requested per query per variant. The k values the metrics use
    #: are capped by this, so raising the metric k without raising this
    #: measures a truncated list.
    max_results: int = 10
    #: Retrieval mode the replay uses. ``hybrid`` is what production serves.
    mode: str = "hybrid"
    #: Ceiling on one run: queries × variants searches. A run that outgrows
    #: this is truncated and says so, rather than becoming the region's
    #: dominant workload.
    maximum_queries_per_run: int = 500
    maximum_runtime_seconds: int = 900
    #: Per-query metric rows kept in the report. The audit trail an aggregate
    #: resolves to, bounded so a large rolling cohort cannot produce a
    #: document nothing can open.
    maximum_stored_per_query_results: int = 200
    #: How long a running batch may go without stamping its heartbeat before
    #: another process may declare it dead and mark it ``interrupted``.
    #:
    #: A knob rather than a constant because the right value depends on how
    #: long a single (cohort, variant) replay takes here, and that is a
    #: property of the corpus. Too low and a slow-but-healthy batch is
    #: reclaimed out from under itself; too high and a stopped container shows
    #: a spinner for minutes longer than it needs to. The default is six
    #: heartbeats -- a run that missed that many has almost certainly died
    #: with its process.
    run_stale_seconds: float = 90.0
    #: Optional packs, each independently enabled. Every one of them is
    #: labelled diagnostic or optional in the report; none may enter a
    #: factual-accuracy claim.
    retrieval_diagnostics: bool = False
    binary_preference: bool = False
    #: Weighted geometric mean over normalized components. Empty (the default)
    #: means no composite is published at all, which is the specification's
    #: "no default universal accuracy score".
    composite_weights: dict[str, float] = field(default_factory=dict)
    proof: EvaluationProofSettings = field(default_factory=EvaluationProofSettings)
    cohorts: EvaluationCohortSettings = field(default_factory=EvaluationCohortSettings)
    variants: EvaluationVariantSettings = field(default_factory=EvaluationVariantSettings)
    gates: EvaluationGateSettings = field(default_factory=EvaluationGateSettings)
    promotion: EvaluationPromotionSettings = field(default_factory=EvaluationPromotionSettings)


@dataclass
class TuningTrackingSettings(ModelMixin):
    """Where experiment tracking is mirrored. ``/state`` is always the truth.

    ``backend`` is ``off`` (default), ``state`` (an explicit spelling of the
    same thing) or ``mlflow``. The MLflow sink needs the ``[tuning]`` extra and
    defaults to a **local file store** under ``<exports>/tuning/mlruns`` -- no
    server, no network, no credentials -- so a region can get run comparison
    and a parameter-versus-metric plot without operating anything. Point
    ``tracking_uri`` at a real server if you have one.

    A tracking backend that is missing, down or misconfigured never fails a
    batch: the rows are in ``/state`` either way and the mirror is a
    projection of them.
    """

    backend: str = "off"
    tracking_uri: str = ""
    experiment_name: str = "pheasant-retrieval-tuning"


@dataclass
class TuningAutoSettings(ModelMixin):
    """When a batch starts by itself, and whether it may change ranking.

    ``enabled`` and ``apply`` are separate switches on purpose, and the gap
    between them is the safety property. Running a batch is read-only: it
    produces a diagnosis, some trials and at most a *proposed* bundle.
    Applying one changes what every replica in the fleet serves. A region that
    wants continuous measurement without unattended re-ranking sets the first
    and not the second, which is the default.

    ``on_material_snapshot`` fires only where the scheduler runs, so API
    replicas never start batches -- the same rule the evaluation plane's
    auto-trigger follows.
    """

    enabled: bool = False
    apply: bool = False
    on_material_snapshot: bool = False
    minimum_interval_seconds: int = 86400


@dataclass
class TuningObjectiveSettings(ModelMixin):
    """What "better" means for this region. See ``pheasant.tuning.objective``.

    ``metric`` names a built-in objective: ``reciprocal_rank`` (default),
    ``recall_at_5``, ``recall_at_10``, ``hit_rate`` or ``balanced``. Each one
    is a different product decision, and each publishes what it *trades away*
    as well as what it optimizes — an objective without a stated trade is a
    preference presented as an optimum.

    ``weights`` overrides the name entirely with a custom combination over
    collected metrics, normalized to sum to one. A caller who wrote weights has
    been more specific than one who picked a label, so weights win.

    Getting this wrong is not a small thing. A region whose agents read one
    result wants ``reciprocal_rank``; one whose agents read a page and
    synthesize wants ``recall_at_10``, and would be actively harmed by a
    parameter set that sharpens rank one at the cost of dropping a document
    out of the list. Both are legitimate and they are not the same objective.
    """

    metric: str = "reciprocal_rank"
    weights: dict[str, float] = field(default_factory=dict)
    higher_is_better: bool = True


@dataclass
class TuningSettings(ModelMixin):
    """The tuning plane: finding which retrieval stage is failing, and fixing it.

    Off by default, and read-only when on unless ``auto.apply`` is set or
    somebody applies a bundle. A batch replays a cohort through the real search
    path with stage capture, attributes every miss to the step that lost it,
    proposes parameters only for the stages actually to blame, and gates any
    winner against a held-out cohort before it may change the region.

    **Fleet-scoped.** What a batch produces is a bundle of region-wide
    retrieval parameters. There is no per-request and no per-principal tuning:
    parameters that varied by caller would make two agents disagree about what
    the region contains, and would make every number the evaluation plane
    publishes a measurement of whoever happened to ask.

    **It yields.** The executor holds one slot, takes the ``__tuning__`` lease
    rather than ``sync_lock``, and stands down while the index queue has work
    in it -- a batch is a measurement and indexing is somebody waiting.

    See ``docs/retrieval-tuning.md``.
    """

    enabled: bool = False
    #: Results per query during a trial. The k values the metrics use are
    #: capped by this, so raising a metric k without raising this measures a
    #: truncated list.
    max_results: int = 10
    mode: str = "hybrid"
    #: Points evaluated by re-fusion — the cheap family, which needs no
    #: retrieval at all and can therefore be generous.
    refusion_trials: int = 400
    #: Points needing a real search per query. This is the number that decides
    #: how long a batch runs.
    requery_trials: int = 24
    #: Backstop on total searches, whatever the trial counts imply.
    max_searches: int = 5000
    #: Paired queries required before a delta may decide anything.
    minimum_paired_queries: int = 20
    #: Parameters an operator has settled and does not want re-litigated. A
    #: pinned name is never proposed.
    pinned_parameters: list[str] = field(default_factory=list)
    #: Index-queue depth above which a running batch stands down.
    max_index_queue_depth: int = 1
    #: Stand down while any source sync holds its lease.
    yield_to_sync: bool = True
    #: How long a batch may go without a heartbeat before another process may
    #: declare it dead and mark it ``interrupted``.
    stale_seconds: float = 90.0
    objective: TuningObjectiveSettings = field(default_factory=TuningObjectiveSettings)
    tracking: TuningTrackingSettings = field(default_factory=TuningTrackingSettings)
    auto: TuningAutoSettings = field(default_factory=TuningAutoSettings)


@dataclass
class ReadinessSettings(ModelMixin):
    """Whether this region can be *measured by somebody else*, and its limits.

    A third plane, and the one the other two do not cover. The evaluation
    plane asks how well retrieval is doing; the tuning plane asks which stage
    is failing; this one asks whether an outside harness can trust either
    answer — whether every submitted write reconciles, whether a result names
    the exact place it came from, whether an isolation boundary holds, and
    whether the region will say so in a form a machine can read.

    Off by default and read-only when on, like both of its siblings. Turning
    it on adds a contract endpoint and a checkable gate; it does not change
    what a search returns, what an index holds, or what a sync does.

    The thresholds below exist because a performance gate cannot be evaluated
    against an unstated number. The specification this implements makes that
    the one *missing decision* rather than a missing capability: the defaults
    here are deliberately generous, because a threshold that is present and
    loose can be tightened from evidence, and one that is absent turns every
    latency observation into an argument.

    See ``docs/stress-test-readiness.md``.
    """

    enabled: bool = False
    #: Paths and filenames that may never enter the searchable corpus.
    #: fnmatch patterns, tested against both the item's relative path and its
    #: bare filename. Empty by default: a region with no benchmark to protect
    #: pays one truth test per submitted item and nothing else.
    #:
    #: This is enforcement, not a report. A check that benchmark artifacts are
    #: absent can only run after they have already been indexed, and by then
    #: they have been retrievable — so the write is refused instead.
    corpus_denylist: list[str] = field(default_factory=list)
    #: Search latency a readiness run will accept, end to end, at p95.
    #: Generous on purpose (see above); the gate reports the observed value
    #: beside it either way, so tightening it is a config edit rather than a
    #: code change.
    max_search_latency_ms: float = 5000.0
    #: How long after a submission a receipt may take to reach ``accepted``.
    max_ingest_ack_ms: float = 30000.0
    #: How long after acceptance an item may take to become searchable. The
    #: index barrier's budget, and the number that decides whether a harness
    #: that queries immediately is early or the region is late.
    max_index_lag_ms: float = 120000.0
    #: Searches a latency probe issues. Below this a p95 is a statement about
    #: one or two queries, so the gate publishes no rate rather than a
    #: confident one — the floor `tuning.health` already keeps.
    latency_probe_queries: int = 12
    #: Concurrent writers the swarm probe drives. The default is small enough
    #: to run in a laptop container and large enough to interleave.
    concurrency_probe_writers: int = 4
    #: Items each concurrent writer submits.
    concurrency_probe_items: int = 5


#: Artifact kinds: composed ``files``, a saved ``report``, a whole ``thread``,
#: and a watched ``question`` (`services/watches.py`).
ARTIFACT_KINDS = ("files", "report", "thread", "question")


@dataclass
class ArtifactsSettings(ModelMixin):
    """What the region keeps of what it generates (`services/artifacts.py`).

    The runtime values live in ``/state`` (`services/artifact_settings.py`),
    laid over these, so a change made from the UI, HTTP or MCP reaches every
    replica without a restart; these are the defaults it starts from.
    """

    #: Whether anything can be saved at all (the Save buttons, ``save_artifact``).
    enabled: bool = True
    #: Keep every composed answer the moment it is written. Off: an answer is
    #: kept only when somebody saves it.
    auto_save: bool = False
    #: Start the artifacts sync the moment something is saved, so it is
    #: searchable within a sync; the schedule below is then the backstop.
    index_on_save: bool = True
    #: The ``artifacts`` source is indexed on the scheduler beat at most this
    #: often, never at save time: until then an artifact is readable from its
    #: row and marked ``pending``.
    index_interval_seconds: int = 1800
    #: Give way on the beat while content sources are syncing or queued.
    yield_to_content: bool = True
    #: Archive unpublished drafts older than this many days (``0`` keeps them). Archived
    #: is reversible: the row stays and its files leave the index, the way a
    #: memory record's TTL archive works.
    retention_days: int = 0
    #: The kinds retention applies to; empty is every kind.
    retention_kinds: list[str] = field(default_factory=list)
    #: Learning/validity/steering policies formerly configured under memory.
    #: None inherits the deprecated memory section when loading older configs.
    learning: MemorySettings | None = None
    #: Finished job histories, including evaluation and tuning runs. Zero keeps forever.
    job_retention_days: int = 30
    #: Extract headings for artifact browsing, section scope and graph traversal.
    taxonomy_enabled: bool = True
    #: Watched questions (`services/watches.py`): a saved question re-checked
    #: after every sync, re-answered only when its evidence changed.
    watches_enabled: bool = True
    #: How often the api reads the change feed for finished syncs to re-check
    #: watched questions against. Zero turns the re-check off (watching,
    #: unwatching and removal notices still work).
    watch_recheck_seconds: float = 15.0
    #: Watched questions one re-check pass re-answers at most; the rest wait
    #: for the next pass, so one sync cannot hold the answer slots.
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
        """Build the config tree from plain data.

        Nesting is derived from the dataclasses rather than wired by hand.
        This used to be ~90 lines of `if dc is ServerSettings: if "mcp" in raw:
        raw["mcp"] = build(McpSettings, ...)`, one branch per nested section —
        a fourth edit that rule 11's freshness test did not cover, so a section
        added without it loaded silently as defaults. Every section in this
        file was one forgotten line away from being ignored, and two were added
        during this work with exactly that hazard.

        What stays hand-written is what is genuinely not derivable: the source
        list, whose `path` is anchored to `workspace_root` and whose `type` may
        be a plugin string outside the enum, and the three state paths defaulted
        from `pheasant.state_path` at the end.
        ``data`` is laid over pheasant-kb's defaults first: see ``config/flagship.py``.
        """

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
                # Only a connector that reads the filesystem needs a real
                # path; for the rest it is schema ceremony, and a missing one
                # used to surface as a bare KeyError from the loader.
                if raw["type"] in FILESYSTEM_SOURCE_TYPES:
                    raise ValueError(
                        f"source {raw.get('name')!r} (type {raw['type'].value}) needs a path"
                    )
                raw["path"] = PLACEHOLDER_SOURCE_PATH
            src_path = Path(raw["path"])
            # Anchor a relative filesystem source path to workspace_root so a
            # config written as `path: docs` means "<workspace_root>/docs", not
            # "<cwd>/docs" — the container CWD is /app, which would silently
            # resolve off the mounted workspace and index nothing.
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
        """The source as the sync path should actually see it.

        Three deployment-wide policies are folded in here rather than at every
        call site, because the connector API takes only ``(source, state)``
        and third-party plugins must keep working unchanged:

        * ``security.default_exclude_secrets`` unions :data:`SECRET_EXCLUDES`
          into the exclude list. This has to happen *after* any caller-
          supplied ``exclude``, because supplying one replaces the field
          wholesale — which used to drop every credential pattern silently.
        * ``sync.limits`` fills in a per-source budget when the source does
          not carry its own.
        * ``sync.source_processing`` overrides chunk size and taxonomy when
          configured, including for sources registered after startup.

        ``max_depth`` overrides the source's own depth for this call, and
        ``full_scan`` means "I know what I am asking for": no depth cap and
        no budget. Both are per-invocation, never persisted.
        """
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
        """The configured knowledge base's label: ``display_name``, else its id."""
        return (self.pheasant.display_name or "").strip() or self.pheasant.name

    @property
    def knowledge_base_alias(self) -> str | None:
        """The slug of ``display_name`` when it differs from the id, else None."""
        label = (self.pheasant.display_name or "").strip().lower()
        alias = re.sub(r"[^a-z0-9]+", "-", label).strip("-")[:48].strip("-")
        return alias if alias and alias != self.pheasant.name else None

    @property
    def state_path(self) -> Path:
        return self.pheasant.state_path
