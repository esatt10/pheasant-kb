from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pheasant.capacity import GRAPH_SHARE_OF_RSS, NODES_PER_FILE, RSS_BYTES_PER_NODE

__all__ = [
    "GRAPH_SHARE_OF_RSS",
    "NODES_PER_FILE",
    "RSS_BYTES_PER_NODE",
    "Shard",
    "SourceSize",
    "plan_shards",
    "render_artifacts",
    "render_plan",
]


@dataclass
class SourceSize:
    name: str
    files: int
    bytes_: int = 0

    @property
    def nodes(self) -> int:
        return int(self.files * NODES_PER_FILE)


@dataclass
class Shard:
    index: int
    sources: list[SourceSize] = field(default_factory=list)

    @property
    def files(self) -> int:
        return sum(source.files for source in self.sources)

    @property
    def nodes(self) -> int:
        return sum(source.nodes for source in self.sources)

    @property
    def rss_bytes(self) -> int:
        return int(self.nodes * RSS_BYTES_PER_NODE / GRAPH_SHARE_OF_RSS)

    def as_dict(self) -> dict[str, Any]:
        return {
            "shard": self.index,
            "region_name": f"shard-{self.index}",
            "sources": [source.name for source in self.sources],
            "files": self.files,
            "nodes": self.nodes,
            "projected_rss_bytes": self.rss_bytes,
            "projected_rss_gb": round(self.rss_bytes / 1e9, 2),
            "recommended_memory": _recommend_memory(self.rss_bytes),
        }


def _recommend_memory(rss_bytes: int) -> str:
    gib = rss_bytes * 1.5 / (1024**3)
    for candidate in (0.5, 1, 2, 4, 6, 8, 12, 16, 24, 32, 48, 64):
        if gib <= candidate:
            return f"{candidate:g}Gi"
    return f"{int(gib) + 1}Gi"


