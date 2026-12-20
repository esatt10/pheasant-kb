from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pheasant.sync.saturation import SHARD_THRESHOLD

NODES_PER_FILE = 6.3

RSS_BYTES_PER_NODE = 2400

GRAPH_SHARE_OF_RSS = 0.6

GRAPH_ROW_BYTES_PER_NODE = 1640

STATE_BYTES_PER_CORPUS_BYTE = 4.0

VECTOR_BYTES_PER_CHUNK_PER_DIM = 4

BYTES_PER_CHUNK = 2728

SECONDS_PER_1K_FILES = 3.3

EMBEDDING_TIME_MULTIPLIER: float | None = None

COMMIT_AUTHORITY_WARN_HOURS = 12.0

SHARD_ON_SATURATION = SHARD_THRESHOLD

_MEMORY_LADDER = (0.5, 1, 2, 4, 6, 8, 12, 16, 24, 32, 48, 64)


@dataclass(frozen=True)
class Projection:
    files: int
    corpus_bytes: int
    nodes: int
    chunks: int
    rss_bytes: int
    state_bytes: int
    index_seconds: float
    recommended_memory: str
    shards: int
    warnings: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "files": self.files,
            "corpus_bytes": self.corpus_bytes,
            "corpus_mb": round(self.corpus_bytes / (1024 * 1024), 1),
            "graph_nodes": self.nodes,
            "chunks": self.chunks,
            "projected_rss_bytes": self.rss_bytes,
            "projected_rss_gb": round(self.rss_bytes / 1e9, 2),
            "projected_state_bytes": self.state_bytes,
            "projected_state_gb": round(self.state_bytes / 1e9, 2),
            "projected_index_seconds": round(self.index_seconds, 1),
            "projected_index_minutes": round(self.index_seconds / 60, 1),
            "recommended_memory": self.recommended_memory,
            "recommended_shards": self.shards,
            "warnings": list(self.warnings),
        }


def recommend_memory(rss_bytes: int) -> str:
    gib = rss_bytes * 1.5 / (1024**3)
    for candidate in _MEMORY_LADDER:
        if gib <= candidate:
            return f"{candidate:g}Gi"
    return f"{int(gib) + 1}Gi"


