from __future__ import annotations

import functools
import json
import logging
import os
from typing import Any

from pheasant.config.schema import PheasantConfig
from pheasant.extensions import installed_extensions, with_search_filters
from pheasant.graph.exporter import node_link
from pheasant.mcp_server import action_set_tools, my_agent_tools, subscriptions
from pheasant.mcp_server.access_tools import register_access_tools
from pheasant.mcp_server.agent_tools import register_agent_tools
from pheasant.mcp_server.answer_tools import register_answer_tools
from pheasant.mcp_server.archive_tools import register_archive_tools
from pheasant.mcp_server.assistant_tools import register_assistant_tools
from pheasant.mcp_server.compose_tools import register_compose_tools
from pheasant.mcp_server.connection_tools import register_connection_tools
from pheasant.mcp_server.descriptions import PROMPTS, RESOURCES, TOOLS
from pheasant.mcp_server.draft_tools import register_draft_tools
from pheasant.mcp_server.exa_tools import register_exa_tools
from pheasant.mcp_server.fleet_tools import register_fleet_tools
from pheasant.mcp_server.fluid_ask_tools import register_fluid_ask_tools
from pheasant.mcp_server.fluid_canvas_tools import register_fluid_canvas_tools
from pheasant.mcp_server.fluid_entity_tools import register_fluid_entity_tools
from pheasant.mcp_server.fluid_evidence_history_tools import register_fluid_evidence_history_tools
from pheasant.mcp_server.fluid_evidence_tools import register_fluid_evidence_tools
from pheasant.mcp_server.fluid_search_tools import register_fluid_search_tools
from pheasant.mcp_server.fluid_tools import register_fluid_tools
from pheasant.mcp_server.gap_tools import register_gap_tools
from pheasant.mcp_server.graph_tools import register_graph_tools
from pheasant.mcp_server.guard_tools import register_guard_tools
from pheasant.mcp_server.history_tools import register_history_tools
from pheasant.mcp_server.inventory_tools import register_inventory_tools
from pheasant.mcp_server.job_tools import register_job_tools
from pheasant.mcp_server.learning_tools import register_learning_tools
from pheasant.mcp_server.live_source_tools import register_live_source_tools
from pheasant.mcp_server.model_tools import register_model_tools
from pheasant.mcp_server.pack_tools import register_pack_tools
from pheasant.mcp_server.readiness_tools import register_readiness_tools
from pheasant.mcp_server.region_tools import register_region_tools
from pheasant.mcp_server.research_tools import register_research_tools
from pheasant.mcp_server.source_url_tools import register_source_url_tools
from pheasant.mcp_server.sync_control_tools import register_sync_control_tools
from pheasant.mcp_server.sync_pipeline_tools import register_sync_pipeline_tools
from pheasant.mcp_server.table_pilot_tools import register_table_pilot_tools
from pheasant.mcp_server.team_tools import register_team_tools
from pheasant.mcp_server.tools import PheasantTools
from pheasant.mcp_server.watch_tools import register_watch_tools
from pheasant.mcp_server.web_research_tools import register_web_research_tools
from pheasant.mcp_server.work_tools import register_work_tools
from pheasant.services.fluid_cut import pilot_tools_listed
from pheasant.version import __version__

logger = logging.getLogger(__name__)


def create_mcp_tools(config: PheasantConfig, vector: Any = None) -> PheasantTools:
    return PheasantTools(config, vector=vector)


