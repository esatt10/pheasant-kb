from __future__ import annotations

from typing import Any

from pheasant.extensions import installed_extensions

READS = frozenset(
    """
    browse_source compare_composition_history compare_pilot_task_history describe_document
    describe_gap describe_knowledge_base describe_retrieval describe_source
    describe_sync_pipeline describe_table explain_node explain_retrieval_measures
    export_artifact export_draft export_source export_usage export_usage_traces
    find_composition_evidence get_artifact get_artifact_settings get_composition_evidence
    get_composition_history get_draft get_entity get_evaluation_report get_evaluation_status
    get_exa_spend get_file_summary get_graph_neighbors get_graph_slice get_image get_index_queue
    get_indexing_timings get_ingest_monitor get_ingest_status get_job get_model_prices
    get_model_routing get_pilot_board get_pilot_entity get_pilot_task get_pilot_task_evidence
    get_pilot_task_history get_readiness_contract get_region_controls get_region_status
    get_relevant_files get_repo_map get_retrieval_diagnosis get_retrieval_health
    get_retrieval_lineage get_retrieval_parameters get_retrieval_tuning_status get_snapshot
    get_sync_history get_sync_status get_table_receipt get_telemetry_status get_tuning_objective
    get_brief get_usage get_usage_session inspect_pack list_access
    list_activity list_archived_documents
    list_artifact_candidates list_artifact_records list_artifacts list_audit_events
    list_changes list_findings who_relies_on
    get_speed
    get_source_usage list_corrections list_unanswered
    list_prepared list_schedules get_schedule_results
    list_composition_history list_compositions list_connections list_document_links
    list_document_versions list_documents list_exa_calls list_fleet list_gaps list_jobs
    list_knowledge_bases list_models list_pilot_boards list_pilot_task_history
    list_pipeline_documents list_quality_issues list_sensitive_findings list_snapshots
    check_media_link search_videos
    list_wiki_pages read_wiki_page follow_my_agent list_my_agent_actions list_my_approvals
    list_sources list_voices list_sync_pipelines list_tables list_tuning_bundles list_tuning_trials
    list_usage_sessions list_verifications list_watch_changes list_watch_notices list_watches
    preview_exa_webset preview_retrieval query_table read_document reconcile_ingest scan_source
    search_builder_concepts search_composition search_context search_context_batch
    search_pilot_task view_artifact wait_for_job wait_for_sync wait_for_visible
    """.split()
)

CHANGES = frozenset(
    """
    acknowledge_ingest add_past_pages add_source agents apply_composition
    apply_pilot_entity_change apply_pilot_task_promotion apply_tuning_bundle ask_composition
    ask_knowledge_base ask_pilot_task ask_table assess_evidence cancel_retrieval_tuning
    claim_work correct_answer flag_finding leave_findings open_job pause_agent review_finding
    create_schedule update_schedule run_schedule read_aloud talk_to_agent agent_session
    ask_my_agent stop_my_agent action_sets
    manage_media
    admin_settings manage_wiki cancel_sync check_draft compose_artifact configure_answer_reuse
    configure_artifacts
    configure_model_routing configure_sync_defaults configure_sync_pipeline
    configure_web_research configure_web_search conflicts connect_organization connect_service
    consolidate_artifacts create_draft create_knowledge_base create_pilot_board
    create_pilot_task create_visual default_knowledge_base disable_source edit_source_urls
    end_pilot_task explain_composition export_knowledge_base_pack extend_pilot_task fix_sentence
    grant_access knowledge_builder_canvas link_exa_webset live_sources mark_unanswered
    mark_watch_notices_read open_pack operate_pilot_board pin_retrieval_parameters
    plan_composition plan_pilot_entity_change preview_pilot_task_promotion preview_sync_run
    promote_artifact_candidate promote_runtime_source_to_config propose_canvas_changes
    recheck_documents recheck_gap record_artifact record_evidence refresh_source_permissions
    region_upkeep register_source reinstate_documents reject_artifact_candidate
    replay_composition_history request_capacity research_knowledge_base resolve_capacity_request
    resolve_finding rollback_tuning_bundle run_previewed_sync run_readiness_check save_artifact
    save_retrieval_baseline scan_for_sensitive_content seal_snapshot select_embedding_model
    set_default_models set_guard_policy set_model_prices set_region_controls set_source_owner
    set_visibility start_evaluation start_retrieval_tuning start_service_sign_in
    start_source_export start_sync_source stewardship submit_documents summarize_builder_file
    sync_all sync_source synthesize_artifacts test_connection test_telemetry_destination
    undo_composition undo_pilot_entity_change unwatch update_gap update_watch verify_answer
    watch_question workspaces write_draft_section
    """.split()
)

REMOVES = frozenset(
    """
    archive_artifacts archive_documents delete_artifact delete_artifacts delete_evaluation_run
    delete_sync_pipeline delete_tuning_experiment disconnect_organization manage_knowledge_base
    offboarding remove_connection remove_source revoke_access
    """.split()
)


def marks(names: list[str]) -> dict[str, Any]:
    from mcp_types import ToolAnnotations

    extensions = installed_extensions()
    owned = {name for extension in extensions for name in extension.mcp_permissions}
    reads = READS.union(*(extension.mcp_reads for extension in extensions))
    unmarked = sorted(set(names) - reads - CHANGES - REMOVES - owned)
    if unmarked:
        raise RuntimeError(f"MCP tools with no read-only or change mark: {unmarked}")
    read, change = ToolAnnotations(read_only_hint=True), ToolAnnotations(read_only_hint=False)
    return {name: read if name in reads else change for name in names}


def list_with_marks(mcp: Any) -> None:
    marked = marks([tool.name for tool in mcp._tool_manager.list_tools()])
    listed = mcp.list_tools

    async def list_tools() -> list[Any]:
        return [
            tool.model_copy(update={"annotations": marked[tool.name]}) for tool in await listed()
        ]

    mcp.list_tools = list_tools