def project(
    files: int,
    corpus_bytes: int = 0,
    *,
    embedding_dimensions: int = 0,
    max_nodes_per_shard: int = 1_500_000,
    seconds_per_1k_files: float = SECONDS_PER_1K_FILES,
    graph_format: str = "rows",
    nodes: int | None = None,
) -> Projection:
    files = max(0, int(files))
    corpus_bytes = max(0, int(corpus_bytes))
    nodes = int(files * NODES_PER_FILE) if nodes is None else max(0, int(nodes))
    chunks = int(corpus_bytes / BYTES_PER_CHUNK) if corpus_bytes else files
    chunks = max(chunks, files)
    rss = int(nodes * RSS_BYTES_PER_NODE / GRAPH_SHARE_OF_RSS)

    state = int(corpus_bytes * STATE_BYTES_PER_CORPUS_BYTE) if corpus_bytes else 0
    if embedding_dimensions > 0:
        state += chunks * embedding_dimensions * VECTOR_BYTES_PER_CHUNK_PER_DIM
    if graph_format == "rows":
        state += nodes * GRAPH_ROW_BYTES_PER_NODE

    seconds = files / 1000.0 * seconds_per_1k_files
    shards = max(1, -(-nodes // max(1, max_nodes_per_shard)))

    warnings: list[str] = []
    if shards > 1:
        warnings.append(
            f"{nodes:,} nodes exceeds the {max_nodes_per_shard:,}-node budget for one "
            f"region; `pheasant shard plan` proposes a {shards}-way split."
        )
    if seconds > COMMIT_AUTHORITY_WARN_HOURS * 3600:
        warnings.append(
            f"a first index of {files:,} files takes about {seconds / 3600:.0f}h on one "
            "indexer, and one indexer is the whole of a region's commit capacity — extra "
            "indexers for a shard are hot standbys, not throughput. Split the corpus "
            "(`pheasant shard plan`) or plan the window; watch "
            f"pheasant_commit_authority_saturation (shard above {SHARD_ON_SATURATION}) "
            "once it is running."
        )
    if embedding_dimensions > 0 and EMBEDDING_TIME_MULTIPLIER is None:
        warnings.append(
            "index time excludes embedding: a network embedder's throughput is the "
            "provider's rate limit, not pheasant's, and is not projected here."
        )
    return Projection(
        files=files,
        corpus_bytes=corpus_bytes,
        nodes=nodes,
        chunks=chunks,
        rss_bytes=rss,
        state_bytes=state,
        index_seconds=seconds,
        recommended_memory=recommend_memory(rss),
        shards=shards,
        warnings=tuple(warnings),
    )


BYTES_PER_INTERACTION_EVENT = 950

BYTES_PER_CHAT_INTERACTION = 2200


BYTES_PER_EVALUATION_PROOF = 420

BYTES_PER_EVALUATION_METRIC = 2200

BYTES_PER_EVALUATION_REPORT = 120_000

BYTES_PER_REPLAY_CHECKPOINT_QUERY = 800

SECONDS_PER_QUERY_VARIANT = 0.008

EVALUATION_EMBEDDING_SLOWDOWN: float | None = None


@dataclass(frozen=True)
class EvaluationProjection:
    queries: int
    variants: int
    cohorts: int
    replays: int
    run_seconds: float
    peak_checkpoint_bytes: int
    state_bytes_per_run: int
    state_bytes_per_year: int
    recommended_memory: str
    warnings: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "queries_per_cohort": self.queries,
            "variants": self.variants,
            "cohorts": self.cohorts,
            "replays_per_run": self.replays,
            "projected_run_seconds": round(self.run_seconds, 1),
            "projected_run_minutes": round(self.run_seconds / 60, 1),
            "peak_checkpoint_bytes": self.peak_checkpoint_bytes,
            "peak_checkpoint_mb": round(self.peak_checkpoint_bytes / (1024 * 1024), 1),
            "state_bytes_per_run": self.state_bytes_per_run,
            "state_mb_per_run": round(self.state_bytes_per_run / (1024 * 1024), 1),
            "state_bytes_per_year": self.state_bytes_per_year,
            "state_gb_per_year": round(self.state_bytes_per_year / 1e9, 2),
            "recommended_memory": self.recommended_memory,
            "warnings": list(self.warnings),
        }


def project_evaluation(
    queries_per_cohort: int,
    *,
    variants: int = 6,
    cohorts: int = 6,
    runs_per_day: float = 1.0,
    proofs_per_query: float = 2.0,
    embeddings_enabled: bool = False,
    per_query_metric_rows: int = 3,
    max_stored_per_query_results: int = 200,
) -> EvaluationProjection:
    queries = max(0, int(queries_per_cohort))
    variants = max(1, int(variants))
    cohorts = max(1, int(cohorts))
    replays = queries * variants * cohorts

    run_seconds = replays * SECONDS_PER_QUERY_VARIANT
    warnings: list[str] = []
    if embeddings_enabled:
        warnings.append(
            "Embeddings are on: every replayed query makes an embedding call, so the run "
            "time above is a floor bounded by your provider's rate limit, not by pheasant. "
            "No multiplier is applied because a measured one would describe the stub."
        )

    stored_per_metric = min(queries, max(0, int(max_stored_per_query_results)))
    metric_rows = stored_per_metric * per_query_metric_rows * variants * cohorts
    metric_rows += variants * cohorts * 24
    state_per_run = (
        metric_rows * BYTES_PER_EVALUATION_METRIC
        + BYTES_PER_EVALUATION_REPORT
        + queries * cohorts * 400
    )
    proof_bytes = int(queries * proofs_per_query * BYTES_PER_EVALUATION_PROOF)
    per_year = int(state_per_run * max(0.0, runs_per_day) * 365) + proof_bytes

    peak_checkpoints = replays * BYTES_PER_REPLAY_CHECKPOINT_QUERY

    if per_year > 20 * 1024**3:
        warnings.append(
            "Over 20 GiB of evaluation state a year at this rate. Lower "
            "`evaluation.maximum_stored_per_query_results`, run less often, or prune old "
            "runs -- the per-query rows are the audit trail, and they are most of this."
        )
    if run_seconds > 900:
        warnings.append(
            "A run projects past the default `maximum_runtime_seconds` (900s) and would be "
            "truncated. Lower `maximum_queries_per_run`, or raise the budget deliberately."
        )

    rss = 256 * 1024**2 + replays * 4096
    return EvaluationProjection(
        queries=queries,
        variants=variants,
        cohorts=cohorts,
        replays=replays,
        run_seconds=run_seconds,
        peak_checkpoint_bytes=peak_checkpoints,
        state_bytes_per_run=state_per_run,
        state_bytes_per_year=per_year,
        recommended_memory=recommend_memory(rss),
        warnings=tuple(warnings),
    )


def observation_state_bytes(
    events_per_day: int,
    retention_days: int,
    *,
    chat_share: float = 0.0,
) -> int:
    share = min(1.0, max(0.0, float(chat_share)))
    per_event = BYTES_PER_INTERACTION_EVENT * (1.0 - share) + BYTES_PER_CHAT_INTERACTION * share
    return int(max(0, events_per_day) * max(0, retention_days) * per_event)


def fleet_for(files: int) -> dict[str, Any]:
    projection = project(files)
    shards = projection.shards
    workers = max(0, min(8, files // 25_000)) * shards
    return {
        "shards": shards,
        "indexers": shards,
        "api_replicas": 2 if files < 250_000 else 3,
        "workers": workers,
        "loggers": 1,
        "memory_per_region": projection.recommended_memory,
        "single_container_is_enough": shards == 1 and files < 150_000,
    }