def plan_shards(
    sources: list[SourceSize],
    *,
    shards: int | None = None,
    max_nodes_per_shard: int = 1_500_000,
) -> dict[str, Any]:
    usable = [source for source in sources if source.files > 0]
    if not usable:
        return {"shards": [], "warnings": ["no sources with any files to plan"]}

    total_nodes = sum(source.nodes for source in usable)
    if shards is None:
        needed = -(-total_nodes // max(1, max_nodes_per_shard))
        shards = max(1, needed)
    shards = max(1, min(int(shards), len(usable)))

    ordered = sorted(usable, key=lambda source: (-source.files, source.name))
    bins = [Shard(index=position + 1) for position in range(shards)]
    for source in ordered:
        smallest = min(bins, key=lambda shard: (shard.nodes, shard.index))
        smallest.sources.append(source)

    warnings: list[str] = []
    for shard in bins:
        if shard.nodes > max_nodes_per_shard:
            biggest = max(shard.sources, key=lambda source: source.files)
            warnings.append(
                f"shard {shard.index} holds {shard.nodes:,} nodes, over the "
                f"{max_nodes_per_shard:,} budget — '{biggest.name}' alone is "
                f"{biggest.nodes:,}. Give that region more memory, or narrow the "
                f"source with include/exclude or a depth cap."
            )
    empty = [shard.index for shard in bins if not shard.sources]
    if empty:
        warnings.append(
            f"shard(s) {empty} would be empty: there are only {len(usable)} sources "
            "to spread, so fewer shards is the honest answer."
        )

    return {
        "total_files": sum(source.files for source in usable),
        "total_nodes": total_nodes,
        "shard_count": shards,
        "max_nodes_per_shard": max_nodes_per_shard,
        "shards": [shard.as_dict() for shard in bins if shard.sources],
        "warnings": warnings,
    }


def render_plan(plan: dict[str, Any]) -> str:
    lines: list[str] = []
    if not plan.get("shards"):
        return "Nothing to plan: no sources with any files.\n"
    lines.append(
        f"{plan['total_files']:,} files across {len(plan['shards'])} region(s) "
        f"(~{plan['total_nodes']:,} graph nodes)"
    )
    lines.append("")
    for shard in plan["shards"]:
        lines.append(
            f"  {shard['region_name']}: {shard['files']:,} files, "
            f"~{shard['nodes']:,} nodes, ~{shard['projected_rss_gb']:.1f} GB RSS "
            f"-> request {shard['recommended_memory']}"
        )
        for name in shard["sources"]:
            lines.append(f"      - {name}")
    if plan.get("warnings"):
        lines.append("")
        for warning in plan["warnings"]:
            lines.append(f"  ! {warning}")
    lines.append("")
    lines.append(
        "Each region is a separate knowledge base with its own state; a question "
        "is answered by one region, never across them. "
        "See docs/how-to/capacity-planning.md."
    )
    return "\n".join(lines) + "\n"


POSTGRES_IMAGE = "ghcr.io/esatt10/pheasant-postgres:17.11-pgts1.5.1-r1"

BASE_PORT = 8765


def _region_config(config: Any, shard: dict[str, Any], *, kb_id: str) -> dict[str, Any]:
    data = config.model_dump(mode="json") if hasattr(config, "model_dump") else dict(config)
    data = dict(data)
    pheasant = dict(data.get("pheasant") or {})
    pheasant["name"] = kb_id
    pheasant["description"] = (
        f"{pheasant.get('description', 'pheasant region')} — shard {shard['shard']}"
    )
    pheasant["state_path"] = "/state"
    pheasant["workspace_root"] = "/workspace"
    pheasant["exports_path"] = "/exports"
    data["pheasant"] = pheasant
    _one_process(data)
    wanted = set(shard["sources"])
    data["sources"] = [
        source for source in (data.get("sources") or []) if source.get("name") in wanted
    ]
    return data


def _one_process(data: dict[str, Any]) -> None:
    def section(*path: str) -> dict[str, Any]:
        cursor = data
        for key in path:
            cursor = cursor.setdefault(key, {})
        return cursor

    section("server")["role"] = "all"
    storage = section("storage")
    storage["backend"] = "postgres"
    storage["dsn_env"] = "PHEASANT_DATABASE_URL"
    section("sync", "queue")["enabled"] = False
    concurrency = section("sync", "concurrency")
    concurrency["file_executor"] = "thread"
    concurrency["remote_worker_urls"] = []
    concurrency["remote_worker_enabled"] = False
    section("graph")["query_service_url"] = None
    section("ingestion")["landing_service_url"] = None
    section("observability", "interactions", "queue")["enabled"] = False


def _compose_memory(recommended: str) -> str:
    try:
        gib = float(str(recommended).rstrip("Gig").rstrip("i") or 1)
    except ValueError:
        gib = 2.0
    return f"{max(256, int(gib * 1024))}m"


def _region_compose(
    kb_id: str,
    *,
    port: int,
    memory: str,
    image: str,
    source_paths: dict[str, str] | None = None,
) -> str:
    return f"""# {kb_id} — one region of a sharded corpus. Generated by `pheasant shard plan
# --emit`; edit freely, and keep `name:` and the volume names distinct from
# every other region or two projects will share one state directory.
#
#   cp .env.example .env   # then fill in the secrets
#   docker compose --env-file .env up -d
name: {kb_id}

services:
  postgres:
    # PostgreSQL 17 with pg_textsearch preloaded (deploy/postgres). Not
    # published on any host port.
    image: ${{PHEASANT_POSTGRES_IMAGE:-{POSTGRES_IMAGE}}}
    restart: unless-stopped
    environment:
      POSTGRES_USER: pheasant
      POSTGRES_PASSWORD: ${{POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}}
      POSTGRES_DB: pheasant
    volumes:
      - {kb_id}-postgres:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U pheasant"]
      interval: 10s
      timeout: 5s
      retries: 10

  pheasant:
    image: ${{PHEASANT_IMAGE:-{image}}}
    restart: unless-stopped
    init: true
    stop_grace_period: 30s
    # From the projected graph size for this shard's sources; see
    # `pheasant scan` and docs/how-to/capacity-planning.md.
    mem_limit: {_compose_memory(memory)}
    depends_on:
      postgres:
        condition: service_healthy
    environment:
      PHEASANT_CONFIG: /config/pheasant.yaml
      PHEASANT_DATABASE_URL: postgresql://pheasant:${{POSTGRES_PASSWORD}}@postgres:5432/pheasant
      # Generate a value per region and per boundary. See .env.example.
      PHEASANT_API_TOKEN: ${{PHEASANT_API_TOKEN:-}}
      OPENAI_API_KEY: ${{OPENAI_API_KEY:-}}
    ports:
      # Loopback. Widen only behind an authenticating ingress.
      - "${{PHEASANT_BIND:-127.0.0.1}}:${{PHEASANT_PORT:-{port}}}:8765"
    volumes:
      - ./pheasant.yaml:/config/pheasant.yaml:ro
      - {kb_id}-state:/state
      - {kb_id}-workspace:/workspace
      - {kb_id}-exports:/exports
{_source_mount_hints(source_paths)}
    healthcheck:
      test: ["CMD-SHELL", "curl -fsS http://127.0.0.1:8765/health || exit 1"]
      interval: 60s
      timeout: 10s
      retries: 5
      start_period: 30s

volumes:
  {kb_id}-postgres:
  {kb_id}-state:
  {kb_id}-workspace:
  {kb_id}-exports:
"""


def _source_paths(config: Any, shard: dict[str, Any]) -> dict[str, str]:
    wanted = set(shard["sources"])
    paths: dict[str, str] = {}
    for source in getattr(config, "sources", None) or []:
        name = str(getattr(source, "name", "") or "")
        path = getattr(source, "path", None)
        if name in wanted and path:
            paths[name] = str(path)
    return paths


def _source_mount_hints(source_paths: dict[str, str] | None) -> str:
    if not source_paths:
        return ""
    lines = [
        "      # Sources this region indexes from the host. Mount each one read-only if",
        "      # it is not already inside the workspace volume above — the paths below are",
        "      # this machine's, so check them against the deploying host.",
    ]
    for name, path in sorted(source_paths.items()):
        lines.append(f"      #   - {path}:/workspace/{name}:ro")
    return "\n".join(lines)


def _region_env_example(kb_id: str) -> str:
    return f"""# Secrets for the {kb_id} region. Copy to `.env`; never commit the copy.
#
# One `openssl rand -hex 32` per line, and per region. A value shared between
# two regions makes either one's compromise the other's, and a value shared
# between two boundaries inside a region does the same thing one level down —
# which is a mistake this repository has already shipped once and now refuses
# at startup.

# Required once this region binds anything other than loopback, and required
# by every role but `all`. Callers send it as `Authorization: Bearer <value>`.
# PHEASANT_API_TOKEN=

# Required: this region's database password. The compose file refuses to
# start without it.
# POSTGRES_PASSWORD=

# Only if this region grows into the role-split fleet (a copy of
# pheasant-kb's compose.yaml). Two distinct values.
# PHEASANT_GRAPH_SERVICE_TOKEN=
# PHEASANT_INDEX_WORKER_TOKEN=

# Optional: embeddings, captioning, transcription and chat all read this by
# default. A region with none of them enabled needs no key at all.
# OPENAI_API_KEY=
"""


def _emit_readme(plan: dict[str, Any], regions: list[str]) -> str:
    lines = [
        "# A sharded corpus, as files",
        "",
        "Generated by `pheasant shard plan --emit`. Nothing here has been applied.",
        "",
        f"{plan['total_files']:,} files split across {len(regions)} regions "
        f"(~{plan['total_nodes']:,} graph nodes), packed by whole source: related",
        "content stays in one graph, because that is what `resolve_cross_source_edges`",
        "and `get_graph_neighbors` walk. Splitting *between* repositories costs nothing;",
        "splitting one *across* regions severs exactly the edges worth having.",
        "",
        "## What to do with it",
        "",
        "```bash",
    ]
    for region in regions:
        lines.append(f"cd {region} && cp .env.example .env  # fill in, then:")
        lines.append("docker compose --env-file .env up -d")
    lines.extend(
        [
            "```",
            "",
            "## What this does not do",
            "",
            "- **No data moves.** Each region indexes its own sources from scratch.",
            "  There is no state migration, and a tool that pretended otherwise would",
            "  be the dangerous kind of automation.",
            "- **Queries do not span regions.** Each region is its own knowledge base;",
            "  a question asked of one is answered from that region's sources only.",
            "- **No secrets are generated.** The `.env.example` files carry stubs and",
            "  say how many distinct values each region needs.",
            "",
            "## Regions",
            "",
        ]
    )
    for shard in plan["shards"]:
        lines.append(
            f"- **{shard['region_name']}** — {shard['files']:,} files, "
            f"~{shard['nodes']:,} nodes, request {shard['recommended_memory']}: "
            + ", ".join(shard["sources"])
        )
    if plan.get("warnings"):
        lines.extend(["", "## Warnings carried from the plan", ""])
        lines.extend(f"- {warning}" for warning in plan["warnings"])
    return "\n".join(lines) + "\n"


def render_artifacts(
    plan: dict[str, Any],
    config: Any,
    *,
    image: str = "ghcr.io/esatt10/pheasant:latest",
    base_port: int = BASE_PORT,
) -> dict[str, str]:
    from pheasant.config.loader import dump_config_yaml

    base_id = str(getattr(getattr(config, "pheasant", None), "name", "") or "pheasant")
    artifacts: dict[str, str] = {}
    regions: list[str] = []
    for offset, shard in enumerate(plan.get("shards") or []):
        kb_id = f"{base_id}-{shard['region_name']}"
        regions.append(kb_id)
        artifacts[f"{kb_id}/pheasant.yaml"] = dump_config_yaml(
            _region_config(config, shard, kb_id=kb_id)
        )
        artifacts[f"{kb_id}/docker-compose.yml"] = _region_compose(
            kb_id,
            port=base_port + offset,
            memory=str(shard["recommended_memory"]),
            image=image,
            source_paths=_source_paths(config, shard),
        )
        artifacts[f"{kb_id}/.env.example"] = _region_env_example(kb_id)
    if regions:
        artifacts["README.md"] = _emit_readme(plan, regions)
    return artifacts
