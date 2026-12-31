from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from pheasant.telemetry.surface import register_counters as register_trace_counters

_NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")

DEFAULT_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
)

LabelValues = tuple[tuple[str, str], ...]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels_to_key(labels: dict[str, str] | None) -> LabelValues:
    if not labels:
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in labels.items()))


def _render_labels(labels: LabelValues, extra: tuple[tuple[str, str], ...] = ()) -> str:
    pairs = [*labels, *extra]
    if not pairs:
        return ""
    body = ",".join(f'{name}="{_escape(value)}"' for name, value in pairs)
    return "{" + body + "}"


def _format(value: float) -> str:
    if value == float("inf"):
        return "+Inf"
    if value == float("-inf"):
        return "-Inf"
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        return str(int(value))
    return repr(value)


@dataclass
class _Metric:
    name: str
    help: str
    kind: str
    label_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _NAME_RE.match(self.name):
            raise ValueError(f"invalid metric name: {self.name!r}")
        for label in self.label_names:
            if not _NAME_RE.match(label):
                raise ValueError(f"invalid label name: {label!r}")


@dataclass
class _Series(_Metric):
    values: dict[LabelValues, float] = field(default_factory=dict)

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]
        for labels, value in sorted(self.values.items()):
            lines.append(f"{self.name}{_render_labels(labels)} {_format(value)}")
        return lines


@dataclass
class _Histogram(_Metric):
    buckets: tuple[float, ...] = DEFAULT_BUCKETS
    counts: dict[LabelValues, list[int]] = field(default_factory=dict)
    sums: dict[LabelValues, float] = field(default_factory=dict)
    totals: dict[LabelValues, int] = field(default_factory=dict)

    def observe(self, value: float, labels: LabelValues) -> None:
        counts = self.counts.setdefault(labels, [0] * len(self.buckets))
        for index, bound in enumerate(self.buckets):
            if value <= bound:
                counts[index] += 1
        self.sums[labels] = self.sums.get(labels, 0.0) + value
        self.totals[labels] = self.totals.get(labels, 0) + 1

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        for labels in sorted(self.counts):
            counts = self.counts[labels]
            for index, bound in enumerate(self.buckets):
                bucket_labels = _render_labels(labels, (("le", _format(bound)),))
                lines.append(f"{self.name}_bucket{bucket_labels} {counts[index]}")
            total = self.totals.get(labels, 0)
            inf_labels = _render_labels(labels, (("le", "+Inf"),))
            rendered = _render_labels(labels)
            lines.append(f"{self.name}_bucket{inf_labels} {total}")
            lines.append(f"{self.name}_sum{rendered} {_format(self.sums.get(labels, 0.0))}")
            lines.append(f"{self.name}_count{rendered} {total}")
        return lines


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._metrics: dict[str, _Series | _Histogram] = {}

    def counter(self, name: str, help: str, label_names: tuple[str, ...] = ()) -> None:
        self._register(_Series(name=name, help=help, kind="counter", label_names=label_names))

    def gauge(self, name: str, help: str, label_names: tuple[str, ...] = ()) -> None:
        self._register(_Series(name=name, help=help, kind="gauge", label_names=label_names))

    def histogram(
        self,
        name: str,
        help: str,
        label_names: tuple[str, ...] = (),
        buckets: tuple[float, ...] = DEFAULT_BUCKETS,
    ) -> None:
        self._register(
            _Histogram(
                name=name,
                help=help,
                kind="histogram",
                label_names=label_names,
                buckets=tuple(sorted(buckets)),
            )
        )

    def _register(self, metric: _Series | _Histogram) -> None:
        with self._lock:
            if metric.name not in self._metrics:
                self._metrics[metric.name] = metric

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        key = _labels_to_key(labels)
        with self._lock:
            metric = self._metrics.get(name)
            if isinstance(metric, _Series):
                metric.values[key] = metric.values.get(key, 0.0) + value

    def set(self, name: str, value: float, **labels: str) -> None:
        key = _labels_to_key(labels)
        with self._lock:
            metric = self._metrics.get(name)
            if isinstance(metric, _Series):
                metric.values[key] = value

    def replace(self, name: str, values: dict[str, float], *, label: str = "source") -> None:
        with self._lock:
            metric = self._metrics.get(name)
            if isinstance(metric, _Series):
                metric.values = {
                    _labels_to_key({label: key}): float(inner) for key, inner in values.items()
                }

    def observe(self, name: str, value: float, **labels: str) -> None:
        key = _labels_to_key(labels)
        with self._lock:
            metric = self._metrics.get(name)
            if isinstance(metric, _Histogram):
                metric.observe(value, key)

    def value(self, name: str, **labels: str) -> float | None:
        key = _labels_to_key(labels)
        with self._lock:
            metric = self._metrics.get(name)
            if isinstance(metric, _Series):
                return metric.values.get(key)
            if isinstance(metric, _Histogram):
                total = metric.totals.get(key)
                return None if total is None else float(total)
        return None

    def render(self) -> str:
        with self._lock:
            metrics = list(self._metrics.values())
        lines: list[str] = []
        for metric in sorted(metrics, key=lambda m: m.name):
            lines.extend(metric.render())
        return "\n".join(lines) + "\n"