def create_mcp_server(
    config: PheasantConfig, vector: Any = None, *, profile: str | None = None
) -> Any:
    server_class = _mcp_server_class()
    tools = create_mcp_tools(config, vector)
    anticipated = _anticipated_failures("tool", tools)
    anticipated_resource = _anticipated_failures("resource", tools)
    mcp = server_class(
        "pheasant",
        instructions=(
            "Use pheasant to search and ask knowledge bases with citations, add and sync "
            "sources, walk the graph, correct wrong answers, share findings with other "
            "agents, and record or recall typed artifacts. To offload "
            "building a new artifact (a configuration, script or set of files) assembled "
            "from many documented parts, call compose_artifact and follow its job with "
            "get_job: the region plans, retrieves, writes and checks it against the sources. "
            "Adding content is not instant: after register_source, edit_source_urls, "
            "submit_documents or sync_source, a response or job result with status "
            "'queued' means the sync was only published (a job can read 'succeeded' "
            "then). Before relying on the content, call wait_for_sync with since set to "
            "the source's last_indexed_at from describe_source before the write, and "
            "call it again while timed_out is true. When it finishes, compare documents "
            "with what you added: health.percent is the share that reads (status "
            "'degraded' when at most half does) and last_sync.unreadable names what "
            "could not be read, so tell the user what is missing. To ask about files "
            "right away, pass submit_documents' receipt ids as ask_knowledge_base's "
            "attachments: they are read before indexing, with no wait. An error "
            "saying to retry the call is temporary; retry it. How-to guides are "
            "skill:// resources (pheasant-ingest, pheasant-retrieval, pheasant-compose). "
            "Most tools are not listed: find_tools finds one by what you want to do, and "
            "use_read_tool or use_tool calls it. Any tool named here can be called that way. "
            "/mcp/all lists them all. /k/<knowledge base>/mcp serves one knowledge base and "
            "/mcp/workspace every one you can see (?kb=a,b for a selection)."
        ),
        version=__version__,
        **_cache_hints(server_class),
        **subscriptions.options(server_class, tools.state),
    )

    @mcp.tool(description=TOOLS["list_knowledge_bases"])
    @anticipated
    def list_knowledge_bases(
        overview: bool = False, access: bool = False, composition_v1: bool = False
    ) -> dict:
        return tools.list_knowledge_bases(overview, access, composition_v1)

    @mcp.tool(description=TOOLS["register_source"])
    @anticipated
    def register_source(
        knowledge_base: str,
        name: str,
        source_type: str,
        path: str = "",
        description: str | None = None,
        enabled: bool = True,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        taxonomy: bool = False,
        sync_now: bool = False,
        wait: bool = False,
        sync_mode: str = "incremental",
        urls: list[str] | None = None,
        connection: str | None = None,
        crawl: bool = False,
    ) -> dict:
        return tools.register_source(
            knowledge_base=knowledge_base,
            name=name,
            source_type=source_type,
            path=path,
            description=description,
            enabled=enabled,
            include=include,
            exclude=exclude,
            taxonomy=taxonomy,
            sync_now=sync_now,
            wait=wait,
            sync_mode=sync_mode,
            urls=urls,
            connection=connection,
            crawl=crawl,
        )

    @mcp.tool(description=TOOLS["start_sync_source"])
    @anticipated
    def start_sync_source(
        knowledge_base: str,
        source_name: str,
        mode: str = "incremental",
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        return tools.start_sync_source(knowledge_base, source_name, mode, max_depth, full_scan)

    @mcp.tool(description=TOOLS["get_job"])
    @anticipated
    def get_job(job_id: str) -> dict:
        return tools.get_job(job_id)

    @mcp.tool(description=TOOLS["list_jobs"])
    @anticipated
    def list_jobs(active_only: bool = False, limit: int = 50) -> dict:
        return tools.list_jobs(active_only, limit)

    @mcp.tool(description=TOOLS["list_sources"])
    @anticipated
    def list_sources(
        knowledge_base: str,
        enabled: bool | None = None,
        status: str | None = None,
        source_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        return tools.list_sources(knowledge_base, enabled, status, source_type, limit, offset)

    @mcp.tool(description=TOOLS["disable_source"])
    @anticipated
    def disable_source(knowledge_base: str, source_name: str) -> dict:
        return tools.disable_source(knowledge_base, source_name)

    @mcp.tool(description=TOOLS["remove_source"])
    @anticipated
    def remove_source(knowledge_base: str, source_name: str) -> dict:
        from pheasant.services import asking_first, pack_follow

        pack_follow.require_editable_source(tools.services, source_name)
        if (asked := asking_first.source(tools.services, source_name)) is not None:
            return asked
        return tools.remove_source(knowledge_base, source_name)

    @mcp.tool(description=TOOLS["promote_runtime_source_to_config"])
    @anticipated
    def promote_runtime_source_to_config(
        knowledge_base: str,
        source_name: str,
        config_path: str | None = None,
        write: bool = False,
    ) -> dict:
        return tools.promote_runtime_source_to_config(
            knowledge_base,
            source_name,
            config_path,
            write,
        )

    @mcp.tool(description=TOOLS["sync_source"])
    @anticipated
    def sync_source(
        knowledge_base: str,
        source_name: str,
        mode: str = "incremental",
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        return tools.sync_source(
            knowledge_base, source_name, mode, max_depth=max_depth, full_scan=full_scan
        )

    @mcp.tool(description=TOOLS["scan_source"])
    @anticipated
    def scan_source(
        knowledge_base: str,
        source_name: str,
        max_depth: int | None = None,
    ) -> dict:
        return tools.scan_source(knowledge_base, source_name, max_depth=max_depth)

    @mcp.tool(description=TOOLS["sync_all"])
    @anticipated
    def sync_all(
        knowledge_base: str,
        mode: str = "incremental",
        max_depth: int | None = None,
        full_scan: bool = False,
    ) -> dict:
        return tools.sync_all(knowledge_base, mode, max_depth=max_depth, full_scan=full_scan)

    @mcp.tool(description=TOOLS["search_context"])
    @anticipated
    @with_search_filters
    def search_context(  # noqa: PLR0913 - additive principal params (32.2)
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        include_chunks: bool = True,
        include_graph_neighbors: bool = True,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        session: str | None = None,
        section: str | None = None,
        source_name: str | None = None,
        exclude_sources: list[str] | None = None,
        node_types: list[str] | None = None,
        min_score: float | None = None,
        artifact_policy: dict | str | None = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
        snapshot_id: str | None = None,
        visible_after: str | None = None,
        as_of: str | None = None,
        expand: dict | int | bool | None = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
        source_names: list[str] | None = None,
        artifacts: str | bool | None = None,
        live: str | None = None,
        web: str | bool | None = None,
        knowledge_bases: list[str] | None = None,
        composition_v1: bool = False,
        include_sponsors: bool | None = None,
        include_trail: bool = False,
        filters: dict | None = None,
    ) -> dict:
        return tools.search_context(
            knowledge_base,
            query,
            mode,
            max_results,
            include_chunks,
            include_graph_neighbors,
            principal=principal,
            principal_groups=principal_groups,
            section=section,
            source_name=source_name,
            exclude_sources=exclude_sources,
            node_types=node_types,
            min_score=min_score,
            artifact_policy=artifact_policy,
            source_types=source_types,
            exclude_source_types=exclude_source_types,
            snapshot_id=snapshot_id,
            visible_after=visible_after,
            as_of=as_of,
            expand=expand,
            path_prefix=path_prefix,
            exclude_documents=exclude_documents,
            source_names=source_names,
            artifacts=artifacts,
            live=live,
            web=web,
            knowledge_bases=knowledge_bases,
            composition_v1=composition_v1,
            include_sponsors=include_sponsors,
            include_trail=include_trail,
            filters=filters,
        )

    @mcp.tool(description=TOOLS["search_context_batch"])
    @anticipated
    def search_context_batch(  # noqa: PLR0913 - the same criteria as search_context
        knowledge_base: str,
        queries: list[str],
        mode: str = "hybrid",
        max_results: int = 10,
        per_query: bool = True,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        session: str | None = None,
        section: str | None = None,
        source_name: str | None = None,
        exclude_sources: list[str] | None = None,
        node_types: list[str] | None = None,
        min_score: float | None = None,
        artifact_policy: dict | str | None = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
        snapshot_id: str | None = None,
        as_of: str | None = None,
        expand: dict | int | bool | None = None,
        source_names: list[str] | None = None,
        artifacts: str | bool | None = None,
        live: str | None = None,
        knowledge_bases: list[str] | None = None,
        composition_v1: bool = False,
        include_sponsors: bool | None = None,
    ) -> dict:
        return tools.search_context_batch(
            knowledge_base,
            queries,
            mode,
            max_results,
            per_query,
            principal=principal,
            principal_groups=principal_groups,
            section=section,
            source_name=source_name,
            exclude_sources=exclude_sources,
            node_types=node_types,
            min_score=min_score,
            memory=artifact_policy,
            source_types=source_types,
            exclude_source_types=exclude_source_types,
            snapshot_id=snapshot_id,
            as_of=as_of,
            expand=expand,
            source_names=source_names,
            artifacts=artifacts,
            live=live,
            knowledge_bases=knowledge_bases,
            composition_v1=composition_v1,
            include_sponsors=include_sponsors,
        )

    @mcp.tool(description=TOOLS["describe_retrieval"])
    @anticipated
    def describe_retrieval(knowledge_base: str) -> dict:
        return tools.describe_retrieval(knowledge_base)

    @mcp.tool(description=TOOLS["preview_retrieval"])
    @anticipated
    def preview_retrieval(  # noqa: PLR0913 - mirrors search_context's criteria
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        source_name: str | None = None,
        exclude_sources: list[str] | None = None,
        node_types: list[str] | None = None,
        min_score: float | None = None,
        artifact_policy: dict | str | None = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
    ) -> dict:
        return tools.preview_retrieval(
            knowledge_base,
            query,
            mode=mode,
            max_results=max_results,
            source_name=source_name,
            exclude_sources=exclude_sources,
            node_types=node_types,
            min_score=min_score,
            artifact_policy=artifact_policy,
            source_types=source_types,
            exclude_source_types=exclude_source_types,
        )

    @mcp.tool(description=TOOLS["get_relevant_files"])
    @anticipated
    def get_relevant_files(
        knowledge_base: str,
        task: str,
        source_name: str | None = None,
        max_files: int = 8,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        session: str | None = None,
    ) -> dict:
        return tools.get_relevant_files(
            knowledge_base,
            task,
            source_name,
            max_files,
            principal=principal,
            principal_groups=principal_groups,
        )

    @mcp.tool(description=TOOLS["get_sync_status"])
    @anticipated
    def get_sync_status(knowledge_base: str) -> dict:
        return tools.get_sync_status(knowledge_base)

    @mcp.tool(description=TOOLS["get_sync_history"])
    @anticipated
    def get_sync_history(
        knowledge_base: str,
        source_name: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        return tools.get_sync_history(knowledge_base, source_name, limit, offset)

    register_readiness_tools(mcp, tools, anticipated)
    register_assistant_tools(mcp, tools, anticipated, anticipated_resource)
    register_compose_tools(mcp, tools, anticipated)
    register_draft_tools(mcp, tools, anticipated)
    register_research_tools(mcp, tools, anticipated)

    @mcp.tool(description=TOOLS["record_evidence"])
    @anticipated
    def record_evidence(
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
        return tools.record_evidence(
            knowledge_base,
            query,
            target_id,
            event_type,
            target_type,
            principal,
            session_id,
            position,
            outcome_reference,
        )

    @mcp.tool(description=TOOLS["start_evaluation"])
    @anticipated
    def start_evaluation(
        knowledge_base: str,
        mode: str = "current_state",
        as_of: str | None = None,
        force: bool = False,
    ) -> dict:
        return tools.start_evaluation(knowledge_base, mode, as_of, force)

    @mcp.tool(description=TOOLS["get_evaluation_status"])
    @anticipated
    def get_evaluation_status(knowledge_base: str, run_id: str | None = None) -> dict:
        return tools.get_evaluation_status(knowledge_base, run_id)

    @mcp.tool(description=TOOLS["get_evaluation_report"])
    @anticipated
    def get_evaluation_report(knowledge_base: str, run_id: str | None = None) -> dict:
        return tools.get_evaluation_report(knowledge_base, run_id)

    @mcp.tool(description=TOOLS["start_retrieval_tuning"])
    @anticipated
    def start_retrieval_tuning(
        knowledge_base: str,
        diagnose_only: bool = False,
        apply: bool = False,
        force: bool = False,
    ) -> dict:
        return tools.start_retrieval_tuning(knowledge_base, diagnose_only, apply, force)

    @mcp.tool(description=TOOLS["get_retrieval_tuning_status"])
    @anticipated
    def get_retrieval_tuning_status(knowledge_base: str, experiment_id: str | None = None) -> dict:
        return tools.get_retrieval_tuning_status(knowledge_base, experiment_id)

    @mcp.tool(description=TOOLS["get_retrieval_diagnosis"])
    @anticipated
    def get_retrieval_diagnosis(knowledge_base: str, experiment_id: str | None = None) -> dict:
        return tools.get_retrieval_diagnosis(knowledge_base, experiment_id)

    @mcp.tool(description=TOOLS["get_retrieval_parameters"])
    @anticipated
    def get_retrieval_parameters(knowledge_base: str) -> dict:
        return tools.get_retrieval_parameters(knowledge_base)

    @mcp.tool(description=TOOLS["list_tuning_bundles"])
    @anticipated
    def list_tuning_bundles(knowledge_base: str, limit: int = 20) -> dict:
        return tools.list_tuning_bundles(knowledge_base, limit)

    @mcp.tool(description=TOOLS["apply_tuning_bundle"])
    @anticipated
    def apply_tuning_bundle(knowledge_base: str, bundle_id: str, applied_by: str = "mcp") -> dict:
        return tools.apply_tuning_bundle(knowledge_base, bundle_id, applied_by)

    @mcp.tool(description=TOOLS["rollback_tuning_bundle"])
    @anticipated
    def rollback_tuning_bundle(knowledge_base: str, to: str = "base") -> dict:
        return tools.rollback_tuning_bundle(knowledge_base, to)

    @mcp.tool(description=TOOLS["explain_retrieval_measures"])
    @anticipated
    def explain_retrieval_measures(knowledge_base: str, term: str | None = None) -> dict:
        return tools.explain_retrieval_measures(knowledge_base, term)

    @mcp.tool(description=TOOLS["get_tuning_objective"])
    @anticipated
    def get_tuning_objective(knowledge_base: str) -> dict:
        return tools.get_tuning_objective(knowledge_base)

    @mcp.tool(description=TOOLS["get_retrieval_lineage"])
    @anticipated
    def get_retrieval_lineage(knowledge_base: str, limit: int = 50) -> dict:
        return tools.get_retrieval_lineage(knowledge_base, limit)

    @mcp.tool(description=TOOLS["get_retrieval_health"])
    @anticipated
    def get_retrieval_health(knowledge_base: str, since: str | None = None) -> dict:
        return tools.get_retrieval_health(knowledge_base, since)

    @mcp.tool(description=TOOLS["cancel_retrieval_tuning"])
    @anticipated
    def cancel_retrieval_tuning(knowledge_base: str, experiment_id: str | None = None) -> dict:
        return tools.cancel_retrieval_tuning(knowledge_base, experiment_id)

    @mcp.tool(description=TOOLS["pin_retrieval_parameters"])
    @anticipated
    def pin_retrieval_parameters(knowledge_base: str, pinned: list[str]) -> dict:
        return tools.pin_retrieval_parameters(knowledge_base, pinned)

    @mcp.tool(description=TOOLS["list_tuning_trials"])
    @anticipated
    def list_tuning_trials(
        knowledge_base: str, experiment_id: str | None = None, limit: int = 50
    ) -> dict:
        return tools.list_tuning_trials(knowledge_base, experiment_id, limit)

    @mcp.resource("pheasant://knowledge-bases", description=RESOURCES["knowledge_bases_resource"])
    @anticipated_resource
    def knowledge_bases_resource() -> str:
        return _json(tools.list_knowledge_bases())

    @mcp.resource(
        "pheasant://evaluation/taxonomy", description=RESOURCES["evaluation_taxonomy_resource"]
    )
    @anticipated_resource
    def evaluation_taxonomy_resource() -> str:
        return _json(tools.get_evaluation_taxonomy(""))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/sources", description=RESOURCES["sources_resource"]
    )
    @anticipated_resource
    def sources_resource(kb_id: str) -> str:
        return _json(tools.get_sync_status(kb_id))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/graph", description=RESOURCES["graph_resource"]
    )
    @anticipated_resource
    def graph_resource(kb_id: str) -> str:
        tools._require_knowledge_base(kb_id)
        return _json(node_link(tools.graph))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/sources/{source_id}/manifest",
        description=RESOURCES["source_manifest_resource"],
    )
    @anticipated_resource
    def source_manifest_resource(kb_id: str, source_id: str) -> str:
        return _json(tools.get_source_manifest(kb_id, source_id))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/sources/{source_id}/history",
        description=RESOURCES["source_history_resource"],
    )
    @anticipated_resource
    def source_history_resource(kb_id: str, source_id: str) -> str:
        return _json(tools.get_sync_history(kb_id, source_id))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/sync-history",
        description=RESOURCES["sync_history_resource"],
    )
    @anticipated_resource
    def sync_history_resource(kb_id: str) -> str:
        return _json(tools.get_sync_history(kb_id))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/sources/{source_id}/repo-map",
        description=RESOURCES["source_repo_map_resource"],
    )
    @anticipated_resource
    def source_repo_map_resource(kb_id: str, source_id: str) -> str:
        return _json(tools.get_repo_map(kb_id, source_id))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/nodes/{node_id}", description=RESOURCES["node_resource"]
    )
    @anticipated_resource
    def node_resource(kb_id: str, node_id: str) -> str:
        return _json(tools.explain_node(kb_id, node_id))

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/graph-slices/{node_id}",
        description=RESOURCES["graph_slice_resource"],
    )
    @anticipated_resource
    def graph_slice_resource(kb_id: str, node_id: str) -> str:
        return _json(tools.get_graph_slice(kb_id, node_id, depth=2))

    @mcp.prompt(description=PROMPTS["use_pheasant_for_coding_task"])
    def use_pheasant_for_coding_task(task: str = "") -> str:
        suffix = f"\nTask: {task}" if task else ""
        return (
            "Call get_relevant_files for the task, inspect returned provenance, make the "
            "smallest safe change, run checks, then call sync_source with mode=incremental."
            f"{suffix}"
        )

    @mcp.prompt(description=PROMPTS["use_pheasant_for_document_research"])
    def use_pheasant_for_document_research(query: str = "") -> str:
        suffix = f"\nQuery: {query}" if query else ""
        return (
            "Use search_context first. Prefer chunks with explicit provenance, avoid claims "
            "beyond retrieved evidence, and call get_graph_neighbors for related material."
            f"{suffix}"
        )

    register_graph_tools(mcp, tools, anticipated)
    register_inventory_tools(mcp, tools, anticipated)
    register_archive_tools(mcp, tools, anticipated)
    register_watch_tools(mcp, tools, anticipated)
    register_team_tools(mcp, tools, anticipated)
    register_work_tools(mcp, tools, anticipated)
    my_agent_tools.register(mcp, tools, anticipated)
    action_set_tools.register(mcp, tools, anticipated)
    register_learning_tools(mcp, tools, anticipated)
    subscriptions.register_resources(mcp, tools, anticipated_resource)
    register_source_url_tools(mcp, tools, anticipated)
    register_live_source_tools(mcp, tools, anticipated)
    register_agent_tools(mcp, tools, anticipated)
    register_connection_tools(mcp, tools, anticipated)
    register_sync_control_tools(mcp, tools, anticipated)
    from pheasant.mcp_server.run_preview_tools import register_run_preview_tools

    register_run_preview_tools(mcp, tools, anticipated)
    register_sync_pipeline_tools(mcp, tools, anticipated)
    register_region_tools(mcp, tools, anticipated)
    register_access_tools(mcp, tools, anticipated)
    register_model_tools(mcp, tools, anticipated)
    register_web_research_tools(mcp, tools, anticipated)
    register_exa_tools(mcp, tools, anticipated)
    register_history_tools(mcp, tools, anticipated)
    register_answer_tools(mcp, tools, anticipated)
    register_guard_tools(mcp, tools, anticipated)
    register_fleet_tools(mcp, tools, anticipated)
    if pilot_tools_listed():
        register_fluid_search_tools(mcp, tools, anticipated)
        register_fluid_ask_tools(mcp, tools, anticipated)
        register_fluid_canvas_tools(mcp, tools, anticipated)
        register_fluid_entity_tools(mcp, tools, anticipated)
        register_fluid_evidence_history_tools(mcp, tools, anticipated)
        register_fluid_evidence_tools(mcp, tools, anticipated)
        register_fluid_tools(mcp, tools, anticipated)
    if os.environ.get("PHEASANT_TABLES_PILOT") == "1":
        register_table_pilot_tools(mcp, tools, anticipated)
    register_job_tools(mcp, tools, anticipated)
    register_pack_tools(mcp, tools, anticipated)
    register_gap_tools(mcp, tools, anticipated)

    for extension in installed_extensions():
        if extension.register_mcp is not None:
            extension.register_mcp(mcp, tools, anticipated)

    from pheasant.mcp_server.authorization import list_only_callable_tools
    from pheasant.mcp_server.front_door import serve_front_door
    from pheasant.mcp_server.kb_endpoints import serve_endpoints
    from pheasant.mcp_server.profiles import serve_profiles
    from pheasant.mcp_server.schema_titles import list_without_generated_titles
    from pheasant.mcp_server.skills import register_skills
    from pheasant.mcp_server.tool_marks import list_with_marks

    register_skills(mcp, anticipated_resource)
    list_only_callable_tools(mcp)
    list_without_generated_titles(mcp)
    list_with_marks(mcp)
    mcp.pheasant_profiles = serve_profiles(mcp, default=profile)
    serve_endpoints(mcp, config)
    serve_front_door(mcp)
    return mcp


