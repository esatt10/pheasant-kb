from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

import yaml

from pheasant.config.loader import dump_config_yaml
from pheasant.config.schema import (
    FILESYSTEM_SOURCE_TYPES,
    PLACEHOLDER_SOURCE_PATH,
    PheasantConfig,
    SourceConfig,
    SourceType,
)
from pheasant.graph.query_service import graph_for_config
from pheasant.ingestion.pipeline import utc_now
from pheasant.job_snapshots import FAILED_SYNC_STATUSES, sync_job_status
from pheasant.jobs import JobRegistry
from pheasant.mcp_server.access_tools import AccessTools
from pheasant.mcp_server.answer_tools import AnswerTools
from pheasant.mcp_server.archive_tools import ArchiveTools
from pheasant.mcp_server.assistant_tools import AssistantTools
from pheasant.mcp_server.connection_tools import ConnectionTools
from pheasant.mcp_server.exa_tools import ExaTools
from pheasant.mcp_server.fleet_tools import FleetTools
from pheasant.mcp_server.gap_tools import GapTools
from pheasant.mcp_server.guard_tools import GuardTools
from pheasant.mcp_server.history_tools import HistoryTools
from pheasant.mcp_server.inventory_tools import InventoryTools
from pheasant.mcp_server.job_tools import JobTools
from pheasant.mcp_server.live_source_tools import LiveSourceTools
from pheasant.mcp_server.model_tools import ModelTools
from pheasant.mcp_server.pack_tools import PackTools
from pheasant.mcp_server.readiness_tools import ReadinessTools
from pheasant.mcp_server.source_url_tools import SourceUrlTools
from pheasant.mcp_server.sync_control_tools import SyncControlTools
from pheasant.mcp_server.team_tools import TeamTools
from pheasant.mcp_server.watch_tools import WatchTools
from pheasant.mcp_server.web_research_tools import WebResearchTools
from pheasant.persistence.paths import StatePaths
from pheasant.persistence.state_store import StateStore
from pheasant.registry.source_registry import SourceRegistry
from pheasant.search.criteria import (
    apply_retrieval_criteria,
    source_of,
)
from pheasant.search.hybrid import HybridSearch
from pheasant.search.ranking import resolver_for
from pheasant.search.text_store import SearchStore
from pheasant.security.authorization import background_target, require_permission
from pheasant.security.path_policy import resolve_config_write_target, resolve_under
from pheasant.services import ServiceContext, composed_storage
from pheasant.services import graph as graph_service
from pheasant.services import retrieval as retrieval_service
from pheasant.services.archive import Indexing
from pheasant.services.errors import SourceNotFound
from pheasant.sync.engine import SyncEngine
from pheasant.sync.web_connector import web_source_for_agent
from pheasant.telemetry.job_rows import job_target

logger = logging.getLogger(__name__)

__all__ = ["PheasantTools", "apply_retrieval_criteria", "source_of"]

_source_of = source_of


def _preview_rows(results: list[dict]) -> list[dict]:
    rows = []
    for item in results:
        rows.append(
            {
                "id": item.get("id") or item.get("node_id"),
                "path": item.get("relative_path") or item.get("path"),
                "source_id": _source_of(item) or None,
                "type": item.get("type"),
                "score": item.get("score"),
                "preview": (str(item.get("text") or item.get("summary") or ""))[:200],
            }
        )
    return rows


