from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORDS = (
    "amber quartz falcon delta harbor juniper krypton lumen meadow nova "
    "onyx prism quill rustic saffron timber umber vertex willow zephyr "
    "basalt cedar dune ember flint garnet"
).split()

REGIONS = ["us-east-2", "eu-west-1", "ap-south-1", "us-west-2", "sa-east-1"]
OWNERS = ["ada", "bhaskara", "curie", "darwin", "euler", "fermi", "gauss"]


@dataclass(frozen=True)
class MemoryBenchSpec:
    n_facts: int = 30
    n_distractors: int = 120
    n_updates: int = 10
    n_abstain: int = 10
    k: int = 5
    seed: int = 1337
    mode: str = "hybrid"
    n_sync_probes: int = 8


@dataclass
class MemoryBenchReport:
    recall_at_k: float
    update_accuracy: float
    stale_leak_rate: float
    abstention_accuracy: float
    spec: MemoryBenchSpec
    contradiction_rate: float = 0.0
    staleness_p50_days: float = 0.0
    staleness_p95_days: float = 0.0
    bytes_per_record: float = 0.0
    write_latency_ms: float = 0.0
    write_latency_sync_ms: float = 0.0
    search_latency_ms: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "recall_at_k": self.recall_at_k,
            "update_accuracy": self.update_accuracy,
            "stale_leak_rate": self.stale_leak_rate,
            "abstention_accuracy": self.abstention_accuracy,
            "k": self.spec.k,
            "n_facts": self.spec.n_facts,
            "n_distractors": self.spec.n_distractors,
            "n_updates": self.spec.n_updates,
            "n_abstain": self.spec.n_abstain,
            "seed": self.spec.seed,
            "mode": self.spec.mode,
            "contradiction_rate": self.contradiction_rate,
            "staleness_p50_days": self.staleness_p50_days,
            "staleness_p95_days": self.staleness_p95_days,
            "bytes_per_record": self.bytes_per_record,
            "write_latency_ms": self.write_latency_ms,
            "write_latency_sync_ms": self.write_latency_sync_ms,
            "search_latency_ms": self.search_latency_ms,
        }


def _codename(rng: random.Random) -> str:
    return f"{rng.choice(WORDS)}{rng.choice(WORDS)}{rng.randrange(100, 999)}"


def generate_cases(spec: MemoryBenchSpec) -> dict[str, list[dict[str, str]]]:
    rng = random.Random(spec.seed)
    seen: set[str] = set()

    def fresh_codename() -> str:
        while True:
            name = _codename(rng)
            if name not in seen:
                seen.add(name)
                return name

    facts = []
    for _ in range(spec.n_facts):
        service = fresh_codename()
        region, owner = rng.choice(REGIONS), rng.choice(OWNERS)
        facts.append(
            {
                "service": service,
                "text": f"The {service} service runs in {region} and is owned by {owner}.",
                "query": f"where does the {service} service run",
                "region": region,
            }
        )
    distractors = [
        {
            "text": (
                f"Note {i}: the {fresh_codename()} experiment logged "
                f"{rng.randrange(10, 500)} samples during review."
            )
        }
        for i in range(spec.n_distractors)
    ]
    updates = []
    for case in facts[: spec.n_updates]:
        new_region = rng.choice([r for r in REGIONS if r != case["region"]])
        updates.append(
            {
                "service": case["service"],
                "old_text": case["text"],
                "new_text": (
                    f"The {case['service']} service now runs in {new_region} after the migration."
                ),
                "query": case["query"],
            }
        )
    abstain = [{"query": f"{fresh_codename()} deployment status"} for _ in range(spec.n_abstain)]
    return {"facts": facts, "distractors": distractors, "updates": updates, "abstain": abstain}


def _hit_paths(
    tools: Any, kb: str, query: str, k: int, mode: str, timer: list[float] | None = None
) -> list[str]:
    started = time.perf_counter()
    payload = tools.search_context(kb, query, mode=mode, max_results=k, complete=True)
    if timer is not None:
        timer.append(time.perf_counter() - started)
    out: list[str] = []
    for item in payload["results"]:
        memory = item.get("memory")
        if isinstance(memory, dict) and memory.get("record_id"):
            out.append(str(memory["record_id"]))
        else:
            out.append(str(item.get("relative_path") or ""))
    return out