TOOLS_LIST_TTL_MS = 60_000


def _cache_hints(server_class: Any) -> dict[str, Any]:
    import inspect

    if "cache_hints" not in inspect.signature(server_class).parameters:
        return {}
    from mcp.server.caching import CacheHint

    return {"cache_hints": {"tools/list": CacheHint(ttl_ms=TOOLS_LIST_TTL_MS, scope="private")}}


_LOOPBACK_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
_LOOPBACK_ORIGINS = ("http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*")


def _mcp_server_class() -> Any:
    try:
        from mcp.server.mcpserver import MCPServer
    except ModuleNotFoundError as exc:
        try:
            import mcp  # noqa: F401
        except ModuleNotFoundError:
            raise RuntimeError(
                "The MCP runtime is not installed. Install pheasant with the mcp extra "
                "or use the Docker image, which includes it."
            ) from exc
        raise RuntimeError(
            "pheasant needs MCP SDK 2.x (mcp>=2.1,<3); the installed mcp package is 1.x, "
            "where the server class was still FastMCP. Reinstall pheasant with the mcp "
            "extra to pick it up."
        ) from exc
    return MCPServer


def _anticipated_failures(surface: str, tools: Any = None) -> Any:
    from mcp.server.mcpserver.exceptions import ResourceError, ToolError

    deliberate = ToolError if surface == "tool" else ResourceError

    def decorate(fn):
        operation = getattr(fn, "__name__", surface)

        from pheasant.mcp_server.authorization import authorized
        from pheasant.mcp_server.in_process import door
        from pheasant.mcp_server.kb_binding import bound_to

        fn = authorized(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            def run():
                try:
                    with bound_to(operation, kwargs, getattr(tools, "services", None)):
                        return fn(*args, **kwargs)
                except (ValueError, KeyError) as exc:
                    message = (
                        exc.args[0]
                        if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str)
                        else str(exc)
                    )
                    raise deliberate(message) from exc
                except Exception as exc:
                    from pheasant.services.errors import transient_refusal

                    if (refusal := transient_refusal(exc)) is None:
                        raise
                    raise deliberate(str(refusal)) from exc

            buffer = _interaction_buffer()
            from pheasant.telemetry.interactions import TRACING

            if buffer is None and not TRACING.enabled:
                from pheasant.telemetry.usage import channel

                with channel(door()):
                    return run()
            return _observed(buffer, operation, kwargs, run)

        return wrapper

    return decorate