class PheasantTools(
    ReadinessTools,
    AssistantTools,
    InventoryTools,
    ArchiveTools,
    WatchTools,
    TeamTools,
    SourceUrlTools,
    LiveSourceTools,
    SyncControlTools,
    ConnectionTools,
    AccessTools,
    ModelTools,
    WebResearchTools,
    ExaTools,
    HistoryTools,
    AnswerTools,
    GuardTools,
    FleetTools,
    JobTools,
    PackTools,
    GapTools,
):
    def __init__(self, config: PheasantConfig, *, vector: Any = None):
        self.config = config
        self.paths = StatePaths.from_config(config)
        self.paths.ensure()
        self.state = StateStore.from_config(config)
        self.state.migrate()
        self._remote_graph = bool(str(config.graph.query_service_url or "").strip())
        self.engine = SyncEngine(
            config,
            self.paths,
            self.state,
            load_persisted_graph=not self._remote_graph,
        )
        self.graph = graph_for_config(config, self.engine.serving_graph)
        self.jobs = JobRegistry(
            state=self.state,
            kb_id=config.knowledge_base_id,
            retention_days=config.artifacts.job_retention_days,
        )
        self._job_lock = threading.Lock()
        self.searcher = HybridSearch(
            SearchStore(self.state, ranking=resolver_for(config, self.state)),
            vector=vector if vector is not None else self.engine.vector_searcher(),
            node_index=self.engine.node_index,
            wasm_relationship_search=config.search.wasm_relationship_search,
            steering_enabled=config.memory.steering_enabled,
            default_memory_policy=config.memory.default_policy,
            usage_tracking=config.memory.usage_tracking,
            stage_sample_rate=config.observability.interactions.stage_sample_rate,
        )
        self.services = ServiceContext(
            config=config,
            state=self.state,
            searcher=self.searcher,
            graph=self.graph,
            engine=self.engine,
            indexing=Indexing(
                local=not self._remote_graph,
                start_sync=self._sync_for_archive,
                remove_documents=self._remove_documents,
                remove_source=self._remove_source,
            ),
        )

    def _sync_for_archive(self, source_name: str) -> dict:
        from pheasant.services import kb_scope

        kb_id = kb_scope.owner_of(source_name, self.config.knowledge_base_id)
        job = self.start_sync_source(kb_id, source_name, "incremental")
        task = (job.get("result") or {}).get("task_id")
        status = "queued" if self._remote_graph else "syncing"
        return {"status": status, "job_id": job.get("id"), "queued_tasks": [task] if task else []}

    def _publish_sync(
        self,
        source_name: str,
        mode: str,
        max_depth: int | None = None,
        full_scan: bool = False,
        operation: str | None = None,
    ) -> dict:
        from pheasant.mcp_server.sync_dispatch import publish
        from pheasant.services import visibility

        token = visibility.issue(self.state, source_name)
        published = publish(
            self.config, self.state, source_name, mode, max_depth, full_scan, operation
        )
        return {**published, "visibility": token}

    def _remove_documents(self, source_name: str) -> dict:
        task = self._publish_sync(source_name, "incremental", operation="prune_documents")
        return {"status": "queued", "queued_tasks": [task["task_id"]]}

    def list_knowledge_bases(
        self, overview: bool = False, access: bool = False, composition_v1: bool = False
    ) -> dict:
        from pheasant.services import knowledge_bases

        return knowledge_bases.list_for_mcp(
            self.services, overview_mode=overview, access=access, composition_v1=composition_v1
        )

    def register_source(
        self,
        knowledge_base: str,
        name: str,
        source_type: str,
        path: str = "",
        description: str | None = None,
        enabled: bool = True,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        taxonomy: bool = False,
        actor: str = "mcp",
        transport: str = "mcp",
        client_id: str | None = None,
        sync_now: bool = False,
        wait: bool = False,
        sync_mode: str = "incremental",
        urls: list[str] | None = None,
        connection: str | None = None,
        crawl: bool = False,
    ) -> dict:
        require_permission("sources.manage")
        kb_id = self.services.knowledge_base(knowledge_base)
        from pheasant.extensions import extension_sources
        from pheasant.registry.kb_names import qualify
        from pheasant.services import knowledge_bases

        knowledge_bases.require_writable(self.services, kb_id)
        if contribution := extension_sources().get(source_type):
            raise ValueError(contribution.registration_help)
        name = qualify(kb_id, name, self.config.knowledge_base_id)
        source = self._new_source(name, SourceType(source_type), path, list(urls or []))
        source.description, source.enabled = description, enabled
        source.connector.connection = self._connected(connection)
        if crawl:
            if source_type != "web_collection" or connection:
                raise ValueError("Crawl requires an unauthenticated web collection")
            from pheasant.sync.web_discovery import normalized

            for seed in source.urls:
                normalized(seed)
            source.connector.crawl = True
        if include is not None:
            source.include = include
        if exclude is not None:
            source.exclude = exclude
        if taxonomy:
            source.taxonomy.enabled = True
        SourceRegistry(self.config, self.state).register_source(source)
        self.config.sources = [
            existing for existing in self.config.sources if existing.name != source.name
        ]
        self.config.sources.append(source)
        created_at = utc_now()
        self._audit(
            source.name,
            "register_source",
            actor,
            transport,
            client_id,
            created_at,
            {"source": source.model_dump(mode="json")},
        )
        response = {
            "status": "registered",
            "knowledge_base": kb_id,
            "source": source.model_dump(mode="json"),
            "provenance": {
                "registered_by": actor,
                "registered_at": created_at,
                "transport": transport,
                "client_id": client_id,
                "persistence": "runtime_state",
                "config_update_required": True,
            },
        }
        if sync_now:
            if wait:
                response["sync_result"] = self.sync_source(knowledge_base, source.name, sync_mode)
            else:
                response["job"] = self.start_sync_source(knowledge_base, source.name, sync_mode)
        return response

    def _new_source(self, name: str, kind: SourceType, path: str, urls: list[str]) -> SourceConfig:
        if kind == SourceType.web_collection:
            return web_source_for_agent(
                name=name,
                urls=urls,
                path=path,
                allow_private=self.config.security.allow_agent_private_urls,
            )
        if urls:
            raise ValueError(f"urls apply to web collections, not to a {kind.value} source")
        if kind not in FILESYSTEM_SOURCE_TYPES:
            return SourceConfig(name=name, type=kind, path=Path(path or PLACEHOLDER_SOURCE_PATH))
        if self.config.security.allow_user_selected_source_paths:
            resolved_path = Path(path).expanduser().resolve()
            if not resolved_path.exists():
                raise ValueError(f"Path does not exist: {resolved_path}")
        else:
            resolved_path = resolve_under(
                path,
                [
                    self.config.pheasant.workspace_root,
                    self.config.pheasant.exports_path,
                    *self.config.security.allow_workspace_roots,
                ],
            )
        return SourceConfig(name=name, type=kind, path=resolved_path)

    def start_sync_source(
        self,
        knowledge_base: str,
        source_name: str,
        mode: str = "incremental",
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        require_permission("sources.manage")
        self._require_knowledge_base(knowledge_base)
        self._require_source(source_name)
        from pheasant.services import visibility

        with self._job_lock:
            active = self.jobs.active_for(source_name)
            if active is not None:
                return active.as_dict()
            job = self.jobs.create("sync", f"Indexing {source_name}", [source_name])

        if self._remote_graph:
            from pheasant.telemetry.interactions import annotate_current

            annotate_current("job_id", job.id)
            result = self._publish_sync(source_name, mode, max_depth, full_scan)
            self.jobs.finish(job.id, "succeeded", result=result)
            return {
                **(self.jobs.get(job.id) or job.as_dict()),
                "request_id": result.get("request_id"),
                "visibility": result.get("visibility"),
            }
        token = visibility.issue(self.state, source_name)

        def run() -> None:
            def progress(phase: str, current: int, total: int | None, detail: str) -> None:
                self.jobs.progress(
                    job.id,
                    phase=phase,
                    current=current,
                    total=total,
                    detail=detail,
                )

            try:
                result = self.engine.sync_source(
                    source_name,
                    mode,  # type: ignore[arg-type]
                    max_depth=max_depth,
                    full_scan=full_scan,
                    on_progress=progress,
                ).__dict__
            except Exception as exc:
                self.jobs.finish(job.id, "failed", error=str(exc))
                return
            failed = result.get("status") in FAILED_SYNC_STATUSES
            self.jobs.finish(
                job.id,
                sync_job_status([str(result.get("status") or "")]),
                error=(result.get("details") or {}).get("error") if failed else None,
                result=result,
            )

        target = job_target(
            run,
            "start_sync_source:job",
            jobs=self.jobs,
            job_id=job.id,
            attributes={"action": {"source_name": source_name, "mode": mode}},
        )
        threading.Thread(
            target=background_target(target),
            name=f"pheasant-mcp-sync-{source_name}",
            daemon=True,
        ).start()
        return {**job.as_dict(), "request_id": job.id, "visibility": token}

    def get_job(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(f"Unknown job: {job_id}")
        return job

    def list_jobs(self, active_only: bool = False, limit: int = 50) -> dict:
        return {"jobs": self.jobs.list(active_only=active_only, limit=limit)}

    def list_sources(
        self,
        knowledge_base: str,
        enabled: bool | None = None,
        status: str | None = None,
        source_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        from pheasant.services import fluid_cut, fluid_cut_views

        cut = fluid_cut.cut_for(self.services, knowledge_base)
        if cut is not None:
            listed = fluid_cut_views.sources(
                self.services, cut, enabled=enabled, status=status, source_type=source_type
            )
            return {
                "sources": listed[offset : offset + limit],
                "pagination": {"limit": limit, "offset": offset},
            }
        kb_id = self.services.knowledge_base(knowledge_base)
        return {
            "sources": SourceRegistry(self.config, self.state).list_sources(
                enabled=enabled,
                status=status,
                source_type=source_type,
                limit=limit,
                offset=offset,
                knowledge_base=kb_id,
            ),
            "pagination": {"limit": limit, "offset": offset},
        }

    def disable_source(
        self,
        knowledge_base: str,
        source_name: str,
        actor: str = "mcp",
        transport: str = "mcp",
        client_id: str | None = None,
    ) -> dict:
        require_permission("sources.manage")
        self._require_knowledge_base(knowledge_base)
        self._require_source(source_name)
        self.state.set_source_enabled(source_name, False, "disabled")
        for source in self.config.sources:
            if source.name == source_name:
                source.enabled = False
        self._audit(source_name, "disable_source", actor, transport, client_id, utc_now())
        return {"status": "disabled", "source_name": source_name}

    def remove_source(
        self,
        knowledge_base: str,
        source_name: str,
        actor: str = "mcp",
        transport: str = "mcp",
        client_id: str | None = None,
    ) -> dict:
        require_permission("sources.manage")
        self._require_knowledge_base(knowledge_base)
        self._require_source(source_name)
        if self._remote_graph:
            raise RuntimeError(
                "source removal changes the graph and must run on the indexer/control plane"
            )
        self.engine.remove_source(source_name)
        self._audit(source_name, "remove_source", actor, transport, client_id, utc_now())
        return {"status": "removed", "source_name": source_name}

    def promote_runtime_source_to_config(
        self,
        knowledge_base: str,
        source_name: str,
        config_path: str | None = None,
        write: bool = False,
        actor: str = "mcp",
        transport: str = "mcp",
        client_id: str | None = None,
    ) -> dict:
        require_permission("security.manage")
        self._require_knowledge_base(knowledge_base)
        source = self._source_config(source_name)
        source_payload = source.model_dump(mode="json")
        yaml_patch = dump_config_yaml({"sources": [source_payload]})
        wrote = False
        if write:
            if not config_path:
                raise ValueError("config_path is required when write=True")
            path = resolve_config_write_target(
                config_path,
                server_config_path=os.environ.get("PHEASANT_CONFIG", "/config/pheasant.yaml"),
                allowed_roots=[
                    self.config.pheasant.workspace_root,
                    *self.config.security.allow_workspace_roots,
                ],
            )
            data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not isinstance(data, dict):
                raise ValueError(
                    f"Refusing to overwrite {path}: it is not a pheasant config mapping"
                )
            existing = [
                item for item in data.get("sources", []) or [] if item.get("name") != source.name
            ]
            data["sources"] = [*existing, source_payload]
            path.write_text(dump_config_yaml(data), encoding="utf-8")
            wrote = True
        self._audit(
            source_name,
            "promote_runtime_source_to_config",
            actor,
            transport,
            client_id,
            utc_now(),
            {"write": wrote, "config_path": config_path},
        )
        return {
            "status": "promoted" if wrote else "patch_generated",
            "source_name": source_name,
            "yaml_patch": yaml_patch,
            "wrote_config": wrote,
            "config_path": config_path,
        }

    def scan_source(
        self,
        knowledge_base: str,
        source_name: str,
        max_depth: int | None = None,
    ) -> dict:
        require_permission("sources.manage")
        self._require_knowledge_base(knowledge_base)
        return self.engine.scan_source(source_name, max_depth=max_depth)

    def sync_source(
        self,
        knowledge_base: str,
        source_name: str,
        mode: str = "incremental",
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        require_permission("sources.manage")
        self._require_knowledge_base(knowledge_base)
        if self._remote_graph:
            result = self._publish_sync(source_name, mode, max_depth, full_scan)
            self._audit(source_name, "sync_source", "mcp", "mcp", None, utc_now(), result)
            return result
        from pheasant.services import visibility

        token = visibility.issue(self.state, source_name)
        result = self.engine.sync_source(
            source_name,
            mode,  # type: ignore[arg-type]
            max_depth=max_depth,
            full_scan=full_scan,
        ).__dict__
        self._audit(source_name, "sync_source", "mcp", "mcp", None, utc_now(), result)
        return {**result, "visibility": token}

    def sync_all(
        self,
        knowledge_base: str,
        mode: str = "incremental",
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        require_permission("sources.manage")
        self._require_knowledge_base(knowledge_base)
        if (own := composed_storage.own_sources(self.services)) is not None:
            synced = [self.sync_source(knowledge_base, n, mode, max_depth, full_scan) for n in own]
            return {"results": synced}
        if self._remote_graph:
            results = [
                self._publish_sync(source.name, mode, max_depth, full_scan)
                for source in self.engine.enabled_sources()
            ]
        else:
            results = [
                r.__dict__
                for r in self.engine.sync_all(
                    mode,  # type: ignore[arg-type]
                    max_depth=max_depth,
                    full_scan=full_scan,
                )
            ]
        for result in results:
            self._audit(result["source_id"], "sync_source", "mcp", "mcp", None, utc_now(), result)
        return {"results": results}

    def memory_write(
        self,
        knowledge_base: str,
        text: str,
        scope: str = "user",
        subject: str | None = None,
        supersedes: str | None = None,
        tags: list[str] | None = None,
        sync: bool = True,
        kind: str = "fact",
        principal: str | None = None,
        valid_until: str | None = None,
    ) -> dict:
        require_permission("artifacts.manage")
        from pheasant.services.artifact_records import WriteRequest, write

        self._require_knowledge_base(knowledge_base)
        return write(
            self.services,
            WriteRequest(
                text=text,
                scope=scope,
                subject=subject,
                supersedes=supersedes,
                tags=tags or (),
                sync=sync,
                kind=kind,
                principal=principal,
                valid_until=valid_until,
                channel="mcp",
            ),
        )

    def memory_list(
        self, knowledge_base: str, scope: str | None = None, current_only: bool = True
    ) -> dict:
        from pheasant.services import artifact_records, kb_scope

        self._require_knowledge_base(knowledge_base)
        with kb_scope.bound(knowledge_base):
            held = artifact_records.list_records(
                self.services, scope=scope, current_only=current_only
            )
        if held["source"] is None:
            return {"enabled": False, "records": []}
        try:
            compaction = {str(row["record_id"]): row for row in self.state.memory_compaction_rows()}
        except Exception:
            compaction = {}
        out = []
        for payload in held["records"]:
            row = compaction.get(payload["record_id"])
            payload["tier"] = str(row["tier"]) if row and row.get("tier") else "hot"
            payload["subsumed_by"] = row.get("subsumed_by") if row else None
            out.append(payload)
        return {
            "enabled": True,
            "source": held["source"],
            "records": out,
        }

    def list_memory_candidates(
        self,
        knowledge_base: str,
        status: str = "pending",
        rule_id: str | None = None,
        principal: str | None = None,
        max_results: int = 50,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        return {
            "candidates": self.engine.state.list_memory_candidates(
                status=status or None,
                rule_id=rule_id,
                principal=principal,
                limit=max(1, min(int(max_results), 200)),
            ),
            "counts": self.engine.state.memory_candidate_counts(),
        }

    def promote_memory_candidate(
        self, knowledge_base: str, candidate_id: str, principal: str | None = None
    ) -> dict:
        require_permission("artifacts.manage")

        from pheasant.artifacts.formation import admit

        self._require_knowledge_base(knowledge_base)
        return admit(self.engine, candidate_id, admitted_by=principal or "mcp")

    def reject_memory_candidate(
        self, knowledge_base: str, candidate_id: str, principal: str | None = None
    ) -> dict:
        require_permission("artifacts.manage")

        from pheasant.artifacts.formation import reject

        self._require_knowledge_base(knowledge_base)
        return reject(self.engine, candidate_id, rejected_by=principal or "mcp")

    def memory_consolidate(self, knowledge_base: str) -> dict:
        require_permission("artifacts.manage")
        from pheasant.artifacts.maintenance import run_memory_maintenance

        self._require_knowledge_base(knowledge_base)
        result = run_memory_maintenance(self.engine)
        if result is None:
            return {
                "skipped": (
                    "memory consolidation is disabled or no `type: memory` source is configured"
                )
            }
        self._audit(
            result["source"], "memory_consolidate", "mcp", "mcp", None, utc_now(), result["report"]
        )
        return result

    def memory_synthesize(self, knowledge_base: str) -> dict:
        require_permission("artifacts.manage")
        from pheasant.artifacts.store import MemoryStore, memory_source
        from pheasant.artifacts.synthesis import run_synthesis

        self._require_knowledge_base(knowledge_base)
        source = memory_source(self.config, self.state)
        if source is None:
            return {"skipped": "no `type: memory` source is configured"}
        records = MemoryStore(source.path).list_records()
        result = run_synthesis(self.engine, records, self.config.memory.synthesis, source)
        self._audit(source.name, "memory_synthesize", "mcp", "mcp", None, utc_now(), result)
        return result

    def search_context(
        self,
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        include_chunks: bool = True,
        include_graph_neighbors: bool = True,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        section: str | None = None,
        source_name: str | None = None,
        exclude_sources: list[str] | None = None,
        node_types: list[str] | None = None,
        min_score: float | None = None,
        artifact_policy: Any = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
        snapshot_id: str | None = None,
        visible_after: str | None = None,
        as_of: str | None = None,
        expand: Any = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
        source_names: list[str] | None = None,
        artifacts: Any = None,
        live: str | None = None,
        web: Any = None,
        knowledge_bases: list[str] | None = None,
        composition_v1: bool = False,
        include_trail: bool = False,
        complete: bool = False,
        filters: dict[str, Any] | None = None,
    ) -> dict:
        if not knowledge_bases and not composition_v1:
            self._require_knowledge_base(knowledge_base)
        return retrieval_service.search(
            self.services,
            retrieval_service.SearchRequest(
                query=query,
                knowledge_base=knowledge_base,
                mode=mode,
                max_results=max_results,
                source_name=source_name,
                section=section,
                path_prefix=path_prefix,
                exclude_documents=exclude_documents,
                principal=principal,
                principal_groups=principal_groups,
                memory=artifact_policy,
                exclude_sources=exclude_sources,
                node_types=node_types,
                min_score=min_score,
                source_types=source_types,
                exclude_source_types=exclude_source_types,
                source_names=source_names,
                artifacts=artifacts,
                live=live,
                web=web,
                snapshot_id=snapshot_id,
                visible_after=visible_after,
                as_of=as_of,
                expand=expand,
                knowledge_bases=knowledge_bases,
                composition_v1=composition_v1,
                include_trail=include_trail,
                complete=complete,
                filters=filters,
            ),
        )

    def search_context_batch(
        self,
        knowledge_base: str,
        queries: list[str],
        mode: str = "hybrid",
        max_results: int = 10,
        per_query: bool = True,
        **criteria: Any,
    ) -> dict:
        if not criteria.get("knowledge_bases") and not criteria.get("composition_v1"):
            self._require_knowledge_base(knowledge_base)
        return retrieval_service.search_batch(
            self.services,
            retrieval_service.BatchSearchRequest(
                queries=tuple(queries) if isinstance(queries, list) else queries,
                criteria=retrieval_service.SearchRequest(
                    query="",
                    knowledge_base=knowledge_base,
                    mode=mode,
                    max_results=max_results,
                    **criteria,
                ),
                per_query=per_query,
            ),
        )

    def record_evidence(
        self,
        knowledge_base: str,
        query: str,
        target_id: str,
        event_type: str,
        target_type: str = "artifact",
        principal: str | None = None,
        session_id: str | None = None,
        position: int | None = None,
        outcome_reference: str | None = None,
    ) -> dict:
        require_permission("evaluation.manage")

        self._require_knowledge_base(knowledge_base)
        import pheasant.evaluation as evaluation

        return evaluation.record_evidence(
            self.state,
            self.config,
            query=query,
            target_id=target_id,
            target_type=target_type,
            event_type=event_type,
            principal=principal,
            session_id=session_id,
            position=position,
            outcome_reference=outcome_reference,
            reason_code="mcp",
        )

    def get_evaluation_report(self, knowledge_base: str, run_id: str | None = None) -> dict:
        kb_id = self.services.knowledge_base(knowledge_base)
        import pheasant.evaluation as evaluation
        from pheasant.evaluation import store as evaluation_store

        report = (
            evaluation_store.load_report(self.state, run_id)
            if run_id
            else evaluation.latest_report(self.state, kb_id)
        )
        if report is None:
            raise ValueError(
                f"No evaluation report for {run_id}"
                if run_id
                else "No evaluation run has completed for this knowledge base yet"
            )
        return {
            "run_identity": report.get("run_identity", {}),
            "health_vector": report.get("health_vector", {}),
            "gates": report.get("gates", []),
            "generalization": report.get("generalization", {}),
            "candidate_decisions": report.get("candidate_decisions", []),
            "limitations": report.get("limitations", {}),
            "agent": (report.get("explanations") or {}).get("agent", {}),
        }

    def start_evaluation(
        self,
        knowledge_base: str,
        mode: str = "current_state",
        as_of: str | None = None,
        force: bool = False,
    ) -> dict:
        require_permission("evaluation.manage")

        kb_id = self.services.knowledge_base(knowledge_base)
        import threading

        import pheasant.evaluation as evaluation
        from pheasant.services import retrieval_quality

        if not self.config.evaluation.enabled and not force:
            raise ValueError(
                "Evaluation is disabled for this knowledge base. Enable "
                "`evaluation.enabled` in pheasant.yaml, or pass force=true for a "
                "one-off run."
            )
        in_flight = evaluation.progress(self.state, kb_id)
        if in_flight.get("status") == "running":
            return {"status": "already-running", **in_flight}

        retrieval_quality.start(self.services, kb_id, mode=mode, as_of=as_of, force=bool(force))
        job = self.jobs.create("evaluation", f"evaluation ({mode})", targets=["evaluation"])

        def _run() -> None:
            try:
                outcome = evaluation.run(
                    self.engine,
                    mode=mode,
                    effective_as_of=as_of,
                    force=bool(force),
                    knowledge_base=kb_id,
                    on_progress=lambda phase, detail: self.jobs.progress(
                        job.id, phase=phase, detail=detail or phase, source="evaluation"
                    ),
                )
                self.jobs.finish(
                    job.id,
                    status="succeeded" if outcome.status != "invalid" else "failed",
                    result={"run_id": outcome.run_id, "status": outcome.status},
                )
            except Exception as exc:  # noqa: BLE001 - a job records its own failure
                self.jobs.finish(job.id, status="failed", error=str(exc))

        target = job_target(_run, "start_evaluation:job", jobs=self.jobs, job_id=job.id)
        threading.Thread(
            target=background_target(target), name="pheasant-mcp-evaluation", daemon=True
        ).start()
        return {"status": "started", "job_id": job.id, "mode": mode, "knowledge_base": kb_id}

    def get_evaluation_status(self, knowledge_base: str, run_id: str | None = None) -> dict:
        from pheasant.services import retrieval_quality

        return retrieval_quality.status(self.services, knowledge_base, run_id)

    def start_retrieval_tuning(
        self,
        knowledge_base: str,
        diagnose_only: bool = False,
        apply: bool = False,
        force: bool = False,
    ) -> dict:
        require_permission("tuning.manage")

        self._require_knowledge_base(knowledge_base)
        import threading

        import pheasant.tuning as tuning

        if not self.config.tuning.enabled and not force:
            raise ValueError(
                "Retrieval tuning is disabled for this knowledge base. Enable "
                "`tuning.enabled` in pheasant.yaml, or pass force=true for a "
                "one-off batch."
            )
        in_flight = tuning.progress(self.state, self.config.knowledge_base_id)
        if in_flight.get("status") == "running":
            return {"status": "already-running", **in_flight}

        label = "tuning (diagnose)" if diagnose_only else "tuning"
        job = self.jobs.create("tuning", label, targets=["tuning"])

        def _run() -> None:
            try:
                kwargs: dict[str, Any] = {"force": True}
                if diagnose_only:
                    from pheasant.tuning.strategy import Budget

                    kwargs["budget"] = Budget(
                        refusion_trials=0, requery_trials=0, max_searches=10_000
                    )
                if apply:
                    self.config.tuning.auto.apply = True
                try:
                    outcome = tuning.run(
                        self.engine,
                        on_progress=lambda phase, detail: self.jobs.progress(
                            job.id, phase=phase, detail=detail or phase, source="tuning"
                        ),
                        **kwargs,
                    )
                finally:
                    if apply:
                        self.config.tuning.auto.apply = False
                self.jobs.finish(
                    job.id,
                    status="succeeded" if outcome.status != "failed" else "failed",
                    result={
                        "experiment_id": outcome.experiment_id,
                        "status": outcome.status,
                        "outcome": outcome.decision.outcome if outcome.decision else "",
                        "bundle_id": outcome.bundle_id,
                        "applied": outcome.applied,
                        "skipped_reason": outcome.skipped_reason,
                    },
                )
            except Exception as exc:  # noqa: BLE001 - a job records its own failure
                self.jobs.finish(job.id, status="failed", error=str(exc))

        target = job_target(_run, "start_retrieval_tuning:job", jobs=self.jobs, job_id=job.id)
        threading.Thread(
            target=background_target(target), name="pheasant-mcp-tuning", daemon=True
        ).start()
        return {"job_id": job.id, "status": "running", "diagnose_only": bool(diagnose_only)}

    def get_retrieval_tuning_status(
        self, knowledge_base: str, experiment_id: str | None = None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        import pheasant.tuning as tuning

        payload = tuning.progress(self.state, self.config.knowledge_base_id, experiment_id)
        payload["enabled"] = bool(self.config.tuning.enabled)
        return payload

    def get_retrieval_diagnosis(
        self, knowledge_base: str, experiment_id: str | None = None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import store as tuning_store
        from pheasant.tuning.stages import ACTIONABLE_STAGES

        row = (
            tuning_store.experiment_status(self.state, experiment_id)
            if experiment_id
            else tuning_store.latest_experiment(self.state, self.config.knowledge_base_id)
        )
        diagnosis = (row or {}).get("diagnosis")
        if not diagnosis:
            raise ValueError(
                f"No retrieval diagnosis for {experiment_id}"
                if experiment_id
                else "No tuning batch has completed for this knowledge base yet. "
                "Run `start_retrieval_tuning` with diagnose_only=true."
            )
        histogram = diagnosis.get("histogram") or {}
        return {
            "experiment_id": (row or {}).get("experiment_id", ""),
            "summary": diagnosis.get("summary", ""),
            "histogram": histogram,
            "stages": [
                {
                    "stage": entry["stage"],
                    "count": entry["count"],
                    "reachable_by_tuning": entry["stage"] in ACTIONABLE_STAGES,
                }
                for entry in histogram.get("ranked") or []
            ],
        }

    def get_retrieval_parameters(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        import pheasant.tuning as tuning
        from pheasant.tuning import glossary
        from pheasant.tuning import objective as objective_module
        from pheasant.tuning.bundle import as_config_fragment
        from pheasant.tuning.space import ParameterSpace

        active = tuning.active_parameters(self.state, self.config.knowledge_base_id, self.config)
        space = ParameterSpace(pinned=frozenset(self.config.tuning.pinned_parameters or ()))
        return {
            "active": active,
            "space": space.as_dict(),
            "config_fragment": as_config_fragment(active),
            "objective": objective_module.resolve(self.config.tuning.objective).as_dict(),
            "explanations": {entry["term"]: entry for entry in glossary.catalog()["parameters"]},
        }

    def list_tuning_bundles(self, knowledge_base: str, limit: int = 20) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import store as tuning_store

        return {
            "bundles": tuning_store.list_bundles(
                self.state, self.config.knowledge_base_id, limit=max(1, min(int(limit), 200))
            )
        }

    def apply_tuning_bundle(
        self, knowledge_base: str, bundle_id: str, applied_by: str = "mcp"
    ) -> dict:
        require_permission("tuning.manage")

        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import store as tuning_store

        payload = tuning_store.apply_bundle(
            self.state, self.config.knowledge_base_id, bundle_id, applied_by=applied_by or "mcp"
        )
        self._invalidate_ranking()
        return {"applied": True, "bundle": payload}

    def rollback_tuning_bundle(self, knowledge_base: str, to: str = "base") -> dict:
        require_permission("tuning.manage")

        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import store as tuning_store

        target = to or "base"
        if target != "base" and not tuning_store.load_bundle_row(
            self.state, self.config.knowledge_base_id, target
        ):
            raise ValueError(f"Unknown bundle: {target}")
        reverted = tuning_store.revert_bundle(
            self.state, self.config.knowledge_base_id, applied_by="mcp", to=target
        )
        self._invalidate_ranking()
        return {"reverted": reverted is not None, "bundle": reverted, "to": target}

    def get_retrieval_health(self, knowledge_base: str, since: str | None = None) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning.health import stage_health

        payload = stage_health(self.state, self.config.knowledge_base_id, since=since)
        payload["sample_rate"] = self.config.observability.interactions.stage_sample_rate
        return payload

    def cancel_retrieval_tuning(
        self, knowledge_base: str, experiment_id: str | None = None
    ) -> dict:
        require_permission("tuning.manage")

        self._require_knowledge_base(knowledge_base)
        import pheasant.tuning as tuning
        from pheasant.tuning import store as tuning_store

        target = experiment_id or (
            tuning.progress(self.state, self.config.knowledge_base_id) or {}
        ).get("experiment_id")
        if not target:
            raise ValueError("No tuning batch is running for this knowledge base.")
        if not tuning_store.request_cancel(
            self.state, self.config.knowledge_base_id, target, requested_by="mcp"
        ):
            raise ValueError(f"{target} is not running, so there is nothing to cancel.")
        return {"cancelled": True, "experiment_id": target}

    def pin_retrieval_parameters(self, knowledge_base: str, pinned: list[str]) -> dict:
        require_permission("tuning.manage")

        self._require_knowledge_base(knowledge_base)
        from pheasant.search.ranking import PARAMETER_STAGES

        unknown = sorted(set(pinned or []) - set(PARAMETER_STAGES))
        if unknown:
            raise ValueError(
                f"Not ranking parameters: {', '.join(unknown)}. "
                f"Known: {', '.join(sorted(PARAMETER_STAGES))}"
            )
        self.config.tuning.pinned_parameters = sorted(set(pinned or []))
        return {"pinned": self.config.tuning.pinned_parameters}

    def list_tuning_trials(
        self, knowledge_base: str, experiment_id: str | None = None, limit: int = 50
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import store as tuning_store

        target = experiment_id or (
            tuning_store.latest_experiment(self.state, self.config.knowledge_base_id) or {}
        ).get("experiment_id")
        if not target:
            raise ValueError("No tuning batch has run for this knowledge base yet.")
        trials = tuning_store.load_trials(self.state, target)
        rows = sorted(
            (t for t in trials.values() if not t["failed"]),
            key=lambda t: -(t["metrics"].get(tuning_store.PRIMARY_METRIC) or 0.0),
        )
        return {
            "experiment_id": target,
            "primary_metric": tuning_store.PRIMARY_METRIC,
            "trials": rows[: max(1, min(int(limit), 500))],
        }

    def explain_retrieval_measures(self, knowledge_base: str, term: str | None = None) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import glossary

        if term:
            entry = glossary.lookup(term)
            if entry is None:
                raise ValueError(
                    f"No explanation for {term!r}. Call this without a term for the full catalog."
                )
            return entry
        return glossary.catalog()

    def get_tuning_objective(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import objective as objective_module

        return {
            "active": objective_module.resolve(self.config.tuning.objective).as_dict(),
            "available": objective_module.catalog(),
            "configured_by": "tuning.objective.metric, or tuning.objective.weights",
        }

    def get_retrieval_lineage(self, knowledge_base: str, limit: int = 50) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.tuning import store as tuning_store

        return {
            "lineage": tuning_store.lineage(
                self.state, self.config.knowledge_base_id, limit=max(1, min(int(limit), 200))
            ),
            "base_explanation": (
                "Below the oldest entry is the configured base — "
                "`search.ranking` in the mounted pheasant.yaml. Rolling back "
                "returns there, or to any earlier entry."
            ),
        }

    def _invalidate_ranking(self) -> None:
        resolver = getattr(getattr(self.searcher, "store", None), "ranking", None)
        invalidate = getattr(resolver, "invalidate", None)
        if callable(invalidate):
            invalidate()

    def get_evaluation_taxonomy(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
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
                "unknown_is_negative": bool(self.config.evaluation.proof.unknown_is_negative),
                "non_selection_is_negative": bool(
                    self.config.evaluation.proof.non_selection_is_negative
                ),
            },
            "note": (
                "Exposure is not success and non-selection is not a negative. "
                "Both stay unknown unless this deployment has deliberately "
                "re-polarized them."
            ),
        }

    def describe_retrieval(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services.assistant import RETRIEVAL_FIELD_HELP

        settings = self.config.assistant.retrieval
        has_vectors = self.engine.vectors is not None
        modes = ["text", "graph", "hybrid"] + (["vector"] if has_vectors else [])
        rows = self.state.rows("SELECT DISTINCT source_id FROM artifacts ORDER BY source_id")
        from pheasant.search.criteria import source_type_map

        types = source_type_map(self.state)
        indexed = [str(row["source_id"]) for row in rows]
        source_types = sorted({types[name] for name in indexed if name in types})
        learning = self._describe_memory()
        return {
            "knowledge_base": knowledge_base or self.config.knowledge_base_id,
            "default_mode": self.config.search.default_mode,
            "max_results_default": self.config.search.max_results_default,
            "available_modes": modes,
            "vector_index": {
                "enabled": self.config.search.embeddings.enabled,
                "built": has_vectors,
                "provider": self.config.search.embeddings.provider,
            },
            "sources": indexed,
            "source_types": source_types,
            "memory": learning,
            "artifacts": {
                "learning": learning,
                "job_retention_days": self.config.artifacts.job_retention_days,
                "taxonomy_enabled": self.config.artifacts.taxonomy_enabled,
            },
            "deprecated": {"memory": "artifacts.learning", "memory policy": "artifact_policy"},
            "retrieval": settings.model_dump(mode="json"),
            "workflow": self.config.assistant.workflow,
            "workflow_options": dict(self.config.assistant.workflow_options or {}),
            "tunable_per_call": {
                "search_context": [
                    "mode",
                    "max_results",
                    "source_name",
                    "exclude_sources",
                    "source_types",
                    "exclude_source_types",
                    "node_types",
                    "min_score",
                    "memory",
                    "artifact_policy",
                    "artifacts",
                ],
                "ask_knowledge_base": ["workflow", "mode", "max_results", "options"],
            },
            "field_help": RETRIEVAL_FIELD_HELP,
        }

    def _describe_steering(self) -> dict:
        if not self.config.memory.steering_enabled:
            return {"enabled": False}
        from pheasant.artifacts.policy import MemoryPolicy, utc_now_iso
        from pheasant.artifacts.steering import for_caller, load_steering, load_steering_records
        from pheasant.security.identity import effective_principal

        rules = load_steering(
            for_caller(load_steering_records(self.state), effective_principal(None)),
            MemoryPolicy(),
            now=utc_now_iso(),
            enabled=True,
        )
        return {"enabled": True, **rules.describe()}

    def _memory_graph_coverage(self) -> dict:
        from pheasant.services.artifact_graph import coverage

        try:
            rows = self.state.rows("SELECT artifact_id FROM memory_records")
        except Exception:  # pragma: no cover - state store older than 33.5
            return {}
        artifacts = {str(row["artifact_id"]) for row in rows}
        if not artifacts:
            return {"records": 0, "bridged": 0, "unbridged": 0, "by_signal": {}}

        return coverage(self.graph, sorted(artifacts))

    def _describe_memory(self) -> dict:
        from pheasant.artifacts.policy import VALID_MODES
        from pheasant.artifacts.store import memory_source

        source = memory_source(self.config, self.state)
        if source is None:
            return {"enabled": False}
        try:
            rows = self.state.rows(
                "SELECT scope, COUNT(*) AS n, "
                "SUM(CASE WHEN valid_until IS NULL THEN 1 ELSE 0 END) AS current "
                "FROM memory_records GROUP BY scope ORDER BY scope"
            )
        except Exception:  # pragma: no cover - state store older than 33.5
            rows = []
        return {
            "enabled": True,
            "source_name": source.name,
            "graph": self._memory_graph_coverage(),
            "scopes": {
                str(row["scope"]): {
                    "records": int(row["n"] or 0),
                    "current": int(row["current"] or 0),
                }
                for row in rows
            },
            "modes": list(VALID_MODES),
            "default_mode": self.config.memory.default_policy,
            "steering": self._describe_steering(),
            "accepts": ["mode", "scopes", "subject", "current_only", "as_of", "max_results"],
            "note": (
                "Corrected records are excluded by default; pass "
                "{'current_only': false} or an 'as_of' instant to see them."
            ),
        }

    def preview_retrieval(
        self,
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        source_name: str | None = None,
        exclude_sources: list[str] | None = None,
        node_types: list[str] | None = None,
        min_score: float | None = None,
        artifact_policy: Any = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        kb = knowledge_base or self.config.knowledge_base_id

        baseline = self.searcher.search_context(
            kb,
            query,
            self.config.search.default_mode,
            self.config.search.max_results_default,
            graph=self.graph,
            security=self.config.security,
            complete=True,
        )
        candidate = self.search_context(
            kb,
            query,
            mode,
            max_results,
            source_name=source_name,
            exclude_sources=exclude_sources,
            node_types=node_types,
            min_score=min_score,
            artifact_policy=artifact_policy,
            source_types=source_types,
            exclude_source_types=exclude_source_types,
            complete=True,
        )

        def keys(payload: dict) -> list[str]:
            out = []
            for item in payload.get("results") or []:
                out.append(str(item.get("id") or item.get("node_id") or item.get("path") or ""))
            return [key for key in out if key]

        baseline_keys = keys(baseline)
        candidate_keys = keys(candidate)
        baseline_set, candidate_set = set(baseline_keys), set(candidate_keys)
        return {
            "query": query,
            "criteria": {
                "mode": mode,
                "max_results": max_results,
                "source_name": source_name,
                "exclude_sources": exclude_sources,
                "node_types": node_types,
                "min_score": min_score,
                "artifact_policy": artifact_policy,
            },
            "configured": {
                "mode": self.config.search.default_mode,
                "max_results": self.config.search.max_results_default,
            },
            "results": _preview_rows(candidate.get("results") or []),
            "baseline_results": _preview_rows(baseline.get("results") or []),
            "delta": {
                "added": [key for key in candidate_keys if key not in baseline_set],
                "dropped": [key for key in baseline_keys if key not in candidate_set],
                "kept": [key for key in candidate_keys if key in baseline_set],
                "result_count": len(candidate_keys),
                "baseline_count": len(baseline_keys),
            },
            "persisted": False,
            "how_to_apply": (
                "PUT /assistant/retrieval, or set search.default_mode / "
                "assistant.retrieval in pheasant.yaml (`pheasant setup --advanced`)."
            ),
        }

    def get_relevant_files(
        self,
        knowledge_base: str,
        task: str,
        source_name: str | None = None,
        max_files: int = 8,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        section: str | None = None,
        artifact_policy: Any = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        return retrieval_service.relevant_files(
            self.services,
            retrieval_service.FilesRequest(
                task=task,
                knowledge_base=knowledge_base,
                max_files=max_files,
                source_name=source_name,
                section=section,
                principal=principal,
                principal_groups=principal_groups,
                memory=artifact_policy,
            ),
        )

    def get_graph_neighbors(
        self,
        knowledge_base: str,
        node_id: str,
        depth: int = 2,
        edge_types: list[str] | None = None,
        max_nodes: int | None = None,
        exclude_edge_types: list[str] | None = None,
        exclude_node_types: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        return graph_service._admit_private(
            self.state,
            graph_service.neighbors(
                self.graph,
                node_id,
                depth,
                edge_types,
                max_nodes=max_nodes,
                exclude_edge_types=set(exclude_edge_types) if exclude_edge_types else None,
                exclude_node_types=set(exclude_node_types) if exclude_node_types else None,
            ),
            node_id,
        )

    def get_file_summary(
        self,
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        return graph_service.file_summary(
            self.services, path, source_name, principal, principal_groups
        )

    def get_repo_map(self, knowledge_base: str, source_name: str, depth: int = 3) -> dict:
        self._require_knowledge_base(knowledge_base)
        return graph_service.repo_map(self.services, source_name, depth)

    def explain_node(self, knowledge_base: str, node_id: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        return graph_service.explain_node(self.services, node_id)

    def get_sync_status(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        return {
            "sources": SourceRegistry(self.config, self.state).list_sources(),
            "checkpoints": self.state.list_source_checkpoints(),
        }

    def get_source_manifest(self, knowledge_base: str, source_name: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        self._require_source(source_name)
        return self.engine.manifests.load(source_name)

    def get_sync_history(
        self,
        knowledge_base: str,
        source_name: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        return {
            "events": self.state.list_source_audit_events(source_name, limit, offset),
            "pagination": {"limit": limit, "offset": offset},
        }

    def get_graph_slice(
        self,
        knowledge_base: str,
        node_id: str,
        depth: int = 1,
        edge_types: list[str] | None = None,
        limit: int = 100,
        exclude_edge_types: list[str] | None = None,
        exclude_node_types: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        return graph_service._admit_private(
            self.state,
            graph_service.slice_(
                self.graph,
                node_id,
                depth,
                edge_types,
                limit,
                exclude_edge_types=set(exclude_edge_types) if exclude_edge_types else None,
                exclude_node_types=set(exclude_node_types) if exclude_node_types else None,
            ),
            node_id,
        )

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:
        self.services.knowledge_base(knowledge_base)

    def _require_readable(self, knowledge_base: str | None) -> None:
        from pheasant.services import fluid_cut

        if not fluid_cut.is_virtual(self.services, knowledge_base):
            self.services.knowledge_base(knowledge_base)

    def _require_source(self, source_name: str) -> None:
        if not self.state.get_source(source_name):
            raise SourceNotFound(source_name)
        from pheasant.services import kb_scope

        kb_id = kb_scope.current(self.config.knowledge_base_id)
        if not kb_scope.owns(self.state, kb_id, source_name, self.config.knowledge_base_id):
            raise SourceNotFound(source_name)

    def _source_config(self, source_name: str) -> SourceConfig:
        for source in self.config.sources:
            if source.name == source_name:
                return source
        row = self.state.get_source(source_name)
        if not row:
            raise KeyError(f"Unknown source: {source_name}")
        payload = json.loads(row["config_json"])
        return PheasantConfig.model_validate({"sources": [payload]}).sources[0]

    def _audit(
        self,
        source_id: str | None,
        action: str,
        actor: str | None,
        transport: str | None,
        client_id: str | None,
        created_at: str,
        details: dict | None = None,
    ) -> None:
        from pheasant.services.audit import source_event

        source_event(
            self.state,
            source_id,
            action,
            details,
            actor=actor,
            transport=transport,
            client_id=client_id,
            created_at=created_at,
        )