REGISTRY = MetricsRegistry()


def record_memory_write(outcome: str, fold: str | None) -> None:
    REGISTRY.inc("pheasant_memory_writes_total", outcome=outcome)
    if fold:
        REGISTRY.inc("pheasant_memory_l0_folds_total", kind=fold)
    created = REGISTRY.value("pheasant_memory_writes_total", outcome="created") or 0.0
    normalized = REGISTRY.value("pheasant_memory_l0_folds_total", kind="normalized") or 0.0
    total = created + normalized
    ratio = round(normalized / total, 6) if total else 0.0
    REGISTRY.set("pheasant_memory_reinforcement_ratio", ratio)


def resident_bytes() -> float | None:
    try:
        with open("/proc/self/status", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return float(line.split()[1]) * 1024.0
    except OSError:
        pass
    try:
        import ctypes
        import sys

        if sys.platform == "win32":
            from ctypes import wintypes

            class ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(ProcessMemoryCounters),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            process = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
                return float(counters.WorkingSetSize)
    except Exception:  # pragma: no cover - platform API unavailable
        pass
    try:
        import resource
        import sys

        maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return float(maxrss) if sys.platform == "darwin" else float(maxrss) * 1024.0
    except Exception:  # pragma: no cover - platform-specific
        return None


def register_default_metrics(version: str) -> None:
    REGISTRY.gauge("pheasant_up", "1 when the process is serving.")
    REGISTRY.gauge("pheasant_build_info", "Build metadata; value is always 1.", ("version",))
    REGISTRY.gauge("pheasant_process_resident_bytes", "Resident set size of this process.")
    REGISTRY.gauge("pheasant_process_start_time_seconds", "Unix start time of this process.")

    REGISTRY.gauge("pheasant_index_queue_depth", "Sources queued or running in an index job.")
    REGISTRY.gauge("pheasant_index_inflight", "Index jobs currently running.")
    REGISTRY.gauge(
        "pheasant_indexer_leader",
        "1 on the elected indexer orchestrator; standby indexers report 0.",
    )

    REGISTRY.counter(
        "pheasant_graph_reloads_total",
        "Graph generations picked up by a serving replica, by trigger: "
        "'event' (announced on the broker) or 'poll' (found by the backstop "
        "stat). A region where every reload is 'poll' is one whose "
        "announcements are not arriving.",
        ("trigger",),
    )
    REGISTRY.gauge(
        "pheasant_graph_generation_age_seconds",
        "Seconds since the graph generation this process serves was "
        "published. Not a staleness measure on its own -- an idle region's "
        "graph is legitimately old -- but a replica whose age exceeds its "
        "neighbours' is one that missed a reload.",
    )
    REGISTRY.gauge(
        "pheasant_commit_authority_saturation",
        "Fraction of the last five minutes the sole commit authority spent "
        "indexing (0-1). One indexer owns the commit stream for a knowledge "
        "base and extra indexers are hot standbys, so sustained above 0.8 "
        "means more workers will not help and the region should be sharded "
        "(`pheasant shard plan`). Absent on a process that is not the commit "
        "authority, and absent before the window has enough observation to "
        "publish a rate. See pheasant.sync.saturation.",
    )
    REGISTRY.gauge(
        "pheasant_index_dead_letters",
        "Index tasks that exhausted their attempts and need attention.",
    )
    REGISTRY.gauge(
        "pheasant_index_preparation_backlog",
        "Files still awaiting preparation in active index jobs.",
    )
    REGISTRY.gauge(
        "pheasant_index_progress_ratio",
        "Fraction of the current pass complete, per source (0-1).",
        ("source",),
    )
    REGISTRY.gauge(
        "pheasant_index_files_per_second",
        "Observed throughput of the current pass, per source.",
        ("source",),
    )
    REGISTRY.gauge(
        "pheasant_index_eta_seconds",
        "Estimated seconds remaining for the current pass, per source.",
        ("source",),
    )
    REGISTRY.gauge(
        "pheasant_index_stalled",
        "1 when a running source has not reported progress within its stall window.",
        ("source",),
    )
    REGISTRY.gauge(
        "pheasant_sync_last_success_timestamp_seconds",
        "Unix time of the last successful sync, per source.",
        ("source",),
    )
    REGISTRY.counter(
        "pheasant_index_files_total",
        "Files resolved by an index pass, by outcome.",
        ("source", "outcome"),
    )
    REGISTRY.counter("pheasant_index_bytes_total", "Bytes read by index passes.", ("source",))
    REGISTRY.counter(
        "pheasant_index_jobs_total", "Index jobs that reached a terminal state.", ("status",)
    )

    REGISTRY.counter(
        "pheasant_requests_shed_total",
        "Requests refused with 429 because this replica was at its concurrency limit.",
        ("path",),
    )
    REGISTRY.gauge("pheasant_requests_inflight", "Requests currently being served.")
    REGISTRY.gauge(
        "pheasant_requests_capacity_remaining",
        "Immediately available request slots when concurrency limiting is enabled.",
    )
    REGISTRY.gauge("pheasant_draining", "1 while this process is draining after SIGTERM.")
    REGISTRY.gauge(
        "pheasant_threadpool_tokens_total",
        "Size of anyio's shared worker-thread pool.",
    )
    REGISTRY.gauge(
        "pheasant_threadpool_tokens_available",
        "Unborrowed tokens in anyio's shared worker-thread pool right now.",
    )
    REGISTRY.histogram("pheasant_search_duration_seconds", "Search latency.", ("mode",))
    REGISTRY.counter(
        "pheasant_search_total", "Searches answered, by mode and outcome.", ("mode", "outcome")
    )
    REGISTRY.counter(
        "pheasant_embedding_requests_total",
        "Embedding provider requests, by outcome.",
        ("outcome",),
    )
    REGISTRY.histogram(
        "pheasant_answer_stage_seconds",
        "Seconds each stage of an answer, search or agent step took, by surface.",
        ("stage", "surface"),
    )
    REGISTRY.counter(
        "pheasant_answer_cache_total",
        "Questions by what the kept-answer lookup did: hit, checked_hit, miss, changed, "
        "expired, unchecked or skipped.",
        ("outcome",),
    )
    REGISTRY.counter(
        "pheasant_assistant_route_total",
        "Questions answered, by intent, depth, visual and what decided the depth.",
        ("intent", "depth", "visual", "depth_by"),
    )
    REGISTRY.counter(
        "pheasant_assistant_visual_total",
        "Visuals built for answers, by type and status (ok / declined).",
        ("type", "status"),
    )
    REGISTRY.counter(
        "pheasant_assistant_visual_model_total",
        "Model diagram attempts, by provider and outcome "
        "(drawn / repaired / ungrounded / unreadable / no_reply / fallback).",
        ("provider", "outcome"),
    )
    REGISTRY.counter(
        "pheasant_assistant_decision_total",
        "Decisions API judgements, by gate (sufficiency / followup / prune / accept) and "
        "outcome (sufficient / insufficient / chosen / none / pruned / kept / accepted / "
        "rejected / repaired / unavailable).",
        ("gate", "outcome"),
    )
    REGISTRY.histogram(
        "pheasant_assistant_decision_seconds",
        "Decisions API request latency, by gate.",
        ("gate",),
    )
    REGISTRY.counter(
        "pheasant_assistant_decision_shadow_total",
        "Shadowed judgements compared with the decision that was acted on.",
        ("gate", "agreement"),
    )

    REGISTRY.counter(
        "pheasant_retrieval_arm_total",
        "Arm executions, by arm and outcome ('ok', 'empty', 'failed', 'skipped'). "
        "'skipped' is the graph arm passing its time limit in a hybrid search. "
        "'empty' and 'failed' are separate because 'the vector index is down' "
        "and 'the vector index has nothing for this query' call for opposite "
        "responses and are indistinguishable downstream.",
        ("arm", "outcome"),
    )
    REGISTRY.counter(
        "pheasant_retrieval_lexical_total",
        "Text-arm searches by the mechanism that ranked them. index: "
        "'pg_textsearch' (BM25 index), 'tsvector', 'fts5' (SQLite) or 'like' "
        "(the last-resort scan). path, for pg_textsearch: 'index' (one fenced "
        "scan), 'widened' (a selective filter needed a deeper scan) or "
        "'unfenced' (too selective for any scan depth; at most 2,000 matching rows "
        "scored directly). For "
        "tsvector: 'configured', 'as_of' (a search of the past), 'weights_differ' "
        "(a tuning bundle moved a "
        "column weight off the index's), 'no_terms' or 'bm25_failed'. On a "
        "Postgres region anything but pg_textsearch is the slow path.",
        ("index", "path"),
    )
    REGISTRY.histogram(
        "pheasant_retrieval_arm_candidates",
        "Candidates an arm returned before any filter ran.",
        ("arm",),
        buckets=(0.0, 1.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0),
    )
    REGISTRY.counter(
        "pheasant_retrieval_filtered_total",
        "Candidates removed after retrieval, by filter and arm. A filter that "
        "drops most of what the arms found is either an over-narrow policy or "
        "an under-sized over-fetch window, and both are invisible in the "
        "result count alone.",
        ("filter", "arm"),
    )
    REGISTRY.counter(
        "pheasant_retrieval_fusion_contributions_total",
        "Returned results credited to each arm combination "
        "(e.g. 'text', 'text+vector'). Agreement between arms is what RRF "
        "promotes, so a corpus where nothing is ever multi-arm is one where "
        "hybrid search is costing latency for a single arm's ordering.",
        ("arms",),
    )
    REGISTRY.histogram(
        "pheasant_retrieval_fusion_depth",
        "Fused candidates considered before truncation. Much larger than "
        "max_results means the merge is discarding a lot; roughly equal means "
        "the arms are not over-fetching enough to rank anything.",
        buckets=(0.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0),
    )
    REGISTRY.counter(
        "pheasant_retrieval_truncated_total",
        "Searches where the fused list was longer than the results returned.",
    )
    REGISTRY.counter(
        "pheasant_retrieval_empty_total",
        "Searches that returned nothing, by the last stage that still had "
        "candidates. This is the live version of the tuning plane's stage "
        "histogram: a region whose empties are mostly 'no_candidates' has an "
        "indexing problem, and one whose empties are mostly 'filters' has a "
        "policy problem.",
        ("stage",),
    )

    REGISTRY.gauge("pheasant_graph_nodes", "Nodes in the loaded graph.")
    REGISTRY.gauge("pheasant_graph_edges", "Edges in the loaded graph.")

    REGISTRY.gauge(
        "pheasant_memory_records",
        "Live (non-archived) memory records, per scope and tier.",
        ("scope", "tier"),
    )
    REGISTRY.counter(
        "pheasant_memory_writes_total", "memory_write calls, by outcome.", ("outcome",)
    )
    REGISTRY.histogram("pheasant_memory_maintenance_seconds", "One consolidation pass.")

    REGISTRY.counter(
        "pheasant_memory_compactions_total",
        "New memory_compactions ledger rows written, by op.",
        ("op",),
    )
    REGISTRY.histogram("pheasant_memory_compaction_seconds", "One L1/L2 clustering pass.")
    REGISTRY.gauge(
        "pheasant_memory_candidates",
        "Open proposals awaiting a decision, by status. A queue that only ever "
        "grows means nobody is reviewing it; one stuck at zero with traffic "
        "means the thresholds are never met.",
        ("status",),
    )
    REGISTRY.counter(
        "pheasant_memory_formations_total",
        "Records formed from observed interactions, by rule and outcome "
        "('created' for a session's first digest, 'refined' for one that "
        "superseded its own previous version).",
        ("rule_id", "outcome"),
    )
    REGISTRY.counter(
        "pheasant_memory_synthesis_calls_total",
        "L3 synthesis cluster attempts, by outcome "
        "(synthesized|cached|empty|collision) — never incremented when "
        "memory.synthesis.enabled is false, since no cluster is attempted.",
        ("outcome",),
    )
    REGISTRY.counter(
        "pheasant_memory_l0_folds_total",
        "Writes folded into an existing record by L0 admission, by kind: "
        "'exact' (byte-identical, pre-Phase-1 dedup) or 'normalized' "
        "(a paraphrase matched on its normalized key).",
        ("kind",),
    )
    REGISTRY.gauge(
        "pheasant_memory_reinforcement_ratio",
        "Of the writes that either created a record or were folded as a "
        "paraphrase, the fraction folded. Byte-identical repeats are in "
        "neither half — they never would have become a record.",
    )

    REGISTRY.counter(
        "pheasant_interaction_events_total",
        "Interactions observed, by surface, operation and outcome.",
        ("modality", "operation", "status"),
    )
    REGISTRY.counter(
        "pheasant_interaction_events_dropped_total",
        "Observations discarded rather than recorded, by reason: "
        "'buffer_full' (the request-path ring overflowed), 'queue_full' "
        "(the log queue is past max_queue_depth), 'malformed' (no trace id "
        "or no timestamp -- the two things every row must have), 'no_sink' "
        "(nowhere writable and no spool configured), or 'error'.",
        ("reason",),
    )
    register_trace_counters(REGISTRY)
    from pheasant.federation.telemetry import register as register_live

    register_live(REGISTRY)
    REGISTRY.gauge(
        "pheasant_interaction_rows",
        "Interaction rows currently in the hot store (/state).",
    )
    REGISTRY.gauge(
        "pheasant_interaction_buffer_depth",
        "Events buffered on this process, awaiting a flush.",
    )
    REGISTRY.gauge(
        "pheasant_log_queue_depth",
        "Log-tier batches awaiting a worker, by status. The signal a "
        "`--role logger` tier scales on — deliberately separate from "
        "`pheasant_index_queue_depth`, since the two queues are different "
        "tables with different failure modes.",
        ("status",),
    )
    REGISTRY.gauge(
        "pheasant_log_dead_letters",
        "Log batches set aside after exhausting their attempts.",
    )
    REGISTRY.histogram(
        "pheasant_log_roll_seconds",
        "One hot-to-cold roll pass (Parquet write plus the delete that follows it).",
    )
    REGISTRY.counter(
        "pheasant_log_rolled_rows_total",
        "Interaction rows moved out of the hot store, by disposition: "
        "'cold' (written to Parquet first) or 'dropped' (cold storage off).",
        ("disposition",),
    )

    REGISTRY.gauge(
        "pheasant_worker_up",
        "1 when a remote preparation worker answered its last probe.",
        ("endpoint",),
    )

    REGISTRY.set("pheasant_up", 1.0)
    REGISTRY.set("pheasant_build_info", 1.0, version=version)
    REGISTRY.set("pheasant_process_start_time_seconds", _PROCESS_START)


_PROCESS_START = time.time()


def render_with(sample: dict[str, Any] | None = None) -> str:
    rss = resident_bytes()
    if rss is not None:
        REGISTRY.set("pheasant_process_resident_bytes", rss)
    for name, value in (sample or {}).items():
        if isinstance(value, dict):
            REGISTRY.replace(name, {str(k): float(v) for k, v in value.items()})
        elif value is not None:
            REGISTRY.set(name, float(value))
    return REGISTRY.render()