def run_memory_recall_benchmark(
    tools: Any, spec: MemoryBenchSpec | None = None, *, knowledge_base: str | None = None
) -> MemoryBenchReport:
    from pheasant.artifacts.maintenance import run_memory_maintenance
    from pheasant.artifacts.store import memory_source

    spec = spec or MemoryBenchSpec()
    kb = knowledge_base or tools.config.pheasant.name
    source = memory_source(tools.config, tools.state)
    if source is None:
        raise ValueError("benchmark needs a `type: memory` source in the config")
    cases = generate_cases(spec)

    writes = 0
    write_seconds = 0.0
    search_times: list[float] = []

    fact_ids: dict[str, str] = {}
    for case in cases["facts"]:
        started = time.perf_counter()
        record = tools.memory_write(kb, case["text"], scope="org", sync=False)["record"]
        write_seconds += time.perf_counter() - started
        writes += 1
        fact_ids[case["text"]] = record["record_id"]
    for idx, distractor in enumerate(cases["distractors"]):
        scope = ("session", "user", "org")[idx % 3]
        started = time.perf_counter()
        tools.memory_write(kb, distractor["text"], scope=scope, sync=False)
        write_seconds += time.perf_counter() - started
        writes += 1
    tools.sync_source(kb, source.name, "incremental")

    recalled = sum(
        1
        for case in cases["facts"]
        if any(
            fact_ids[case["text"]] in path
            for path in _hit_paths(tools, kb, case["query"], spec.k, spec.mode, search_times)
        )
    )

    update_ids: dict[str, str] = {}
    for case in cases["updates"]:
        new = tools.memory_write(
            kb,
            case["new_text"],
            scope="org",
            supersedes=fact_ids[case["old_text"]],
            sync=False,
        )["record"]
        update_ids[case["new_text"]] = new["record_id"]
    tools.sync_source(kb, source.name, "incremental")
    run_memory_maintenance(tools.engine)

    updated_ok = 0
    stale_leaks = 0
    for case in cases["updates"]:
        paths = _hit_paths(tools, kb, case["query"], spec.k, spec.mode, search_times)
        if any(update_ids[case["new_text"]] in p for p in paths):
            updated_ok += 1
        if any(fact_ids[case["old_text"]] in p for p in paths):
            stale_leaks += 1

    abstained = sum(
        1
        for case in cases["abstain"]
        if not _hit_paths(tools, kb, case["query"], spec.k, spec.mode, search_times)
    )

    health = _store_health(tools)
    health["write_latency_ms"] = round(1000.0 * write_seconds / max(writes, 1), 3)
    health["write_latency_sync_ms"] = _measure_sync_write_latency(tools, kb, spec)
    health["search_latency_ms"] = round(1000.0 * sum(search_times) / max(len(search_times), 1), 3)
    return MemoryBenchReport(
        recall_at_k=recalled / spec.n_facts,
        update_accuracy=updated_ok / max(spec.n_updates, 1),
        stale_leak_rate=stale_leaks / max(spec.n_updates, 1),
        abstention_accuracy=abstained / max(spec.n_abstain, 1),
        spec=spec,
        details={"recalled": recalled, "updated_ok": updated_ok, "stale_leaks": stale_leaks},
        **health,
    )


def _redundant_writes(service: str, region: str, owner: str) -> list[str]:
    base = f"The {service} service runs in {region} and is owned by {owner}."
    return [
        base,
        base,
        f"Note that the {service} SERVICE runs in {region} and is owned by {owner}.",
        f"The {service} service runs in {region} and is owned by {owner}, per the latest "
        "inventory.",
    ]


@dataclass(frozen=True)
class RedundancyBenchSpec:
    n_facts: int = 15
    seed: int = 4242


@dataclass
class RedundancyBenchReport:
    records_per_fact: float
    reinforcement_ratio: float
    compaction_ratio: float
    spec: RedundancyBenchSpec

    def as_dict(self) -> dict[str, Any]:
        return {
            "records_per_fact": self.records_per_fact,
            "reinforcement_ratio": self.reinforcement_ratio,
            "compaction_ratio": self.compaction_ratio,
            "n_facts": self.spec.n_facts,
            "seed": self.spec.seed,
        }


