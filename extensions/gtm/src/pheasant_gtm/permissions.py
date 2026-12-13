"""GTM privileges on the shared HTTP and MCP surfaces."""

HTTP = {
    ("GET", "/gtm/collections/{source_name}"): "knowledge.use",
    ("GET", "/gtm/catalogs/{source_name}/companies/{company_id}"): "knowledge.use",
    ("DELETE", "/gtm/catalogs/{source_name}/companies/{company_id}"): "sources.manage",
    ("GET", "/gtm/naics"): "knowledge.use",
    ("GET", "/gtm/playbooks"): "knowledge.use",
    ("GET", "/gtm/technology-taxonomy"): "knowledge.use",
    ("GET", "/gtm/technologies"): "knowledge.use",
    ("GET", "/gtm/catalogs/{source_name}/companies/{company_id}/evidence"): "sources.manage",
    ("GET", "/gtm/catalogs/{source_name}/companies/{company_id}/research-documents"): (
        "sources.manage"
    ),
    ("GET", "/gtm/collections/{source_name}/evidence"): "sources.manage",
    ("GET", "/gtm/runs/{run_id}"): "knowledge.use",
    ("GET", "/gtm/runs/{run_id}/evidence"): "sources.manage",
    ("GET", "/gtm/runs/{run_id}/persistence"): "knowledge.use",
    ("GET", "/gtm/runs/{run_id}/report"): "knowledge.use",
    ("GET", "/gtm/runs/{run_id}/review"): "knowledge.use",
    ("POST", "/gtm/collections"): "sources.manage",
    ("POST", "/gtm/catalogs/{source_name}/query"): "knowledge.use",
    ("GET", "/gtm/catalogs/{source_name}/activity"): "knowledge.use",
    ("POST", "/gtm/catalogs/{source_name}/stop"): "sources.manage",
    ("POST", "/gtm/catalogs/{source_name}/companies/{company_id}/sync"): "sources.manage",
    ("PUT", "/gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}"): (
        "sources.manage"
    ),
    ("DELETE", "/gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}"): (
        "sources.manage"
    ),
    ("GET", "/gtm/catalogs/{source_name}/companies/{company_id}/fields"): "sources.manage",
    ("POST", "/gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}/revert"): (
        "sources.manage"
    ),
    ("POST", "/gtm/collections/{source_name}/sync"): "sources.manage",
    ("POST", "/gtm/runs"): "sources.manage",
    ("POST", "/gtm/runs/{run_id}/step"): "sources.manage",
    ("POST", "/gtm/runs/{run_id}/control"): "sources.manage",
    ("POST", "/gtm/runs/{run_id}/review"): "sources.manage",
    # Telemetry spans every caller's runs and every catalog.
    ("GET", "/gtm/telemetry"): "security.manage",
}

MCP = {
    "register_gtm_collection": "sources.manage",
    "query_gtm_catalog": "knowledge.use",
    "get_gtm_technology_taxonomy": "knowledge.use",
    "list_gtm_playbooks": "knowledge.use",
    "list_gtm_technologies": "knowledge.use",
    "get_gtm_company": "knowledge.use",
    "remove_gtm_company": "sources.manage",
    "get_gtm_catalog_activity": "knowledge.use",
    "stop_gtm_catalog_research": "sources.manage",
    "sync_gtm_company": "sources.manage",
    "describe_gtm_collection": "knowledge.use",
    "sync_gtm_collection": "sources.manage",
    "start_gtm_run": "sources.manage",
    "step_gtm_run": "sources.manage",
    "control_gtm_run": "sources.manage",
    "inspect_gtm_persistence": "knowledge.use",
    "get_gtm_run": "knowledge.use",
    "get_gtm_report": "knowledge.use",
    "gtm_telemetry": "security.manage",
}