def _interaction_buffer() -> Any:
    try:
        from pheasant.telemetry.interactions import process_buffer

        return process_buffer()
    except Exception:  # noqa: BLE001 - observation must never break a tool call
        return None


def _observed(buffer: Any, operation: str, kwargs: dict[str, Any], run: Any) -> Any:
    from pheasant.mcp_server.in_process import door
    from pheasant.security.identity import current_identity, effective_principal
    from pheasant.telemetry.interactions import (
        InteractionContext,
        extract_results,
        observe,
        traceparent_header,
    )

    identity = current_identity()
    context = InteractionContext.create(
        door(),
        principal=effective_principal(kwargs.get("principal")),
        session_id=kwargs.get("session"),
        client_id=kwargs.get("client_id"),
        traceparent=traceparent_header(),
    )
    with observe(
        buffer,
        context,
        kb_id=str(kwargs.get("knowledge_base") or ""),
        operation=operation,
    ) as event:
        if identity is not None:
            event.attributes["auth_method"] = identity.method
            event.attributes["roles"] = list(identity.roles)
            event.attributes["token_id"] = identity.token_id
            if identity.client_name and not event.client_id:
                event.client_id = identity.client_name
        from pheasant.mcp_server.observation import describe
        from pheasant.services import private_text

        describe(event, operation, kwargs)
        if buffer is not None:
            private_text.withhold(buffer.state, event, kwargs)
        event.criteria = {
            key: value
            for key, value in kwargs.items()
            if key
            in (
                "mode",
                "source_name",
                "source_names",
                "exclude_sources",
                "node_types",
                "min_score",
                "section",
                "source_types",
                "exclude_source_types",
                "max_results",
            )
            and value is not None
        } or None
        result = run()
        ids, paths, top, count = extract_results(result)
        event.result_ids, event.result_paths = ids, paths
        event.top_score = top
        event.result_count = count
        return result