def run_memory_redundancy_benchmark(
    tools: Any, spec: RedundancyBenchSpec | None = None, *, knowledge_base: str | None = None
) -> RedundancyBenchReport:
    from pheasant.artifacts.maintenance import run_memory_maintenance
    from pheasant.artifacts.store import memory_source

    spec = spec or RedundancyBenchSpec()
    kb = knowledge_base or tools.config.pheasant.name
    source = memory_source(tools.config, tools.state)
    if source is None:
        raise ValueError("benchmark needs a `type: memory` source in the config")

    rng = random.Random(spec.seed)
    seen: set[str] = set()

    def fresh_codename() -> str:
        while True:
            name = _codename(rng)
            if name not in seen:
                seen.add(name)
                return name

    outcomes: list[str] = []
    for _ in range(spec.n_facts):
        service = fresh_codename()
        region, owner = rng.choice(REGIONS), rng.choice(OWNERS)
        for text in _redundant_writes(service, region, owner):
            result = tools.memory_write(kb, text, scope="org", subject=service, sync=True)
            outcomes.append(result["outcome"])
    tools.sync_source(kb, source.name, "incremental")

    total = len(outcomes)
    created = outcomes.count("created")
    reinforced = outcomes.count("reinforced")

    maintenance = run_memory_maintenance(tools.engine) or {}
    compaction = maintenance.get("compaction") or {}
    subsumed = len(compaction.get("subsumed") or ())

    hot_records = tools.engine.state.rows(
        "SELECT 1 FROM memory_records WHERE COALESCE(NULLIF(tier, ''), 'hot') = 'hot'"
    )
    return RedundancyBenchReport(
        records_per_fact=round(len(hot_records) / max(spec.n_facts, 1), 4),
        reinforcement_ratio=round(reinforced / max(total, 1), 4),
        compaction_ratio=round(subsumed / max(created, 1), 4),
        spec=spec,
    )


def _measure_sync_write_latency(tools: Any, kb: str, spec: MemoryBenchSpec) -> float:
    if spec.n_sync_probes <= 0:
        return 0.0
    seconds = 0.0
    for i in range(spec.n_sync_probes):
        started = time.perf_counter()
        tools.memory_write(kb, f"Write-latency probe note number {i}.", scope="session", sync=True)
        seconds += time.perf_counter() - started
    return round(1000.0 * seconds / spec.n_sync_probes, 3)


def _store_health(tools: Any) -> dict[str, float]:
    from pheasant.artifacts.store import memory_source

    try:
        rows = tools.engine.state.rows("SELECT asserted_at, valid_until FROM memory_records")
    except Exception:  # pragma: no cover - store older than 33.5
        return {}
    if not rows:
        return {}

    total = len(rows)
    contradicted = sum(1 for row in rows if row["valid_until"])

    now = datetime.now(tz=UTC)
    ages: list[float] = []
    for row in rows:
        try:
            moment = datetime.fromisoformat(str(row["asserted_at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        ages.append(max(0.0, (now - moment).total_seconds() / 86400.0))
    ages.sort()

    def percentile(fraction: float) -> float:
        if not ages:
            return 0.0
        return round(ages[min(len(ages) - 1, int(len(ages) * fraction))], 4)

    source = memory_source(tools.config, tools.state)
    total_bytes = 0
    if source is not None:
        for path in Path(source.path).rglob("mem-*.md"):
            try:
                total_bytes += path.stat().st_size
            except OSError:
                continue

    return {
        "contradiction_rate": round(contradicted / total, 4),
        "staleness_p50_days": percentile(0.5),
        "staleness_p95_days": percentile(0.95),
        "bytes_per_record": round(total_bytes / total, 1),
    }


def _membench_config(root: Path, *, compaction_enabled: bool = False) -> Path:
    (root / "memory").mkdir()
    config_path = root / "pheasant.yaml"
    config_path.write_text(
        f"""pheasant:
  name: membench
  defaults: standalone
  state_path: {root / "state"}
  exports_path: {root / "exports"}
  workspace_root: {root}
sync:
  watcher:
    enabled: false
  scheduler:
    enabled: false
memory:
  compaction_enabled: {"true" if compaction_enabled else "false"}
sources:
  - name: agent-memory
    type: memory
    path: memory
""",
        encoding="utf-8",
    )
    return config_path


def main() -> None:  # pragma: no cover - manual reproduction entry point
    import tempfile

    from pheasant.config.loader import load_config
    from pheasant.mcp_server.tools import PheasantTools

    with tempfile.TemporaryDirectory(prefix="pheasant-membench-") as tmp:
        root = Path(tmp) / "recall"
        root.mkdir()
        tools = PheasantTools(load_config(_membench_config(root)))
        try:
            report = run_memory_recall_benchmark(tools)
        finally:
            tools.engine.close()
        for key, value in report.as_dict().items():
            print(f"{key}: {value}")

        redundancy_root = Path(tmp) / "redundancy"
        redundancy_root.mkdir()
        redundancy_tools = PheasantTools(
            load_config(_membench_config(redundancy_root, compaction_enabled=True))
        )
        try:
            redundancy_report = run_memory_redundancy_benchmark(redundancy_tools)
        finally:
            redundancy_tools.engine.close()
        print("--- redundancy ---")
        for key, value in redundancy_report.as_dict().items():
            print(f"{key}: {value}")


if __name__ == "__main__":  # pragma: no cover
    main()