def _transport_security(config: PheasantConfig) -> Any:
    from urllib.parse import urlsplit

    from mcp.server.transport_security import TransportSecuritySettings

    api = config.server.api
    if getattr(api, "cors_allow_all_origins", False):
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    hosts = list(_LOOPBACK_HOSTS)
    origins = list(_LOOPBACK_ORIGINS)
    public_url = str(getattr(getattr(config.security, "entra", None), "public_url", "") or "")
    for origin in [*(api.cors_origins or []), *([public_url.rstrip("/")] if public_url else [])]:
        parsed = urlsplit(origin)
        if not parsed.netloc:
            continue
        if parsed.netloc not in hosts:
            hosts.append(parsed.netloc)
        if origin not in origins:
            origins.append(origin)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


def _streamable_http_options(config: PheasantConfig) -> dict[str, Any]:
    return {
        "json_response": True,
        "stateless_http": True,
        "max_request_body_size": config.server.mcp.max_request_body_size_mb * 1024 * 1024,
        "transport_security": _transport_security(config),
        "host": config.server.host,
    }


def streamable_http_app(config: PheasantConfig, vector: Any = None) -> Any:
    if not config.server.mcp.enabled:
        return None
    if not config.server.mcp.transports.get("streamable_http", False):
        return None
    try:
        mcp = create_mcp_server(config, vector)
        app = mcp.streamable_http_app(
            streamable_http_path="/",
            **_streamable_http_options(config),
        )
        from pheasant.mcp_server.front_door import mount_front_door
        from pheasant.mcp_server.in_process import Commands
        from pheasant.mcp_server.kb_endpoints import mount_workspace
        from pheasant.mcp_server.profiles import mount_profiles

        mount_profiles(app, mcp.pheasant_profiles, mcp.pheasant_own_tools)
        mount_workspace(app, mcp.pheasant_profiles, config)
        mount_front_door(app)
        app.state.commands = Commands(mcp)
        return app
    except Exception:  # pragma: no cover - depends on the installed mcp version
        logger.warning("MCP streamable-http app unavailable; /mcp not mounted", exc_info=True)
        return None


def run_mcp_server(
    config: PheasantConfig,
    transport: str = "stdio",
    profile: str | None = None,
    knowledge_bases: tuple[str, ...] | None = None,
) -> None:
    from pheasant.mcp_server import front_door
    from pheasant.mcp_server.kb_endpoints import pinned
    from pheasant.telemetry.interactions import configure_tracing

    configure_tracing(config.observability)
    profile, lean = front_door.split(profile)
    mcp = create_mcp_server(config, profile=profile) if profile else create_mcp_server(config)
    with front_door.short(lean), pinned(knowledge_bases if transport == "stdio" else None):
        _run(mcp, config, transport)


def _run(mcp: Any, config: PheasantConfig, transport: str) -> None:
    if transport == "stdio":
        mcp.run(transport="stdio")
        return
    if transport == "sse":
        mcp.run(
            transport="sse",
            host=config.server.host,
            port=config.server.port,
            sse_path="/sse",
            max_request_body_size=config.server.mcp.max_request_body_size_mb * 1024 * 1024,
            transport_security=_transport_security(config),
        )
        return
    mcp.run(
        transport=transport,
        port=config.server.port,
        streamable_http_path="/mcp",
        **_streamable_http_options(config),
    )


def _json(payload: Any) -> str:
    return json.dumps(payload, default=str, indent=2, sort_keys=True)
